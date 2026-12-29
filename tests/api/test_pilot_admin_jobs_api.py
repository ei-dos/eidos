from __future__ import annotations

import base64
import importlib
import json
from pathlib import Path
import sys
from types import SimpleNamespace
from uuid import UUID, uuid4
from datetime import datetime, timezone

from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text

from eidos.storage.pilot_identity import (
    APPROVED_PILOT_PROFILE_ID,
    PILOT_ADMIN_TENANT_ID,
    PilotPrincipal,
)

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests/environment"))
from db_guard import read_env_file  # noqa: E402
from e92_source import authored_control_export  # noqa: E402
from e101_source import authored_two_file_export  # noqa: E402
from v08_pilot import validate_values  # noqa: E402


class _PilotIdentityStore:
    def __init__(self) -> None:
        self.admin = PilotPrincipal(
            session_id=UUID("00000000-0000-4000-8000-000000000099"),
            tenant_id=PILOT_ADMIN_TENANT_ID,
            user_id="synthetic-admin-e99",
            profile_id=APPROVED_PILOT_PROFILE_ID,
            role="developer_admin",
        )
        self.users = {
            "synthetic-user-a": PilotPrincipal(
                session_id=UUID("00000000-0000-4000-8000-000000000001"),
                tenant_id="eidos-v08-user-synthetic-a",
                user_id="synthetic-user-a",
                profile_id=APPROVED_PILOT_PROFILE_ID,
                role="user",
            ),
        }

    def resolve_session(self, token: str, **_kwargs: object):
        if token == "synthetic-admin-session":
            return self.admin
        if token == "synthetic-user-a-session":
            return self.users["synthetic-user-a"]
        if token == "synthetic-user-b-session":
            return self.users.get("synthetic-user-b")
        return None

    def resolve_issued_user(self, user_id: str, *, profile_id: str):
        principal = self.users.get(user_id)
        if principal is None or principal.profile_id != profile_id:
            return None
        return principal


class _PilotAdminJobStore:
    def __init__(self) -> None:
        self.registered: list[dict[str, object]] = []
        self.jobs: dict[UUID, SimpleNamespace] = {}

    def register_job(self, **values: object):
        self.registered.append(values)
        job = SimpleNamespace(
            job_id=uuid4(),
            tenant_id=values["tenant_id"],
            profile_id=values["profile_id"],
            intent=values["intent"],
            state="pending",
            attempt=0,
            failure_code=None,
            checkpoint={},
            lease_expires_at=None,
        )
        self.jobs[job.job_id] = job
        return job

    def get_job(self, tenant_id: str, job_id: UUID):
        job = self.jobs.get(job_id)
        return job if job is not None and job.tenant_id == tenant_id else None

    def list_jobs(self, tenant_id: str, profile_id: str, *, limit: int = 50):
        return tuple(
            job for job in self.jobs.values()
            if job.tenant_id == tenant_id and job.profile_id == profile_id
            and job.state != "deleted"
        )[:limit]

    def retry_job(self, tenant_id: str, job_id: UUID):
        job = self.get_job(tenant_id, job_id)
        if job is None or job.state != "failed":
            raise RuntimeError("job is not retryable")
        job.state = "pending"
        job.failure_code = None
        return job

    def cancel_job(self, tenant_id: str, job_id: UUID):
        job = self.get_job(tenant_id, job_id)
        if job is None or job.state not in {"pending", "failed"}:
            return False
        job.state = "cancelled"
        return True

    def delete_job(self, tenant_id: str, job_id: UUID):
        job = self.get_job(tenant_id, job_id)
        if job is None or job.state in {"pending", "running", "deleted"}:
            return False
        job.state = "deleted"
        job.intent = {}
        job.checkpoint = {}
        job.failure_code = None
        return True


def _api_app(monkeypatch):
    token = "synthetic-e99-existing-bearer-token-123456789"
    monkeypatch.setenv("EIDOS_DATABASE_URL", "sqlite://")
    monkeypatch.setenv("EIDOS_API_PRINCIPALS_JSON", json.dumps({token: "personal-tenant"}))
    monkeypatch.delenv("EIDOS_API_DEMO_SESSION_TOKEN", raising=False)
    monkeypatch.delenv("EIDOS_API_DEMO_TENANT", raising=False)
    monkeypatch.delenv("EIDOS_ANALYTICS_TOKENS_JSON", raising=False)
    monkeypatch.delenv("EIDOS_QWEN_SNAPSHOT", raising=False)
    monkeypatch.delenv("EIDOS_SYNTHETIC_RIGHTS_MANIFEST", raising=False)

    module = importlib.import_module("eidos.api.app")
    fake_engine = SimpleNamespace(dispose=lambda: None)
    empty_repository = SimpleNamespace(get_request=lambda *_args: None)
    identity_store = _PilotIdentityStore()
    job_store = _PilotAdminJobStore()
    monkeypatch.setattr(module, "create_engine", lambda *_args, **_kwargs: fake_engine)
    monkeypatch.setattr(module, "PostgresRepository", lambda _engine: empty_repository)
    monkeypatch.setattr(module, "PilotIdentityStore", lambda _engine: identity_store)
    _source, rights = authored_control_export()
    monkeypatch.setattr(module, "load_projection_runtime", lambda: (None, rights))

    app = module.create_app()
    app.state.pilot_admin_job_store = job_store
    from eidos.application import admin_jobs

    monkeypatch.setattr(admin_jobs, "run_import_job", lambda *_args: None)
    return app, identity_store, job_store


