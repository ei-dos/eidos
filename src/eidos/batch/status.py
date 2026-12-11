"""Batch-only run state and operator action decisions for Airflow 3.2."""

from __future__ import annotations

from dataclasses import dataclass
import json
from pathlib import Path
from typing import Literal

AirflowTaskState = Literal["none", "scheduled", "queued", "running", "success", "failed", "up_for_retry"]
OperatorAction = Literal["retry", "cancel", "rerun"]

_ALLOWED: dict[str, frozenset[str]] = {
    "none": frozenset({"rerun"}), "scheduled": frozenset({"cancel"}),
    "queued": frozenset({"cancel"}), "running": frozenset({"cancel"}),
    "up_for_retry": frozenset({"retry", "cancel"}),
    "failed": frozenset({"retry", "rerun"}), "success": frozenset({"rerun"}),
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

    def __post_init__(self) -> None:
        if not self.release_id.strip() or not self.run_id.strip() or self.attempt < 1:
            raise ValueError("batch attempt identity is incomplete")
        if self.published is not None and self.published.release_id != self.release_id:
            raise ValueError("published artifact must belong to the same frozen release")

    @property
    def actions(self) -> frozenset[OperatorAction]:
        return _ALLOWED[self.task_state]

    def with_attempt(self, *, run_id: str, attempt: int, task_state: AirflowTaskState) -> "BatchStatus":
        """Advance attempt state while retaining the last successful publication."""
        return BatchStatus(self.release_id, run_id, attempt, task_state, self.published)

    def with_success(self, *, artifact_sha256: str) -> "BatchStatus":
        return BatchStatus(self.release_id, self.run_id, self.attempt, "success",
                           PublishedArtifact(self.release_id, self.run_id, self.attempt, artifact_sha256))


def read_batch_status(dag_run: object, task_instances: list[object], current_pointer: Path,
                      *, release_id: str) -> BatchStatus:
    """Adapt actual Airflow run/task objects and M1 current.json into the read model."""
    run_id = getattr(dag_run, "run_id", None)
    if not isinstance(run_id, str) or not run_id:
        raise ValueError("Airflow DAG run has no run_id")
    relevant = [ti for ti in task_instances if getattr(ti, "dag_run", dag_run) is dag_run]
    if not relevant:
        raise ValueError("Airflow DAG run has no task instances")
    order = {"none": 0, "scheduled": 1, "queued": 2, "running": 3,
             "up_for_retry": 4, "failed": 5, "success": 6}
    states = [getattr(ti, "state", None) or "none" for ti in relevant]
    if any(state not in order for state in states):
        raise ValueError("Airflow returned an unsupported task state")
    state = next((candidate for candidate in ("failed", "up_for_retry", "running", "queued", "scheduled", "none")
                  if candidate in states), "success")
    attempt = max(int(getattr(ti, "try_number", 0) or 0) for ti in relevant)
    if attempt < 1:
        attempt = 1
    published = None
    if current_pointer.exists():
        data = json.loads(current_pointer.read_text(encoding="utf-8"))
        if data.get("release_id") == release_id:
            published = PublishedArtifact(data["release_id"], data["run_id"],
                                          int(data["attempt"]), data["artifact_sha256"])
    return BatchStatus(release_id, run_id, attempt, state, published)
