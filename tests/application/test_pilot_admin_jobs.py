from __future__ import annotations

import base64
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest

from eidos.application.admin_jobs import (
    delete_target_job,
    recoverable_target_jobs,
    register_import_job,
    run_import_job,
)
from eidos.storage.pilot_identity import (
    APPROVED_PILOT_PROFILE_ID,
    PILOT_ADMIN_TENANT_ID,
    PilotPrincipal,
    PilotUserTarget,
)

ROOT = Path(__file__).resolve().parents[2]
import sys
sys.path.insert(0, str(ROOT / "tests/environment"))
from e92_source import authored_control_export  # noqa: E402
from e101_source import authored_two_file_export  # noqa: E402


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

    def get_job(self, tenant_id: str, job_id: UUID):
        if self.job is None or tenant_id != self.job.tenant_id or job_id != self.job.job_id:
            return None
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
        assert tenant_id == self.job.tenant_id and job_id == self.job.job_id
        assert lease_token == self.job.lease_token
        self.job.state = "failed"
        self.job.failure_code = failure_code
        self.job.lease_token = None
        return self.job

    def retry_job(self, tenant_id: str, job_id: UUID):
        assert tenant_id == self.job.tenant_id and job_id == self.job.job_id
        assert self.job.state == "failed"
        self.job.state = "pending"
        self.job.failure_code = None
        return self.job

    def delete_job(self, tenant_id: str, job_id: UUID):
        assert tenant_id == self.job.tenant_id and job_id == self.job.job_id
        if self.job.state in {"pending", "running", "deleted"}:
            return False
        self.job.state = "deleted"
        self.job.intent = {}
        return True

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
        assert 0 <= item_order < 4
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
    source, rights = authored_control_export()

    target, job = register_import_job(
        identity_store,
        job_store,
        _admin(),
        target_user_id="synthetic-user-a",
        idempotency_key="e99-native-job-a",
        filename="e92-control-preference.json",
        content=source,
        rights_manifest_bytes=rights,
    )
    run_import_job(job_store, repository, target.tenant_id, job.job_id, rights)

    assert target.tenant_id == "eidos-v08-user-synthetic-a"
    assert job.state == "completed"
    assert job.attempt == 1
    assert {key: value for key, value in job.checkpoint.items()
            if key not in {"completed_item_orders", "item_request_ids"}} == {
        "phase": "completed",
        "items_total": 4,
        "items_completed": 4,
        "request_status": "completed",
        "accepted_items": 4,
        "quarantined_items": 0,
    }
    assert job.checkpoint["completed_item_orders"] == [0, 1, 2, 3]
    assert job.checkpoint["item_request_ids"] == [
        f"{job.intent['request_id']}-item-{item_order:04d}" for item_order in range(4)
    ]
    assert len(repository.prepared) == len(repository.processed) == 4
    item_request_ids = [request_id for _tenant, request_id, _items in repository.processed]
    assert item_request_ids == [
        f"{job.intent['request_id']}-item-{item_order:04d}" for item_order in range(4)
    ]
    assert all(tenant_id == target.tenant_id for tenant_id, _request_id, _items in repository.processed)
    source_ids = [native_items[0].source_id for _tenant, _request_id, native_items in repository.processed]
    assert len(set(source_ids)) == 4
    assert all(native_items[0].source_sha256
               for _tenant, _request_id, native_items in repository.processed)

    run_import_job(job_store, repository, target.tenant_id, job.job_id, rights)
    assert len(repository.processed) == 4


def test_two_synthetic_files_register_and_replay_without_duplicate_evidence() -> None:
    from eidos.application.admin_jobs import register_import_job_files

    identity_store = _IdentityStore()
    job_store = _AdminJobStore()
    repository = _NativeRepository()
    files, rights = authored_two_file_export()
    target, job = register_import_job_files(
        identity_store, job_store, _admin(), target_user_id="synthetic-user-a",
        idempotency_key="e101-two-file", files=files, rights_manifest_bytes=rights,
    )
    run_import_job(job_store, repository, target.tenant_id, job.job_id, rights)
    assert job.state == "completed"
    assert job.checkpoint["items_total"] == 4
    assert job.checkpoint["items_completed"] == 4
    assert len(repository.processed) == 4
    assert len({request_id for _, request_id, _ in repository.processed}) == 4
    run_import_job(job_store, repository, target.tenant_id, job.job_id, rights)
    assert len(repository.processed) == 4