def test_batch_route_uses_issued_target_and_pinned_two_file_rights(monkeypatch) -> None:
    app, _identity_store, job_store = _api_app(monkeypatch)
    files, rights = authored_two_file_export()
    app.state.synthetic_rights_manifest = rights
    body = {
        "target_user_id": "synthetic-user-a", "idempotency_key": "e101-two-file-api",
        "files": [
            {"filename": name, "content_base64": base64.b64encode(content).decode("ascii")}
            for name, content in files
        ],
    }
    with TestClient(app, base_url="http://127.0.0.1", client=("127.0.0.1", 43121)) as client:
        client.headers.update({"Origin": "http://127.0.0.1"})
        client.cookies.set("eidos_pilot_session", "synthetic-admin-session")
        created = client.post("/v1/admin/jobs/batch", json=body)
        assert created.status_code == 202
        assert job_store.registered[-1]["tenant_id"] == "eidos-v08-user-synthetic-a"
        assert len(job_store.registered[-1]["intent"]["files"]) == 2
        tampered = client.post(
            "/v1/admin/jobs/batch",
            json={**body, "idempotency_key": "e101-tampered", "files": [
                body["files"][0],
                {**body["files"][1], "content_base64": base64.b64encode(files[1][1] + b"x").decode("ascii")},
            ]},
        )
        assert tampered.status_code == 422
        assert len(job_store.registered) == 1
        forbidden = client.post("/v1/admin/jobs/batch", json={**body, "tenant_id": "other"})
        assert forbidden.status_code == 422
        _legacy_source, legacy_rights = authored_control_export()
        app.state.synthetic_rights_manifest = legacy_rights
        unavailable = client.post(
            "/v1/admin/jobs/batch", json={**body, "idempotency_key": "e101-wrong-rights"},
        )
        assert unavailable.status_code == 422
        client.cookies.set("eidos_pilot_session", "synthetic-user-a-session")
        non_admin = client.post("/v1/admin/jobs/batch", json=body)
        assert non_admin.status_code == 403
        assert len(job_store.registered) == 1


def test_admin_job_post_resolves_issued_user_and_rejects_client_tenant(monkeypatch) -> None:
    app, identity_store, job_store = _api_app(monkeypatch)
    identity_store.users["synthetic-user-b"] = PilotPrincipal(
        session_id=UUID("00000000-0000-4000-8000-000000000002"),
        tenant_id="eidos-v08-user-synthetic-b", user_id="synthetic-user-b",
        profile_id=APPROVED_PILOT_PROFILE_ID, role="user",
    )
    source, _rights = authored_control_export()
    encoded = base64.b64encode(source).decode("ascii")
    request = {
        "target_user_id": "synthetic-user-a",
        "idempotency_key": f"e99-synthetic-{uuid4()}",
        "filename": "e92-control-preference.json",
        "content_base64": encoded,
    }

    with TestClient(app, base_url="http://127.0.0.1", client=("127.0.0.1", 43121)) as client:
        client.headers.update({"Origin": "http://127.0.0.1"})
        unauthenticated = client.post("/v1/admin/jobs", json=request)
        client.cookies.set("eidos_pilot_session", "synthetic-admin-session")
        created = client.post("/v1/admin/jobs", json=request)
        foreign_origin = client.post(
            "/v1/admin/jobs",
            json={**request, "idempotency_key": f"e99-foreign-origin-{uuid4()}"},
            headers={"Origin": "https://attacker.example"},
        )
        tampered_upload = client.post(
            "/v1/admin/jobs",
            json={**request, "idempotency_key": f"e99-tampered-{uuid4()}",
                  "content_base64": base64.b64encode(source + b"tampered").decode("ascii")},
        )
        assert created.status_code == 202

        forged_tenant = client.post(
            "/v1/admin/jobs", json={**request, "tenant_id": "caller-selected-tenant"},
        )
        job_id = created.json()["job_id"]
        job_store.jobs[UUID(job_id)].state = "completed"
        job_store.jobs[UUID(job_id)].checkpoint = {
            "phase": "completed", "items_total": 1, "items_completed": 1,
            "request_status": "completed", "accepted_items": 1, "quarantined_items": 0,
        }
        status = client.get(f"/v1/admin/jobs/synthetic-user-a/{job_id}")
        listed = client.get("/v1/admin/jobs/synthetic-user-a")
        admin_progress_denied = client.get("/v1/pilot/import-progress")
        client.cookies.set("eidos_pilot_session", "synthetic-user-a-session")
        own_progress = client.get("/v1/pilot/import-progress")
        client.cookies.set("eidos_pilot_session", "synthetic-user-b-session")
        foreign_progress = client.get("/v1/pilot/import-progress")
        client.cookies.set("eidos_pilot_session", "synthetic-admin-session")
        foreign_target = client.get(f"/v1/admin/jobs/synthetic-user-b/{job_id}")
        job_store.jobs[UUID(job_id)].state = "failed"
        job_store.jobs[UUID(job_id)].failure_code = "native_import_failed"
        retried = client.post(f"/v1/admin/jobs/synthetic-user-a/{job_id}/retry")
        cancelled = client.post(f"/v1/admin/jobs/synthetic-user-a/{job_id}/cancel")
        deleted = client.delete(f"/v1/admin/jobs/synthetic-user-a/{job_id}")
        running_created = client.post(
            "/v1/admin/jobs", json={**request, "idempotency_key": f"e99-running-{uuid4()}"},
        )
        running_id = running_created.json()["job_id"]
        job_store.jobs[UUID(running_id)].state = "running"
        running_cancel = client.post(f"/v1/admin/jobs/synthetic-user-a/{running_id}/cancel")
        running_retry = client.post(f"/v1/admin/jobs/synthetic-user-a/{running_id}/retry")
        running_delete = client.delete(f"/v1/admin/jobs/synthetic-user-a/{running_id}")
        client.cookies.set("eidos_pilot_session", "synthetic-user-a-session")
        user_denied = client.post("/v1/admin/jobs", json=request)

    assert unauthenticated.status_code == 401
    assert foreign_origin.status_code == 403
    assert tampered_upload.status_code == 422
    assert forged_tenant.status_code == 422
    assert status.status_code == 200
    assert status.json()["state"] == "completed"
    assert "tenant_id" not in status.json()
    assert status.json()["result_status"] == "completed"
    assert status.json()["accepted_items"] == 1
    assert status.json()["quarantined_items"] == 0
    assert listed.status_code == 200
    assert len(listed.json()["jobs"]) == 1
    assert admin_progress_denied.status_code == 403
    assert own_progress.status_code == 200
    assert own_progress.json()["jobs"][0]["items_completed"] == 1
    assert foreign_progress.status_code == 200 and foreign_progress.json()["jobs"] == []
    assert "tenant_id" not in listed.text
    assert foreign_target.status_code == 404
    assert retried.status_code == 202 and retried.json()["state"] == "pending"
    assert cancelled.status_code == 200 and cancelled.json()["state"] == "cancelled"
    assert deleted.status_code == 204
    assert running_created.status_code == 202
    assert running_cancel.status_code == 409
    assert running_retry.status_code == 409
    assert running_delete.status_code == 409
    assert user_denied.status_code == 403
    assert len(job_store.registered) == 2
    assert job_store.registered[0]["tenant_id"] == "eidos-v08-user-synthetic-a"
    assert job_store.registered[0]["profile_id"] == APPROVED_PILOT_PROFILE_ID
    assert job_store.registered[1]["tenant_id"] == "eidos-v08-user-synthetic-a"
    assert "tenant_id" not in created.json()


