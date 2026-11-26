"""Run one version-fenced cumulative Moonphase projection from PostgreSQL outbox."""

from __future__ import annotations

from typing import Any, Protocol


class MoonphaseSnapshotStorage(Protocol):
    def claim_next_moonphase_snapshot(
        self, user_id: str, worker_id: str, *, lease_seconds: int = 60
    ) -> dict[str, Any] | None: ...

    def process_pending_moonphase_snapshot(
        self, user_id: str, snapshot_version: int, lease_token: str
    ) -> dict[str, Any]: ...


def process_moonphase_snapshot(
    storage: MoonphaseSnapshotStorage, user_id: str, worker_id: str,
) -> dict[str, Any] | None:
    """Claim and rebuild one tenant snapshot, or return ``None`` when the queue is empty."""
    if not isinstance(user_id, str) or not user_id:
        raise ValueError("AUTHENTICATED_USER_REQUIRED")
    if not isinstance(worker_id, str) or not worker_id.strip():
        raise ValueError("WORKER_ID_REQUIRED")
    claimed = storage.claim_next_moonphase_snapshot(user_id, worker_id)
    if claimed is None:
        return None
    return storage.process_pending_moonphase_snapshot(
        user_id, claimed["snapshot_version"], claimed["lease_token"]
    )
