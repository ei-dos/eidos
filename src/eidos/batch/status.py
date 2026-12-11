"""Batch-only run state and operator action decisions for Airflow 3.2."""

from __future__ import annotations

from dataclasses import dataclass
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