def test_issued_user_partial_preview_is_read_only_and_tenant_scoped(monkeypatch) -> None:
    app, identity_store, job_store = _api_app(monkeypatch)
    identity_store.users["synthetic-user-b"] = PilotPrincipal(
        session_id=UUID("00000000-0000-4000-8000-000000000002"),
        tenant_id="eidos-v08-user-synthetic-b", user_id="synthetic-user-b",
        profile_id=APPROVED_PILOT_PROFILE_ID, role="user",
    )
    routes = importlib.import_module("eidos.api.routes.admin_jobs")
    job_id = uuid4()
    job_store.jobs[job_id] = SimpleNamespace(
        job_id=job_id, tenant_id="eidos-v08-user-synthetic-a",
        profile_id=APPROVED_PILOT_PROFILE_ID, state="completed",
        checkpoint={"phase": "completed", "items_total": 2, "items_completed": 2,
                    "item_request_ids": ["synthetic-0", "synthetic-1"],
                    "completed_item_orders": [0, 1], "accepted_items": 2, "quarantined_items": 0},
    )
    snapshot = SimpleNamespace(
        active_cell_count=1, geometry_version="approved-geometry",
        start_utc=datetime(2026, 1, 1, tzinfo=timezone.utc),
        end_utc=datetime(2026, 1, 2, tzinfo=timezone.utc),
        cell_states=(SimpleNamespace(
            slot_id="synthetic-cell", coordinates=(0.0, 0.0, 1.0),
            frequency=1.0, brightness=0.8, observation_count=1,
        ),),
    )
    monkeypatch.setattr(routes, "committed_partial_preview", lambda *_args, **_kwargs: (snapshot, 1, 2, 7))
    with TestClient(app, base_url="http://127.0.0.1", client=("127.0.0.1", 43121)) as client:
        anonymous = client.get(f"/v1/pilot/import-progress/{job_id}/preview")
        client.cookies.set("eidos_pilot_session", "synthetic-admin-session")
        admin = client.get(f"/v1/pilot/import-progress/{job_id}/preview")
        client.cookies.set("eidos_pilot_session", "synthetic-user-b-session")
        foreign = client.get(f"/v1/pilot/import-progress/{job_id}/preview")
        client.cookies.set("eidos_pilot_session", "synthetic-user-a-session")
        own = client.get(f"/v1/pilot/import-progress/{job_id}/preview")
    assert anonymous.status_code == 401
    assert admin.status_code == 403
    assert foreign.status_code == 404
    assert own.status_code == 200
    assert own.json()["status"] == "partial"
    assert own.json()["projected_items"] == 1
    assert own.json()["active_cell_count"] == 1
    assert "stored_snapshot_id" not in own.text


def test_admin_can_trigger_recovery_of_persisted_pending_job_after_restart(monkeypatch) -> None:
    app, _identity_store, job_store = _api_app(monkeypatch)
    job = job_store.register_job(
        tenant_id="eidos-v08-user-synthetic-a",
        profile_id=APPROVED_PILOT_PROFILE_ID,
        idempotency_key="e99-restart-pending",
        intent={"kind": "native_import"},
    )
    calls = []
    from eidos.application import admin_jobs
    monkeypatch.setattr(admin_jobs, "run_import_job", lambda *args: calls.append(args))

    with TestClient(app, base_url="http://127.0.0.1", client=("127.0.0.1", 43122)) as client:
        client.headers.update({"Origin": "http://127.0.0.1"})
        client.cookies.set("eidos_pilot_session", "synthetic-admin-session")
        response = client.post("/v1/admin/jobs/synthetic-user-a/recover")
        foreign = client.post("/v1/admin/jobs/synthetic-user-b/recover")
        client.cookies.set("eidos_pilot_session", "synthetic-user-a-session")
        user_denied = client.post("/v1/admin/jobs/synthetic-user-a/recover")

    assert response.status_code == 202
    assert response.json() == {"scheduled_jobs": 1}
    assert foreign.status_code == 404
    assert user_denied.status_code == 403
    assert len(calls) == 1
    assert calls[0][3] == job.job_id