def test_two_file_job_rechecks_rights_and_resumes_after_native_commit() -> None:
    from eidos.application.admin_jobs import register_import_job_files

    identity_store = _IdentityStore()
    job_store = _AdminJobStore()
    repository = _CommitThenLoseCheckpointRepository()
    files, rights = authored_two_file_export()
    target, job = register_import_job_files(
        identity_store, job_store, _admin(), target_user_id="synthetic-user-a",
        idempotency_key="e101-two-file-retry", files=files, rights_manifest_bytes=rights,
    )
    run_import_job(job_store, repository, target.tenant_id, job.job_id, None)
    assert job.state == "failed" and job.failure_code == "rights_unavailable"
    assert repository.process_calls == []

    job_store.retry_job(target.tenant_id, job.job_id)
    run_import_job(job_store, repository, target.tenant_id, job.job_id, rights)
    assert job.state == "failed"
    assert len(repository.process_calls) == 1
    assert job.checkpoint["items_completed"] == 0

    job_store.retry_job(target.tenant_id, job.job_id)
    run_import_job(job_store, repository, target.tenant_id, job.job_id, rights)
    assert job.state == "completed"
    assert job.checkpoint["items_completed"] == 4
    assert len(repository.process_calls) == 5
    assert len(repository.records) == 4


def test_two_file_readback_authorization_is_exact_and_synthetic_only() -> None:
    from hashlib import sha256
    from eidos.application.source_policy import is_authorized_native_source

    files, rights = authored_two_file_export()
    for filename, content in files:
        provenance = {
            "source_sha256": sha256(content).hexdigest(),
            "source_locator": filename + "#/0",
        }
        assert is_authorized_native_source(rights, provenance)
        assert not is_authorized_native_source(rights + b" ", provenance)
        assert not is_authorized_native_source(
            rights, {**provenance, "source_locator": "owner-file.json#/0"},
        )


def test_two_file_rights_load_only_from_the_pinned_local_manifest(tmp_path, monkeypatch) -> None:
    from eidos.application.runtime_config import load_projection_runtime

    _files, rights = authored_two_file_export()
    rights_path = tmp_path / "synthetic-rights.json"
    rights_path.write_bytes(rights)
    monkeypatch.delenv("EIDOS_QWEN_SNAPSHOT", raising=False)
    monkeypatch.setenv("EIDOS_SYNTHETIC_RIGHTS_MANIFEST", str(rights_path))
    _embedding, loaded = load_projection_runtime()
    assert loaded == rights
    rights_path.write_bytes(rights + b" ")
    with pytest.raises(RuntimeError, match="not approved"):
        load_projection_runtime()


def test_local_job_binds_issued_account_and_reopens_only_after_runtime_gate() -> None:
    from hashlib import sha256
    from eidos.application.admin_jobs import register_local_import_job, run_local_import_job

    identity_store = _IdentityStore()
    job_store = _AdminJobStore()
    repository = _NativeRepository()
    files, _rights = authored_two_file_export()
    sources = tuple((name, sha256(content).hexdigest()) for name, content in files)
    target, job = register_local_import_job(
        identity_store, job_store, _admin(), target_user_id="synthetic-user-a",
        idempotency_key="e101-local-run", approved_sources=sources,
        rights_manifest_sha256="a" * 64,
    )
    assert target.tenant_id == "eidos-v08-user-synthetic-a"
    assert "content_base64" not in str(job.intent)
    assert "path" not in str(job.intent)
    calls = []

    def source_loader():
        calls.append("preflight_then_open")
        return "a" * 64, files

    run_local_import_job(job_store, repository, target.tenant_id, job.job_id, None)
    assert job.state == "failed" and job.failure_code == "rights_unavailable"
    assert calls == [] and repository.processed == []
    job_store.retry_job(target.tenant_id, job.job_id)
    run_local_import_job(
        job_store, repository, target.tenant_id, job.job_id,
        lambda: ("b" * 64, files),
    )
    assert job.state == "failed" and repository.processed == []
    job_store.retry_job(target.tenant_id, job.job_id)
    run_local_import_job(job_store, repository, target.tenant_id, job.job_id, source_loader)
    assert calls == ["preflight_then_open"]
    assert job.state == "completed" and job.checkpoint["items_completed"] == 4
    assert len(repository.processed) == 4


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
            rights_manifest_bytes=b"invalid",
        )
    with pytest.raises(LookupError):
        register_import_job(
            identity_store, job_store, _admin(), target_user_id="not-issued",
            idempotency_key="e99-unknown-target", filename="synthetic.json", content=source,
            rights_manifest_bytes=b"invalid",
        )
    assert job_store.job is None


