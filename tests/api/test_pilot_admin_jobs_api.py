from __future__ import annotations

import base64
import importlib
import json
from pathlib import Path
from types import SimpleNamespace
from uuid import UUID, uuid4

from fastapi.testclient import TestClient

from eidos.storage.pilot_identity import (
    APPROVED_PILOT_PROFILE_ID,
    PILOT_ADMIN_TENANT_ID,
    PilotPrincipal,
)

ROOT = Path(__file__).resolve().parents[2]
import sys
sys.path.insert(0, str(ROOT / "tests/environment"))
from e92_source import authored_control_export  # noqa: E402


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
        if job is None or job.state in {"pending", "running"}:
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
    identity_store = _PilotIdentityStore()
    job_store = _PilotAdminJobStore()
    monkeypatch.setattr(module, "create_engine", lambda *_args, **_kwargs: fake_engine)
    monkeypatch.setattr(module, "PostgresRepository", lambda _engine: SimpleNamespace())
    monkeypatch.setattr(module, "PilotIdentityStore", lambda _engine: identity_store)
    _source, rights = authored_control_export()
    monkeypatch.setattr(module, "load_projection_runtime", lambda: (None, rights))

    app = module.create_app()
    app.state.pilot_admin_job_store = job_store
    from eidos.application import admin_jobs

    monkeypatch.setattr(admin_jobs, "run_import_job", lambda *_args: None)
    return app, identity_store, job_store


def test_admin_job_post_resolves_issued_user_and_rejects_client_tenant(monkeypatch) -> None:
    app, _identity_store, job_store = _api_app(monkeypatch)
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