def test_authorized_processed_job_delete_revokes_native_items_before_tombstone(monkeypatch) -> None:
    app, _identity_store, job_store = _api_app(monkeypatch)
    job = job_store.register_job(
        tenant_id="eidos-v08-user-synthetic-a",
        profile_id=APPROVED_PILOT_PROFILE_ID,
        idempotency_key="e99-delete-processed-file",
        intent={"kind": "native_import", "request_id": "e99-native-processed"},
    )
    job.state = "completed"
    repository = SimpleNamespace(items=[
        {"item_order": item_order} for item_order in range(4)
    ])
    app.state.repository = repository
    deleted_orders = []

    def delete_native_item(repo, *, tenant_id: str, request_id: str, item_order: int):
        assert repo is repository
        assert tenant_id == "eidos-v08-user-synthetic-a"
        assert request_id == "e99-native-processed"
        repo.items = [item for item in repo.items if item["item_order"] != item_order]
        deleted_orders.append(item_order)
        return True

    from eidos.application import admin_jobs
    monkeypatch.setattr(admin_jobs, "delete_import_request_item", delete_native_item, raising=False)
    repository.get_request = lambda _tenant, _request: {"items": repository.items}
    delete_job = job_store.delete_job

    def tombstone_after_native_delete(tenant_id: str, job_id: UUID):
        assert repository.items == []
        return delete_job(tenant_id, job_id)

    monkeypatch.setattr(job_store, "delete_job", tombstone_after_native_delete)

    with TestClient(app, base_url="http://127.0.0.1", client=("127.0.0.1", 43123)) as client:
        client.headers.update({"Origin": "http://127.0.0.1"})
        client.cookies.set("eidos_pilot_session", "synthetic-admin-session")
        deleted = client.delete(f"/v1/admin/jobs/synthetic-user-a/{job.job_id}")
        replay = client.delete(f"/v1/admin/jobs/synthetic-user-a/{job.job_id}")

    assert deleted.status_code == 204
    assert replay.status_code == 404
    assert deleted_orders == [0, 1, 2, 3]
    assert repository.items == []
    assert job.state == "deleted"

    cancel_job = job_store.register_job(
        tenant_id="eidos-v08-user-synthetic-a",
        profile_id=APPROVED_PILOT_PROFILE_ID,
        idempotency_key="e99-cancel-job-only",
        intent={"kind": "native_import", "request_id": "e99-native-cancel"},
    )
    cancel_job.state = "failed"
    repository.items = [{"item_order": item_order} for item_order in range(4)]
    with TestClient(app, base_url="http://127.0.0.1", client=("127.0.0.1", 43124)) as client:
        client.headers.update({"Origin": "http://127.0.0.1"})
        client.cookies.set("eidos_pilot_session", "synthetic-admin-session")
        cancelled = client.post(
            f"/v1/admin/jobs/synthetic-user-a/{cancel_job.job_id}/cancel"
        )
    assert cancelled.status_code == 200
    assert cancelled.json()["state"] == "cancelled"
    assert [item["item_order"] for item in repository.items] == [0, 1, 2, 3]
    assert deleted_orders == [0, 1, 2, 3]


def test_guarded_postgres_delete_revokes_native_results_and_fences_replay(monkeypatch) -> None:
    from eidos.application.native_import import delete_import_request_item, import_native_exports
    from eidos.storage.pilot_identity import PilotUserTarget

    values = read_env_file(ROOT / "tests/environment/.env.v08.example")
    validate_values(values)
    database_url = values["EIDOS_V08_DATABASE_URL"]
    cleanup_engine = create_engine(database_url, pool_pre_ping=True)
    tenant_id = f"eidos-v08-user-e99-{uuid4().hex}"
    request_id = f"e99-native-delete-{uuid4().hex}"
    profile_id = APPROVED_PILOT_PROFILE_ID
    source, rights = authored_control_export()
    token = "synthetic-e99-db-admin-cookie-token-123456789"
    admin = _PilotIdentityStore().admin

    class IdentityStore:
        def resolve_session(self, session_token: str):
            return admin if session_token == "synthetic-e99-db-admin-session" else None

        def resolve_issued_user(self, user_id: str, *, profile_id: str):
            if user_id != "synthetic-user-e99" or profile_id != APPROVED_PILOT_PROFILE_ID:
                return None
            return PilotUserTarget(tenant_id, user_id, profile_id)

    monkeypatch.setenv("EIDOS_DATABASE_URL", database_url)
    monkeypatch.setenv("EIDOS_API_PRINCIPALS_JSON", json.dumps({token: "unused-personal-tenant"}))
    monkeypatch.delenv("EIDOS_API_DEMO_SESSION_TOKEN", raising=False)
    monkeypatch.delenv("EIDOS_API_DEMO_TENANT", raising=False)
    monkeypatch.delenv("EIDOS_ANALYTICS_TOKENS_JSON", raising=False)
    module = importlib.import_module("eidos.api.app")
    monkeypatch.setattr(module, "load_projection_runtime", lambda: (None, rights))
    app = module.create_app()
    app.state.pilot_identity_store = IdentityStore()
    repository = app.state.repository
    job_store = app.state.pilot_admin_job_store
    job = None

    try:
        imported = import_native_exports(
            [("e92-control-preference.json", source)],
            export_namespace=request_id,
            tenant_id=tenant_id,
            request_id=request_id,
            repository=repository,
            import_intent="eidos-v08-admin-job-v1",
        )
        assert len(imported.outcomes) == 4
        assert all(repository.get_request_item_status(tenant_id, request_id, order) is not None
                   for order in range(4))
        job = job_store.register_job(
            tenant_id=tenant_id,
            profile_id=profile_id,
            idempotency_key=request_id,
            intent={"kind": "native_import", "request_id": request_id},
        )
        claimed = job_store.claim_job(tenant_id, job.job_id)
        job_store.complete_job(tenant_id, job.job_id, claimed.lease_token)

        with TestClient(app, base_url="http://127.0.0.1", client=("127.0.0.1", 43125)) as client:
            client.headers.update({"Origin": "http://127.0.0.1"})
            client.cookies.set("eidos_pilot_session", "synthetic-e99-db-admin-session")
            deleted = client.delete(f"/v1/admin/jobs/synthetic-user-e99/{job.job_id}")
            replay = client.delete(f"/v1/admin/jobs/synthetic-user-e99/{job.job_id}")
            request = repository.get_request(tenant_id, request_id)
            statuses = [repository.get_request_item_status(tenant_id, request_id, order)
                        for order in range(4)]

        assert deleted.status_code == 204
        assert replay.status_code == 404
        assert request is not None
        assert request["items"] == []
        assert statuses == [None, None, None, None]
    finally:
        try:
            if job is not None:
                with cleanup_engine.begin() as connection:
                    connection.execute(text("SELECT set_config('eidos.tenant_id',:tenant,true)"),
                                       {"tenant": tenant_id})
                    connection.execute(text(
                        "DELETE FROM eidos_pilot_admin_jobs WHERE tenant_id=:tenant AND job_id=:job"
                    ), {"tenant": tenant_id, "job": job.job_id})
            request = repository.get_request(tenant_id, request_id)
            while request is not None and request.get("items"):
                item_order = request["items"][0]["item_order"]
                delete_import_request_item(
                    repository, tenant_id=tenant_id, request_id=request_id,
                    item_order=item_order,
                )
                request = repository.get_request(tenant_id, request_id)
        finally:
            cleanup_engine.dispose()


