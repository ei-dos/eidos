"""Batch-only run state and operator action decisions for Airflow 3.2."""

from __future__ import annotations

from dataclasses import dataclass
import json
from hashlib import sha256
from pathlib import Path
from typing import Literal

AirflowTaskState = Literal["none", "scheduled", "queued", "running", "success", "failed", "up_for_retry", "skipped", "upstream_failed", "deferred", "up_for_reschedule", "restarting", "removed"]
OperatorAction = Literal["retry", "cancel", "rerun"]
ACTION_UNAVAILABLE_REASON = "Operator cancel is unavailable; cooperative cancellation is internal to batch publication."

_ALLOWED: dict[str, frozenset[str]] = {
    "none": frozenset({"rerun"}), "scheduled": frozenset(),
    "queued": frozenset(), "running": frozenset(),
    "up_for_retry": frozenset(),
    "failed": frozenset({"retry", "rerun"}), "success": frozenset({"rerun"}),
    "skipped": frozenset({"rerun"}), "upstream_failed": frozenset({"rerun"}),
    "deferred": frozenset(), "up_for_reschedule": frozenset(),
    "restarting": frozenset(), "removed": frozenset({"rerun"}),
}


@dataclass(frozen=True)
class PublishedArtifact:
    release_id: str
    run_id: str
    attempt: int
    artifact_sha256: str


@dataclass(frozen=True)
class BatchStatus:
    """One observed Airflow attempt plus the independent last publication."""

    release_id: str
    run_id: str
    attempt: int
    task_state: AirflowTaskState
    published: PublishedArtifact | None
    dag_run_state: str = "running"
    failed_task_id: str | None = None
    failed_task_attempt: int | None = None
    cancellation_requested: bool = False

    def __post_init__(self) -> None:
        if not self.release_id.strip() or not self.run_id.strip() or self.attempt < 0:
            raise ValueError("batch attempt identity is incomplete")
        if self.published is not None and self.published.release_id != self.release_id:
            raise ValueError("published artifact must belong to the same frozen release")

    @property
    def actions(self) -> frozenset[OperatorAction]:
        actions = set(_ALLOWED[self.task_state])
        if self.dag_run_state == "failed" and self.failed_task_id is not None and not self.cancellation_requested:
            actions.add("retry")
        else:
            actions.discard("retry")
        if self.dag_run_state not in {"success", "failed"}:
            actions.discard("rerun")
        return frozenset(actions)

    @property
    def unavailable_action_reasons(self) -> dict[str, str]:
        reasons = {"cancel": ACTION_UNAVAILABLE_REASON}
        if "retry" not in self.actions:
            reasons["retry"] = (
                "This run has an accepted cancellation request; retry is unavailable. Trigger a distinct run."
                if self.cancellation_requested else
                "Retry is available only for a failed DAG run with an identified failed task; use Airflow clear."
            )
        if "rerun" not in self.actions:
            reasons["rerun"] = "Rerun is available only after a terminal DAG run; trigger a distinct Airflow run."
        return reasons

def read_batch_status(dag_run: object, task_instances: list[object], current_pointer: Path,
                      *, release_id: str) -> BatchStatus:
    """Adapt actual Airflow run/task objects and M1 current.json into the read model."""
    run_id = getattr(dag_run, "run_id", None)
    dag_id = getattr(dag_run, "dag_id", None)
    if not isinstance(run_id, str) or not run_id:
        raise ValueError("Airflow DAG run has no run_id")
    if not isinstance(dag_id, str) or not dag_id:
        raise ValueError("Airflow DAG run has no dag_id")
    relevant = [ti for ti in task_instances
                if getattr(ti, "run_id", None) == run_id and getattr(ti, "dag_id", None) == dag_id]
    if not relevant:
        raise ValueError("Airflow DAG run has no task instances")
    publish_tasks = [ti for ti in relevant if getattr(ti, "task_id", None) == "publish_task"]
    if len(publish_tasks) != 1:
        raise ValueError("Airflow run must contain exactly one publication task instance")
    publish_ti = publish_tasks[0]
    state = getattr(dag_run, "state", None)
    task_state = getattr(publish_ti, "state", None) or "none"
    attempt = int(getattr(publish_ti, "try_number", 0) or 0)
    failed = next((ti for ti in relevant if getattr(ti, "state", None) == "failed"), None)
    published = None
    if current_pointer.exists():
        data = json.loads(current_pointer.read_text(encoding="utf-8"))
        digest, pointer_run, pointer_attempt = (data.get("artifact_sha256"), data.get("run_id"), data.get("attempt"))
        if (data.get("release_id") != release_id or not isinstance(digest, str) or len(digest) != 64
                or any(c not in "0123456789abcdef" for c in digest)
                or not isinstance(pointer_run, str) or not pointer_run
                or isinstance(pointer_attempt, bool) or not isinstance(pointer_attempt, int) or pointer_attempt < 1):
            raise ValueError("current publication pointer has invalid lineage")
        artifact_rel = data.get("artifact")
        if not isinstance(artifact_rel, str):
            raise ValueError("current publication pointer has no artifact path")
        output_root = current_pointer.parent.resolve()
        artifact_path = (output_root / artifact_rel).resolve()
        try:
            artifact_path.relative_to((output_root / "batches").resolve())
        except ValueError as exc:
            raise ValueError("current publication artifact escapes batches directory") from exc
        if not artifact_path.is_file() or sha256(artifact_path.read_bytes()).hexdigest() != digest:
            raise ValueError("current publication artifact is missing or has a digest mismatch")
        safe_run = sha256(pointer_run.encode("utf-8")).hexdigest()
        lineage_path = output_root / "lineage" / f"{safe_run}-{pointer_attempt}.json"
        lineage = json.loads(lineage_path.read_text(encoding="utf-8"))
        if lineage != data:
            raise ValueError("current publication lineage does not match pointer")
        published = PublishedArtifact(release_id, pointer_run, pointer_attempt, digest)
    safe_run = sha256(run_id.encode("utf-8")).hexdigest()
    cancellation_path = current_pointer.parent / "cancellations" / f"{safe_run}.json"
    cancellation_requested = False
    if cancellation_path.exists():
        marker = json.loads(cancellation_path.read_text(encoding="utf-8"))
        if marker != {"accepted": True, "run_id": run_id}:
            raise ValueError("batch cancellation marker is corrupt or belongs to another run")
        cancellation_requested = True
    return BatchStatus(release_id, run_id, attempt, task_state, published,
                       dag_run_state=state or "unknown",
                       failed_task_id=getattr(failed, "task_id", None),
                       failed_task_attempt=(int(getattr(failed, "try_number", 0) or 0) if failed else None),
                       cancellation_requested=cancellation_requested)
