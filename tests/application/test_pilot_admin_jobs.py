from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest

from eidos.application.admin_jobs import register_import_job, run_import_job
from eidos.storage.pilot_identity import (
    APPROVED_PILOT_PROFILE_ID,
    PILOT_ADMIN_TENANT_ID,
    PilotPrincipal,
    PilotUserTarget,
)

ROOT = Path(__file__).resolve().parents[2]


class _IdentityStore:
    def resolve_issued_user(self, user_id: str, *, profile_id: str):
        if user_id != "synthetic-user-a" or profile_id != APPROVED_PILOT_PROFILE_ID:
            return None
        return PilotUserTarget(
            tenant_id="eidos-v08-user-synthetic-a",
            user_id=user_id,
            profile_id=profile_id,
        )


class _AdminJobStore:
    def __init__(self) -> None:
        self.job = None
        self.checkpoints: list[dict[str, object]] = []
        self.claim_count = 0

    def register_job(self, **values: object):
        self.job = SimpleNamespace(
            job_id=UUID("00000000-0000-4000-8000-000000000099"),
            tenant_id=values["tenant_id"],
            profile_id=values["profile_id"],
            intent=values["intent"],
            state="pending",
            checkpoint={},
            attempt=0,
            lease_token=None,
            failure_code=None,
        )
        return self.job

    def claim_job(self, tenant_id: str, job_id: UUID):
        from eidos.storage.admin_jobs import PilotAdminJobConflict

        if (self.job is None or tenant_id != self.job.tenant_id or job_id != self.job.job_id
                or self.job.state not in {"pending", "running"}):
            raise PilotAdminJobConflict("job is not claimable")
        self.claim_count += 1
        if self.claim_count > 1 and self.job.state == "completed":
            raise PilotAdminJobConflict("job is not claimable")
        self.job.state = "running"
        self.job.attempt += 1
        self.job.lease_token = uuid4()
        return self.job

    def save_checkpoint(self, tenant_id: str, job_id: UUID, checkpoint, *, lease_token):
        assert tenant_id == self.job.tenant_id and job_id == self.job.job_id
        assert lease_token == self.job.lease_token
        self.job.checkpoint = dict(checkpoint)
        self.checkpoints.append(dict(checkpoint))
        return self.job

    def complete_job(self, tenant_id: str, job_id: UUID, lease_token):
        assert tenant_id == self.job.tenant_id and job_id == self.job.job_id
        assert lease_token == self.job.lease_token
        self.job.state = "completed"
        self.job.lease_token = None
        return self.job

    def fail_job(self, tenant_id: str, job_id: UUID, lease_token, failure_code: str):
        raise AssertionError(f"unexpected failure {failure_code} for {tenant_id}/{job_id}/{lease_token}")


class _NativeRepository:
    def __init__(self) -> None:
        self.prepared = []
        self.processed = []

    def prepare_native_request(self, tenant_id: str, request_id: str, native_items):
        self.prepared.append((tenant_id, request_id, tuple(native_items)))

    def process_native_request(self, tenant_id: str, request_id: str, native_items):
        self.processed.append((tenant_id, request_id, tuple(native_items)))
        return SimpleNamespace(request_id=request_id, status="completed", replayed=False)

    def get_request_item_status(self, tenant_id: str, request_id: str, item_order: int):
        assert tenant_id == "eidos-v08-user-synthetic-a"
        assert item_order == 0
        return SimpleNamespace(item_outcome="accepted", reason_code=None)


def _admin() -> PilotPrincipal:
    return PilotPrincipal(
        session_id=UUID("00000000-0000-4000-8000-000000000098"),
        tenant_id=PILOT_ADMIN_TENANT_ID,
        user_id="synthetic-admin-e99",
        profile_id=APPROVED_PILOT_PROFILE_ID,
        role="developer_admin",
    )


def test_admin_job_runs_the_native_import_for_the_server_resolved_user() -> None:
    identity_store = _IdentityStore()
    job_store = _AdminJobStore()
    repository = _NativeRepository()
    source = (ROOT / "tests/ingestion/fixtures/native_chatgpt/export-a/conversations.json").read_bytes()

    target, job = register_import_job(
        identity_store,
        job_store,
        _admin(),
        target_user_id="synthetic-user-a",
        idempotency_key="e99-native-job-a",
        filename="eidos-authored-synthetic-export.json",
        content=source,
    )
    run_import_job(job_store, repository, target.tenant_id, job.job_id)

    assert target.tenant_id == "eidos-v08-user-synthetic-a"
    assert job.state == "completed"
    assert job.attempt == 1
    assert job.checkpoint == {
        "phase": "completed",
        "items_total": 1,
        "items_completed": 1,
        "request_status": "completed",
        "accepted_items": 1,
        "quarantined_items": 0,
    }
    assert len(repository.prepared) == len(repository.processed) == 1
    tenant_id, request_id, native_items = repository.processed[0]
    assert tenant_id == target.tenant_id
    assert request_id == job.intent["request_id"]
    assert native_items[0].source_sha256

    run_import_job(job_store, repository, target.tenant_id, job.job_id)
    assert len(repository.processed) == 1


def test_admin_job_registration_rejects_non_admin_and_unissued_target() -> None:
    identity_store = _IdentityStore()
    job_store = _AdminJobStore()
    source = b'{"synthetic":true}'

    user = PilotPrincipal(
        session_id=UUID("00000000-0000-4000-8000-000000000001"),
        tenant_id="eidos-v08-user-synthetic-a",
        user_id="synthetic-user-a",
        profile_id=APPROVED_PILOT_PROFILE_ID,
        role="user",
    )
    with pytest.raises(PermissionError):
        register_import_job(
            identity_store, job_store, user, target_user_id="synthetic-user-a",
            idempotency_key="e99-user-denied", filename="synthetic.json", content=source,
        )
    with pytest.raises(LookupError):
        register_import_job(
            identity_store, job_store, _admin(), target_user_id="not-issued",
            idempotency_key="e99-unknown-target", filename="synthetic.json", content=source,
        )
    assert job_store.job is None