def test_guarded_postgres_four_item_job_resumes_deletes_and_blocks_revoked_retry(monkeypatch) -> None:
    from eidos.application.native_import import delete_import_request_item
    from eidos.application.admin_jobs import delete_target_job
    from eidos.storage.pilot_identity import PilotPrincipal, PilotUserTarget

    values = read_env_file(ROOT / "tests/environment/.env.v08.example")
    validate_values(values)
    database_url = values["EIDOS_V08_DATABASE_URL"]
    cleanup_engine = create_engine(database_url, pool_pre_ping=True)
    tenant_id = f"eidos-v08-user-e100-{uuid4().hex}"
    profile_id = APPROVED_PILOT_PROFILE_ID
    source, rights = authored_control_export()
    admin = PilotPrincipal(
        session_id=uuid4(), tenant_id=PILOT_ADMIN_TENANT_ID,
        user_id="synthetic-admin-e100", profile_id=profile_id,
        role="developer_admin",
    )

    class IdentityStore:
        def resolve_session(self, session_token: str):
            return admin if session_token == "synthetic-e100-db-admin-session" else None

        def resolve_issued_user(self, user_id: str, *, profile_id: str):
            if user_id != "synthetic-user-e100" or profile_id != APPROVED_PILOT_PROFILE_ID:
                return None
            return PilotUserTarget(tenant_id, user_id, profile_id)

    monkeypatch.setenv("EIDOS_DATABASE_URL", database_url)
    monkeypatch.setenv(
        "EIDOS_API_PRINCIPALS_JSON",
        json.dumps({"synthetic-e100-unused-personal-token-123456": "unused-personal-tenant"}),
    )
    monkeypatch.delenv("EIDOS_API_DEMO_SESSION_TOKEN", raising=False)
    monkeypatch.delenv("EIDOS_API_DEMO_TENANT", raising=False)
    monkeypatch.delenv("EIDOS_ANALYTICS_TOKENS_JSON", raising=False)
    module = importlib.import_module("eidos.api.app")
    monkeypatch.setattr(module, "load_projection_runtime", lambda: (None, rights))
    app = module.create_app()
    app.state.pilot_identity_store = IdentityStore()
    repository = app.state.repository
    job_store = app.state.pilot_admin_job_store
    original_process = repository.process_native_request
    original_prepare = repository.prepare_native_request
    process_calls: list[str] = []
    prepare_calls: list[str] = []
    fault = {"enabled": False, "calls": 0}

    def record_process(tenant: str, request: str, native_items):
        process_calls.append(request)
        return original_process(tenant, request, native_items)

    def fail_after_two(tenant: str, request: str, native_items):
        prepare_calls.append(request)
        if fault["enabled"]:
            fault["calls"] += 1
            if fault["calls"] == 3:
                fault["enabled"] = False
                raise RuntimeError("injected guarded failure after two Native commits")
        return original_prepare(tenant, request, native_items)

    monkeypatch.setattr(repository, "process_native_request", record_process)
    monkeypatch.setattr(repository, "prepare_native_request", fail_after_two)
    job_ids: list[UUID] = []
    try:
        with TestClient(app, base_url="http://127.0.0.1", client=("127.0.0.1", 43126)) as client:
            client.headers.update({"Origin": "http://127.0.0.1"})
            client.cookies.set("eidos_pilot_session", "synthetic-e100-db-admin-session")

            def create_failed_four_item_job(key: str):
                fault["enabled"] = True
                fault["calls"] = 0
                created = client.post("/v1/admin/jobs", json={
                    "target_user_id": "synthetic-user-e100",
                    "idempotency_key": key,
                    "filename": "e92-control-preference.json",
                    "content_base64": base64.b64encode(source).decode("ascii"),
                })
                assert created.status_code == 202
                job_id = UUID(created.json()["job_id"])
                job_ids.append(job_id)
                job = job_store.get_job(tenant_id, job_id)
                assert job is not None and job.state == "failed"
                assert job.checkpoint["items_total"] == 4
                assert job.checkpoint["items_completed"] == 2
                assert job.checkpoint["completed_item_orders"] == [0, 1]
                assert len(job.checkpoint["item_request_ids"]) == 4
                return job

            resumable = create_failed_four_item_job(f"e100-pg-resume-{uuid4()}")
            resumable_ids = resumable.checkpoint["item_request_ids"]
            assert all(
                repository.get_request_item_status(tenant_id, child_id, 0).item_outcome
                in {"accepted", "duplicate"}
                for child_id in resumable_ids[:2]
            )
            retry = client.post(
                f"/v1/admin/jobs/synthetic-user-e100/{resumable.job_id}/retry"
            )
            assert retry.status_code == 202
            completed = client.get(
                f"/v1/admin/jobs/synthetic-user-e100/{resumable.job_id}"
            )
            assert completed.status_code == 200
            assert completed.json()["state"] == "completed"
            assert completed.json()["items_completed"] == 4
            source_ids = []
            for child_id in resumable_ids:
                request = repository.get_request(tenant_id, child_id)
                assert request is not None and len(request["items"]) == 1
                source_ids.append(request["items"][0]["source_id"])
                assert repository.get_request_item_status(tenant_id, child_id, 0) is not None
            assert len(set(source_ids)) == 4

            deleted = client.delete(
                f"/v1/admin/jobs/synthetic-user-e100/{resumable.job_id}"
            )
            delete_replay = client.delete(
                f"/v1/admin/jobs/synthetic-user-e100/{resumable.job_id}"
            )
            assert deleted.status_code == 204 and delete_replay.status_code == 404
            for child_id in resumable_ids:
                request = repository.get_request(tenant_id, child_id)
                assert request is None or request["items"] == []
                assert repository.get_request_item_status(tenant_id, child_id, 0) is None

            revoked = create_failed_four_item_job(f"e100-pg-revoked-{uuid4()}")
            revoked_ids = revoked.checkpoint["item_request_ids"]
            delete_import_request_item(
                repository, tenant_id=tenant_id, request_id=revoked_ids[0], item_order=0,
            )
            assert repository.get_request_item_status(tenant_id, revoked_ids[0], 0) is None
            call_counts_before_retry = (len(prepare_calls), len(process_calls))
            retry_revoked = client.post(
                f"/v1/admin/jobs/synthetic-user-e100/{revoked.job_id}/retry"
            )
            assert retry_revoked.status_code == 202
            revoked_status = client.get(
                f"/v1/admin/jobs/synthetic-user-e100/{revoked.job_id}"
            )
            assert revoked_status.status_code == 200
            assert revoked_status.json()["state"] == "failed"
            assert revoked_status.json()["failure_code"] == "native_import_failed"
            assert revoked_status.json()["items_completed"] == 2
            assert (len(prepare_calls), len(process_calls)) == call_counts_before_retry

            cleanup_deleted = client.delete(
                f"/v1/admin/jobs/synthetic-user-e100/{revoked.job_id}"
            )
            assert cleanup_deleted.status_code == 204
            for child_id in revoked_ids:
                request = repository.get_request(tenant_id, child_id)
                assert request is None or request["items"] == []
                assert repository.get_request_item_status(tenant_id, child_id, 0) is None
    finally:
        for job_id in job_ids:
            current = job_store.get_job(tenant_id, job_id)
            if current is not None and current.state not in {"deleted", "pending", "running"}:
                try:
                    delete_target_job(
                        app.state.pilot_identity_store, job_store, repository,
                        "synthetic-user-e100", job_id,
                    )
                except Exception:
                    pass
        try:
            with cleanup_engine.begin() as connection:
                connection.execute(
                    text("SELECT set_config('eidos.tenant_id',:tenant,true)"),
                    {"tenant": tenant_id},
                )
                for job_id in job_ids:
                    connection.execute(
                        text("DELETE FROM eidos_pilot_admin_jobs "
                             "WHERE tenant_id=:tenant AND job_id=:job"),
                        {"tenant": tenant_id, "job": job_id},
                    )
        finally:
            cleanup_engine.dispose()