class _CommitThenLoseCheckpointRepository(_NativeRepository):
    def __init__(self) -> None:
        super().__init__()
        self.records: dict[tuple[str, str], set[int]] = {}
        self.fail_after_commit = True
        self.process_calls: list[tuple[str, str]] = []

    def process_native_request(self, tenant_id: str, request_id: str, native_items):
        key = (tenant_id, request_id)
        self.process_calls.append(key)
        records = self.records.setdefault(key, set())
        records.update(item.item_order for item in native_items)
        if self.fail_after_commit:
            self.fail_after_commit = False
            raise RuntimeError("injected crash after Native commit before checkpoint")
        return SimpleNamespace(request_id=request_id, status="completed", replayed=True)


def test_one_file_commit_before_checkpoint_retry_replays_item_then_resumes_batch() -> None:
    identity_store = _IdentityStore()
    job_store = _AdminJobStore()
    repository = _CommitThenLoseCheckpointRepository()
    source, rights = authored_control_export()
    target, job = register_import_job(
        identity_store, job_store, _admin(), target_user_id="synthetic-user-a",
        idempotency_key="e99-one-file-crash-retry", filename="e92-control-preference.json",
        content=source, rights_manifest_bytes=rights,
    )

    run_import_job(job_store, repository, target.tenant_id, job.job_id, rights)
    assert job.state == "failed" and job.failure_code == "native_import_failed"
    assert job.checkpoint["phase"] == "native_import"
    assert len(repository.records) == 1
    request_id = job.intent["request_id"]
    item_request_id = f"{request_id}-item-0000"
    assert repository.process_calls == [(target.tenant_id, item_request_id)]

    job_store.retry_job(target.tenant_id, job.job_id)
    run_import_job(job_store, repository, target.tenant_id, job.job_id, rights)

    assert job.state == "completed" and job.attempt == 2
    assert job.checkpoint["phase"] == "completed"
    assert repository.process_calls == [
        (target.tenant_id, item_request_id),
        (target.tenant_id, item_request_id),
        *((target.tenant_id, f"{request_id}-item-{order:04d}") for order in range(1, 4)),
    ]
    assert len(repository.records) == 4
    assert all(record_orders == {0} for record_orders in repository.records.values())


def test_admin_job_rejects_unpinned_source_or_missing_rights_before_native_import() -> None:
    identity_store = _IdentityStore()
    job_store = _AdminJobStore()
    source, rights = authored_control_export()

    with pytest.raises(ValueError, match="approved synthetic source"):
        register_import_job(
            identity_store, job_store, _admin(), target_user_id="synthetic-user-a",
            idempotency_key="e99-altered-bytes", filename="e92-control-preference.json",
            content=source + b" ", rights_manifest_bytes=rights,
        )
    with pytest.raises(ValueError, match="approved synthetic source"):
        register_import_job(
            identity_store, job_store, _admin(), target_user_id="synthetic-user-a",
            idempotency_key="e99-no-rights", filename="e92-control-preference.json",
            content=source, rights_manifest_bytes=b"revoked",
        )
    assert job_store.job is None