def test_guarded_two_file_batch_import_and_delete_preserve_native_lineage(monkeypatch) -> None:
    from hashlib import sha256
    from eidos.application.admin_jobs import (
        delete_target_job, register_local_import_job, run_local_import_job,
    )
    from eidos.storage.pilot_identity import PilotUserTarget

    values = read_env_file(ROOT / "tests/environment/.env.v08.example")
    validate_values(values)
    database_url = values["EIDOS_V08_DATABASE_URL"]
    tenant_id = f"eidos-v08-user-e101-{uuid4().hex}"
    admin = _PilotIdentityStore().admin
    files, rights = authored_two_file_export()

    class IdentityStore:
        def resolve_session(self, token: str):
            return admin if token == "synthetic-e101-db-admin-session" else None

        def resolve_issued_user(self, user_id: str, *, profile_id: str):
            if user_id == "synthetic-user-e101" and profile_id == APPROVED_PILOT_PROFILE_ID:
                return PilotUserTarget(tenant_id, user_id, profile_id)
            return None

    monkeypatch.setenv("EIDOS_DATABASE_URL", database_url)
    monkeypatch.setenv("EIDOS_API_PRINCIPALS_JSON", json.dumps({
        "synthetic-e101-unused-personal-token-123456": "unused-personal-tenant",
    }))
    monkeypatch.delenv("EIDOS_API_DEMO_SESSION_TOKEN", raising=False)
    monkeypatch.delenv("EIDOS_API_DEMO_TENANT", raising=False)
    monkeypatch.delenv("EIDOS_ANALYTICS_TOKENS_JSON", raising=False)
    module = importlib.import_module("eidos.api.app")
    monkeypatch.setattr(module, "load_projection_runtime", lambda: (None, rights))
    app = module.create_app()
    app.state.pilot_identity_store = IdentityStore()
    job_id = None
    local_job_id = None
    cleanup_engine = create_engine(database_url, pool_pre_ping=True)
    try:
        with TestClient(app, base_url="http://127.0.0.1", client=("127.0.0.1", 43127)) as client:
            client.headers.update({"Origin": "http://127.0.0.1"})
            client.cookies.set("eidos_pilot_session", "synthetic-e101-db-admin-session")
            body = {
                "target_user_id": "synthetic-user-e101",
                "idempotency_key": f"e101-pg-two-file-{uuid4()}",
                "files": [{"filename": name, "content_base64": base64.b64encode(content).decode("ascii")}
                          for name, content in files],
            }
            created = client.post("/v1/admin/jobs/batch", json=body)
            assert created.status_code == 202
            job_id = UUID(created.json()["job_id"])
            job = app.state.pilot_admin_job_store.get_job(tenant_id, job_id)
            assert job is not None and job.state == "completed"
            assert job.checkpoint["items_completed"] == 4
            request_ids = job.checkpoint["item_request_ids"]
            assert len(set(request_ids)) == 4
            observed_hashes = {
                app.state.repository.get_request(tenant_id, request_id)["items"][0]["source_sha256"]
                for request_id in request_ids
            }
            assert observed_hashes == {sha256(content).hexdigest() for _, content in files}
            replay = client.post("/v1/admin/jobs/batch", json=body)
            assert replay.status_code == 202 and replay.json()["job_id"] == str(job_id)
            deleted = client.delete(f"/v1/admin/jobs/synthetic-user-e101/{job_id}")
            assert deleted.status_code == 204
            for request_id in request_ids:
                request = app.state.repository.get_request(tenant_id, request_id)
                assert request is None or request["items"] == []
                assert app.state.repository.get_request_item_status(tenant_id, request_id, 0) is None
            target, local_job = register_local_import_job(
                app.state.pilot_identity_store,
                app.state.pilot_admin_job_store,
                admin,
                target_user_id="synthetic-user-e101",
                idempotency_key=f"e101-pg-local-{uuid4()}",
                approved_sources=tuple((name, sha256(content).hexdigest())
                                       for name, content in files),
                rights_manifest_sha256="a" * 64,
            )
            local_job_id = local_job.job_id
            assert "content_base64" not in str(local_job.intent)
            run_local_import_job(
                app.state.pilot_admin_job_store, app.state.repository,
                target.tenant_id, local_job_id, lambda: ("a" * 64, files),
            )
            local_job = app.state.pilot_admin_job_store.get_job(tenant_id, local_job_id)
            assert local_job is not None and local_job.state == "completed"
            assert local_job.checkpoint["items_completed"] == 4
            delete_target_job(
                app.state.pilot_identity_store, app.state.pilot_admin_job_store,
                app.state.repository, "synthetic-user-e101", local_job_id,
            )
    finally:
        if job_id is not None or local_job_id is not None:
            with cleanup_engine.begin() as connection:
                connection.execute(text("SELECT set_config('eidos.tenant_id',:tenant,true)"),
                                   {"tenant": tenant_id})
                for owned_job_id in (job_id, local_job_id):
                    if owned_job_id is not None:
                        connection.execute(
                            text("DELETE FROM eidos_pilot_admin_jobs WHERE tenant_id=:tenant AND job_id=:job"),
                            {"tenant": tenant_id, "job": owned_job_id},
                        )
        cleanup_engine.dispose()


def test_guarded_admin_child_projects_exact_evidence_lineage_and_measures_runner(monkeypatch) -> None:
    from hashlib import sha256
    from sqlalchemy import event

    from eidos.application import admin_jobs, projection
    from eidos.hlm.embedding import EMBEDDING_VERSION, MODEL_REVISION
    from eidos.pdm.approved_bridge import APPROVED_MEANING_ID
    from eidos.pdm.meaning_catalog import load_approved_catalog
    from eidos.storage.meaning_vectors import MeaningVectorSearchHit
    from eidos.storage.pilot_identity import PilotUserTarget

    values = read_env_file(ROOT / "tests/environment/.env.v08.example")
    validate_values(values)
    database_url = values["EIDOS_V08_DATABASE_URL"]
    cleanup_engine = create_engine(database_url, pool_pre_ping=True)
    tenant_id = f"eidos-v08-user-e100-lineage-{uuid4().hex}"
    admin_session = "synthetic-e100-lineage-admin-session"
    user_token = "synthetic-e100-lineage-user-token-123456789"
    source, rights = authored_control_export()

    class IdentityStore:
        def resolve_session(self, session_token: str):
            if session_token != admin_session:
                return None
            return PilotPrincipal(
                session_id=uuid4(), tenant_id=PILOT_ADMIN_TENANT_ID,
                user_id="synthetic-admin-e100-lineage",
                profile_id=APPROVED_PILOT_PROFILE_ID, role="developer_admin",
            )

        def resolve_issued_user(self, user_id: str, *, profile_id: str):
            if user_id != "synthetic-user-e100-lineage" or profile_id != APPROVED_PILOT_PROFILE_ID:
                return None
            return PilotUserTarget(tenant_id, user_id, profile_id)

    class StructuralEmbedding:
        def embed(self, _text: str) -> tuple[float, ...]:
            return (1.0,) + (0.0,) * 1023

    monkeypatch.setenv("EIDOS_DATABASE_URL", database_url)
    monkeypatch.setenv("EIDOS_API_PRINCIPALS_JSON", json.dumps({user_token: tenant_id}))
    monkeypatch.delenv("EIDOS_API_DEMO_SESSION_TOKEN", raising=False)
    monkeypatch.delenv("EIDOS_API_DEMO_TENANT", raising=False)
    monkeypatch.delenv("EIDOS_ANALYTICS_TOKENS_JSON", raising=False)
    module = importlib.import_module("eidos.api.app")
    monkeypatch.setattr(
        module, "load_projection_runtime", lambda: (StructuralEmbedding(), rights),
    )
    monkeypatch.setattr(
        projection, "_search_approved_meanings",
        lambda *_args: (MeaningVectorSearchHit(APPROVED_MEANING_ID, 0.87),),
    )
    app = module.create_app()
    app.state.pilot_identity_store = IdentityStore()
    repository = app.state.repository
    job_store = app.state.pilot_admin_job_store
    engine = repository._engine
    pool = engine.pool
    scheduled: list[tuple[object, ...]] = []
    real_runner = admin_jobs.run_import_job
    monkeypatch.setattr(admin_jobs, "run_import_job", lambda *args: scheduled.append(args))
    counts = {"enabled": False, "sql": 0, "checkout": 0}

    def count_sql(*_args) -> None:
        if counts["enabled"]:
            counts["sql"] += 1

    def count_checkout(*_args) -> None:
        if counts["enabled"]:
            counts["checkout"] += 1

    event.listen(engine, "before_cursor_execute", count_sql)
    event.listen(pool, "checkout", count_checkout)
    job_id = None
    try:
        with TestClient(app, base_url="http://127.0.0.1", client=("127.0.0.1", 43127)) as client:
            client.cookies.set("eidos_pilot_session", admin_session)
            client.headers.update({"Origin": "http://127.0.0.1"})
            job_request = {
                "target_user_id": "synthetic-user-e100-lineage",
                "idempotency_key": f"e100-lineage-{uuid4()}",
                "filename": "e92-control-preference.json",
                "content_base64": base64.b64encode(source).decode("ascii"),
            }
            created = client.post("/v1/admin/jobs", json=job_request)
            assert created.status_code == 202, created.text
            job_id = UUID(created.json()["job_id"])
            assert len(scheduled) == 1

            monkeypatch.setattr(admin_jobs, "run_import_job", real_runner)
            counts["enabled"] = True
            real_runner(*scheduled[0])
            counts["enabled"] = False
            job = job_store.get_job(tenant_id, job_id)
            assert job is not None and job.state == "completed"
            assert job.checkpoint["items_completed"] == 4
            assert 0 < counts["sql"] <= 220
            assert 0 < counts["checkout"] <= 24
            print(f"e100_four_item_admin_runner_sql={counts['sql']} "
                  f"pool_checkouts={counts['checkout']}")

            replayed_job = client.post("/v1/admin/jobs", json=job_request)
            assert replayed_job.status_code == 202
            assert replayed_job.json()["job_id"] == str(job_id)
            changed_upload = client.post("/v1/admin/jobs", json={
                **job_request,
                "content_base64": base64.b64encode(source + b" ").decode("ascii"),
            })
            assert changed_upload.status_code == 422

            child_request_id = job.checkpoint["item_request_ids"][0]
            selection = repository.set_active_import_selection(
                tenant_id, [(child_request_id, 0)],
            )
            status = repository.get_request_item_status(tenant_id, child_request_id, 0)
            request_evidence = repository.get_request_evidence(tenant_id, child_request_id, 0)
            assert status is not None and status.import_id is not None
            assert request_evidence is not None and len(request_evidence) == 1
            child_evidence_id = request_evidence[0]["evidence_id"]
            assert child_evidence_id.startswith("native-evidence:")
            assert request_evidence[0]["text_sha256"] == sha256(
                "저는 순서를 조절할 수 있어서 이 방식이 좋아요.".encode("utf-8"),
            ).hexdigest()

            payload = {
                "conversation_choice": 1,
                "selection_generation": selection.generation,
                "start_date": "2026-01-06",
                "end_date": "2026-01-06",
                "timezone_name": "UTC",
            }
            headers = {"Authorization": f"Bearer {user_token}"}
            projected = client.post("/v1/snapshots/project", json=payload, headers=headers)
            assert projected.status_code == 200
            projected_body = projected.json()
            assert projected_body["summary"]["active_cell_count"] == 1
            stored_snapshot = repository.get_moonphase_snapshot(
                tenant_id, projected_body["stored_snapshot_id"], child_request_id, 0,
            )
            assert stored_snapshot is not None
            assert stored_snapshot.cell_states[0].evidence_ids == (child_evidence_id,)
            lineage = repository.get_snapshot_cell_lineage(
                tenant_id, projected_body["stored_snapshot_id"], child_request_id, 0,
                APPROVED_MEANING_ID, child_evidence_id,
            )
            assert lineage is not None
            imported = repository.get_request_import(tenant_id, child_request_id, 0)
            assert imported is not None
            assert lineage["imported"]["source_id"] == imported["import"]["source_id"]
            assert lineage["imported"]["source_revision"] == imported["import"]["source_revision"]
            assert lineage["imported"]["source_id"].startswith("chatgpt-native:")
            assert lineage["imported"]["source_revision"]
            assert lineage["evidence"]["evidence_id"] == child_evidence_id
            assert lineage["request_provenance"]["source_sha256"] == sha256(source).hexdigest()
            assert lineage["request_provenance"]["source_locator"] == "e92-control-preference.json#/0"
            assert lineage["pdm"]["cosine_similarity"] == 0.87
            assert lineage["pdm"]["model_revision"] == MODEL_REVISION
            catalog = load_approved_catalog(ROOT / "docs/ontology/base-meanings")
            assert lineage["pdm"]["embedding_version"] == EMBEDDING_VERSION
            assert lineage["pdm"]["map_version"] == catalog.map_version
            assert lineage["pdm"]["membership_weight"] == 1.0
            assert lineage["pdm"]["rule_sha256"]
            persisted = repository.get_pdm_projection(
                tenant_id, status.import_id,
                map_version=catalog.map_version,
                crosswalk_version="pdm-crosswalk:approved-catalog-explicit:v1",
            )
            assert persisted is not None and len(persisted.memberships) == 1
            assert lineage["pdm"]["membership_weight"] == persisted.memberships[0].weight
            assert lineage["pdm"]["cosine_similarity"] == persisted.memberships[0].cosine_similarity
            replayed_projection = client.post("/v1/snapshots/project", json=payload, headers=headers)
            assert replayed_projection.status_code == 200
            assert replayed_projection.json()["replayed"] is True
            assert replayed_projection.json()["stored_snapshot_id"] == projected_body["stored_snapshot_id"]

            client.cookies.set("eidos_pilot_session", admin_session)
            deleted = client.delete(f"/v1/admin/jobs/synthetic-user-e100-lineage/{job_id}")
            assert deleted.status_code == 204
            assert repository.get_snapshot_cell_lineage(
                tenant_id, projected_body["stored_snapshot_id"], child_request_id, 0,
                APPROVED_MEANING_ID, child_evidence_id,
            ) is None
    finally:
        counts["enabled"] = False
        event.remove(engine, "before_cursor_execute", count_sql)
        event.remove(pool, "checkout", count_checkout)
        if job_id is not None:
            current = job_store.get_job(tenant_id, job_id)
            if current is not None and current.state not in {"deleted", "pending", "running"}:
                try:
                    admin_jobs.delete_target_job(
                        app.state.pilot_identity_store, job_store, repository,
                        "synthetic-user-e100-lineage", job_id,
                    )
                except Exception:
                    pass
        try:
            with cleanup_engine.begin() as connection:
                connection.execute(
                    text("SELECT set_config('eidos.tenant_id',:tenant,true)"),
                    {"tenant": tenant_id},
                )
                if job_id is not None:
                    connection.execute(
                        text("DELETE FROM eidos_pilot_admin_jobs "
                             "WHERE tenant_id=:tenant AND job_id=:job"),
                        {"tenant": tenant_id, "job": job_id},
                    )
        finally:
            cleanup_engine.dispose()