def test_admin_job_rechecks_persisted_bytes_before_native_retry() -> None:
    identity_store = _IdentityStore()
    job_store = _AdminJobStore()
    repository = _CommitThenLoseCheckpointRepository()
    source, rights = authored_control_export()
    target, job = register_import_job(
        identity_store, job_store, _admin(), target_user_id="synthetic-user-a",
        idempotency_key="e99-persisted-byte-tamper", filename="e92-control-preference.json",
        content=source, rights_manifest_bytes=rights,
    )
    run_import_job(job_store, repository, target.tenant_id, job.job_id, rights)
    assert job.state == "failed" and job.failure_code == "native_import_failed"
    job.intent["content_base64"] = base64.b64encode(source + b"tampered").decode("ascii")
    job_store.retry_job(target.tenant_id, job.job_id)
    run_import_job(job_store, repository, target.tenant_id, job.job_id, rights)

    assert job.state == "failed" and job.failure_code == "rights_unavailable"
    assert len(repository.process_calls) == 1
    assert len(repository.records) == 1


def test_restart_recovery_selects_only_pending_and_expired_lease_jobs() -> None:
    now = datetime.now(timezone.utc)
    pending = SimpleNamespace(job_id=UUID(int=201), state="pending", lease_expires_at=None)
    expired = SimpleNamespace(
        job_id=UUID(int=202), state="running", lease_expires_at=now - timedelta(seconds=1),
    )
    live = SimpleNamespace(
        job_id=UUID(int=203), state="running", lease_expires_at=now + timedelta(seconds=30),
    )
    failed = SimpleNamespace(job_id=UUID(int=204), state="failed", lease_expires_at=None)

    class RecoveryStore:
        def list_jobs(self, tenant_id: str, profile_id: str, *, limit: int):
            assert tenant_id == "eidos-v08-user-synthetic-a"
            assert profile_id == APPROVED_PILOT_PROFILE_ID and limit == 100
            return pending, expired, live, failed

    target, jobs = recoverable_target_jobs(
        _IdentityStore(), RecoveryStore(), "synthetic-user-a",
    )

    assert target.tenant_id == "eidos-v08-user-synthetic-a"
    assert tuple(job.job_id for job in jobs) == (pending.job_id, expired.job_id)


class _FailAfterTwoNativeItemsRepository(_NativeRepository):
    def __init__(self) -> None:
        super().__init__()
        self.records: dict[str, tuple[str, str, str, str]] = {}
        self.request_sources: dict[str, str] = {}
        self.fail_after_two = True
        self.process_calls: list[tuple[str, str]] = []

    def process_native_request(self, tenant_id: str, request_id: str, native_items):
        self.process_calls.append((tenant_id, request_id))
        for item in native_items:
            if self.fail_after_two and len(self.records) == 2 and item.source_id not in self.records:
                self.fail_after_two = False
                raise RuntimeError("injected failure after two committed Native items")
            self.request_sources[request_id] = item.source_id
            self.records.setdefault(item.source_id, (
                item.source_revision, item.source_sha256,
                item.source_locator, item.import_intent,
            ))
        return SimpleNamespace(request_id=request_id, status="completed", replayed=True)

    def get_request_item_status(self, tenant_id: str, request_id: str, item_order: int):
        assert tenant_id == "eidos-v08-user-synthetic-a" and item_order == 0
        source_id = self.request_sources.get(request_id)
        if source_id is None or source_id not in self.records:
            return None
        return SimpleNamespace(item_outcome="accepted", reason_code=None)