def test_operator_cli_reads_recovers_and_respects_role(monkeypatch) -> None:
    from eidos.operator_cli import execute_action, parser, OperatorError
    import pytest
    app, _identity, jobs = _api_app(monkeypatch)
    job=jobs.register_job(tenant_id="eidos-v08-user-synthetic-a",profile_id=APPROVED_PILOT_PROFILE_ID,idempotency_key="cli-test",intent={"kind":"native_import"})
    calls=[]
    from eidos.application import admin_jobs
    monkeypatch.setattr(admin_jobs,"run_import_job",lambda *args:calls.append(args))
    with TestClient(app,base_url="http://127.0.0.1",client=("127.0.0.1",43122)) as client:
        client.headers.update({"Origin":"http://127.0.0.1"})
        def request(method,path,body):
            response=client.request(method,path,json=body)
            if response.status_code>=400: raise OperatorError(str(response.status_code))
            return response.json() if response.content else None
        client.cookies.set("eidos_pilot_session","synthetic-admin-session")
        def action(name,*extra):
            return execute_action(parser().parse_args(["--operator","synthetic-admin-e99",name,"synthetic-user-a",*extra]),request)
        assert action("list")["jobs"][0]["job_id"]==str(job.job_id)
        assert action("status",str(job.job_id))["state"]=="pending"
        assert action("recover")=={"scheduled_jobs":1}
        assert len(calls)==1 and calls[0][3]==job.job_id
        client.cookies.set("eidos_pilot_session","synthetic-user-a-session")
        with pytest.raises(OperatorError,match="403"): action("recover")