def test_four_item_admin_job_resumes_after_two_native_commits_with_lineage() -> None:
    identity_store = _IdentityStore()
    job_store = _AdminJobStore()
    repository = _FailAfterTwoNativeItemsRepository()
    source, rights = authored_control_export()
    target, job = register_import_job(
        identity_store, job_store, _admin(), target_user_id="synthetic-user-a",
        idempotency_key="e100-four-item-resume", filename="e92-control-preference.json",
        content=source, rights_manifest_bytes=rights,
    )

    run_import_job(job_store, repository, target.tenant_id, job.job_id, rights)

    assert job.state == "failed" and job.failure_code == "native_import_failed"
    assert len(repository.records) == 2
    assert job.checkpoint["items_completed"] == 2
    assert job.checkpoint["completed_item_orders"] == [0, 1]
    assert job.checkpoint["item_request_ids"] == [
        f"{job.intent['request_id']}-item-{item_order:04d}" for item_order in range(4)
    ]

    job_store.retry_job(target.tenant_id, job.job_id)
    run_import_job(job_store, repository, target.tenant_id, job.job_id, rights)

    assert job.state == "completed" and job.attempt == 2
    assert job.checkpoint["items_total"] == job.checkpoint["items_completed"] == 4
    assert job.checkpoint["completed_item_orders"] == [0, 1, 2, 3]
    assert len(repository.records) == 4
    assert len(set(repository.records)) == 4
    request_ids = [request_id for _tenant, request_id in repository.process_calls]
    assert request_ids == [
        f"{job.intent['request_id']}-item-0000",
        f"{job.intent['request_id']}-item-0001",
        f"{job.intent['request_id']}-item-0002",
        f"{job.intent['request_id']}-item-0002",
        f"{job.intent['request_id']}-item-0003",
    ]
    assert all(len(lineage[1]) == 64 and "#/" in lineage[2]
               for lineage in repository.records.values())
    assert len({lineage[2] for lineage in repository.records.values()}) == 4


def test_retry_fails_closed_when_checkpointed_native_item_was_revoked() -> None:
    identity_store = _IdentityStore()
    job_store = _AdminJobStore()
    repository = _FailAfterTwoNativeItemsRepository()
    source, rights = authored_control_export()
    target, job = register_import_job(
        identity_store, job_store, _admin(), target_user_id="synthetic-user-a",
        idempotency_key="e100-revoked-child", filename="e92-control-preference.json",
        content=source, rights_manifest_bytes=rights,
    )

    run_import_job(job_store, repository, target.tenant_id, job.job_id, rights)
    assert job.state == "failed" and job.checkpoint["items_completed"] == 2

    first_source_id = repository.request_sources[
        f"{job.intent['request_id']}-item-0000"
    ]
    del repository.records[first_source_id]
    job_store.retry_job(target.tenant_id, job.job_id)
    run_import_job(job_store, repository, target.tenant_id, job.job_id, rights)

    assert job.state == "failed" and job.failure_code == "native_import_failed"
    assert job.checkpoint["items_completed"] == 2
    assert job.checkpoint["completed_item_orders"] == [0, 1]
    assert len(repository.records) == 1


def test_batch_job_delete_revokes_each_child_native_request_before_tombstone(monkeypatch) -> None:
    import eidos.application.admin_jobs as admin_jobs

    identity_store = _IdentityStore()
    job_store = _AdminJobStore()
    base_request_id = "eidos-v08-admin-e100-delete"
    item_request_ids = [f"{base_request_id}-item-{order:04d}" for order in range(4)]
    job_store.register_job(
        tenant_id="eidos-v08-user-synthetic-a",
        profile_id=APPROVED_PILOT_PROFILE_ID,
        intent={"kind": "native_import", "request_id": base_request_id},
    )
    job_store.job.state = "completed"
    job_store.job.checkpoint = {"item_request_ids": item_request_ids}

    class DeleteRepository:
        def __init__(self) -> None:
            self.requests = {
                request_id: [{"item_order": 0}] for request_id in item_request_ids
            }
            self.deleted: list[tuple[str, int]] = []

        def get_request(self, tenant_id: str, request_id: str):
            assert tenant_id == "eidos-v08-user-synthetic-a"
            return {"items": self.requests.get(request_id, [])}

    repository = DeleteRepository()

    def delete_item(repo, *, tenant_id: str, request_id: str, item_order: int):
        assert repo is repository and tenant_id == "eidos-v08-user-synthetic-a"
        repo.deleted.append((request_id, item_order))
        repo.requests[request_id] = []
        return True

    monkeypatch.setattr(admin_jobs, "delete_import_request_item", delete_item)

    delete_target_job(
        identity_store, job_store, repository, "synthetic-user-a", job_store.job.job_id,
    )

    assert repository.deleted == [(request_id, 0) for request_id in item_request_ids]
    assert job_store.job.state == "deleted"
