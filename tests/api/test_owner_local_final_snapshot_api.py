from __future__ import annotations

import hashlib
import importlib
import json
import sys
from dataclasses import replace
from pathlib import Path
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests" / "environment"))
from db_guard import read_env_file  # noqa: E402
from e101_source import authored_two_file_export  # noqa: E402
from e92_source import authored_control_export  # noqa: E402
from v08_pilot import validate_values  # noqa: E402


def test_two_file_local_job_creates_one_current_snapshot_for_issued_user(monkeypatch) -> None:
    from eidos.application import admin_jobs, projection
    from eidos.application.admin_jobs import register_local_import_job, run_local_import_job
    from eidos.hlm.embedding import MODEL_REVISION
    from eidos.pdm.approved_bridge import APPROVED_MEANING_ID
    from eidos.storage.meaning_vectors import MeaningVectorSearchHit
    from eidos.storage.pilot_identity import (
        APPROVED_PILOT_PROFILE_ID, PILOT_ADMIN_TENANT_ID, PilotUserTarget,
    )

    values = read_env_file(ROOT / "tests" / "environment" / ".env.v08.example")
    validate_values(values)
    database_url = values["EIDOS_V08_DATABASE_URL"]
    tenant_id = f"eidos-v08-user-e101-final-{uuid4().hex}"
    user_id = f"synthetic-e101-final-{uuid4().hex}"
    admin_token = "synthetic-e101-final-admin-session"
    user_token = "synthetic-e101-final-user-session"
    files, rights = authored_two_file_export()
    rights_sha256 = hashlib.sha256(rights).hexdigest()

    class StructuralEmbedding:
        def embed(self, _text: str) -> tuple[float, ...]:
            return (1.0,) + (0.0,) * 1023

    class IdentityStore:
        def resolve_session(self, token: str):
            if token == admin_token:
                return SimpleNamespace(
                    session_id=uuid4(), tenant_id=PILOT_ADMIN_TENANT_ID,
                    user_id="synthetic-e101-final-admin",
                    profile_id=APPROVED_PILOT_PROFILE_ID, role="developer_admin",
                )
            if token == user_token:
                return SimpleNamespace(
                    session_id=uuid4(), tenant_id=tenant_id,
                    user_id=user_id, profile_id=APPROVED_PILOT_PROFILE_ID, role="user",
                )
            return None

        def resolve_issued_user(self, requested_user_id: str, *, profile_id: str):
            if requested_user_id != user_id or profile_id != APPROVED_PILOT_PROFILE_ID:
                return None
            return PilotUserTarget(tenant_id, user_id, profile_id)

    from types import SimpleNamespace

    monkeypatch.setenv("EIDOS_DATABASE_URL", database_url)
    monkeypatch.setenv("EIDOS_API_PRINCIPALS_JSON", json.dumps({user_token: tenant_id}))
    monkeypatch.delenv("EIDOS_API_DEMO_SESSION_TOKEN", raising=False)
    monkeypatch.delenv("EIDOS_API_DEMO_TENANT", raising=False)
    monkeypatch.delenv("EIDOS_ANALYTICS_TOKENS_JSON", raising=False)
    monkeypatch.delenv("EIDOS_OWNER_LOCAL_RIGHTS_PATH", raising=False)
    monkeypatch.delenv("EIDOS_OWNER_LOCAL_RIGHTS_SHA256", raising=False)
    monkeypatch.delenv("EIDOS_OWNER_PILOT_TENANT_ID", raising=False)
    module = importlib.import_module("eidos.api.app")
    monkeypatch.setattr(module, "load_projection_runtime", lambda: (StructuralEmbedding(), rights))
    monkeypatch.setattr(
        projection, "_search_approved_meanings",
        lambda *_args: (MeaningVectorSearchHit(APPROVED_MEANING_ID, 0.87),),
    )
    prepare_native_items = admin_jobs.prepare_native_export_items

    def prepare_mixed_native_items(exports, *, export_namespace, import_intent):
        batch, native_items = prepare_native_items(
            exports, export_namespace=export_namespace, import_intent=import_intent,
        )
        held_order = 1
        outcomes = list(batch.outcomes)
        outcomes[held_order] = replace(
            outcomes[held_order], status="abstained", conversation_id=None,
            reason_code="synthetic_fixture_hold",
        )
        prepared = list(native_items)
        prepared[held_order] = replace(
            prepared[held_order], disposition="abstained", conversation=None,
            quarantine_reason="synthetic_fixture_hold",
        )
        return replace(batch, outcomes=tuple(outcomes)), tuple(prepared)

    monkeypatch.setattr(admin_jobs, "prepare_native_export_items", prepare_mixed_native_items)
    app = module.create_app()
    app.state.pilot_identity_store = IdentityStore()
    repository = app.state.repository
    job_store = app.state.pilot_admin_job_store
    admin = app.state.pilot_identity_store.resolve_session(admin_token)
    cleanup_engine = create_engine(database_url, pool_pre_ping=True)
    job_id = None
    try:
        with TestClient(app, base_url="http://127.0.0.1", client=("127.0.0.1", 43981)) as client:
            target, job = register_local_import_job(
                app.state.pilot_identity_store, job_store, admin,
                target_user_id=user_id, idempotency_key=f"e101-final-{uuid4()}",
                approved_sources=tuple((name, hashlib.sha256(content).hexdigest())
                                       for name, content in files),
                rights_manifest_sha256=rights_sha256,
            )
            job_id = job.job_id
            run_local_import_job(
                job_store, repository, target.tenant_id, job_id,
                lambda: (rights_sha256, files),
            )
            completed = job_store.get_job(tenant_id, job_id)
            assert completed is not None and completed.state == "completed"
            assert completed.checkpoint["items_completed"] == 4
            assert completed.checkpoint["accepted_items"] == 3
            assert completed.checkpoint["quarantined_items"] == 1

            prior_selection = repository.set_active_import_selection(
                tenant_id, [(completed.checkpoint["item_request_ids"][0], 0)],
            )
            client.headers["Authorization"] = f"Bearer {user_token}"
            prior = client.post(
                "/v1/snapshots/project",
                json={
                    "conversation_choice": 1,
                    "selection_generation": prior_selection.generation,
                    "start_date": "2026-01-01", "end_date": "2026-12-31",
                    "timezone_name": "UTC",
                },
            )
            assert prior.status_code == 200, prior.text
            prior_snapshot_id = prior.json()["stored_snapshot_id"]
            del client.headers["Authorization"]

            client.cookies.set("eidos_pilot_session", admin_token)
            client.headers.update({"Origin": "http://127.0.0.1"})
            final_path = f"/v1/admin/jobs/{user_id}/{job_id}/finalize"
            body = {
                "start_date": "2026-01-01", "end_date": "2026-12-31",
                "timezone_name": "UTC",
            }
            client.cookies.delete("eidos_pilot_session")
            assert client.post(final_path, json=body).status_code == 401
            client.cookies.set("eidos_pilot_session", user_token)
            assert client.post(final_path, json=body).status_code == 403
            client.cookies.set("eidos_pilot_session", admin_token)
            finalized = client.post(final_path, json=body)
            assert finalized.status_code == 200, finalized.text
            final = finalized.json()
            assert final["replayed"] is False
            assert final["stored_snapshot_id"] != prior_snapshot_id
            assert final["summary"]["active_cell_count"] >= 1
            snapshot_id = final["stored_snapshot_id"]

            replay = client.post(final_path, json=body)
            assert replay.status_code == 200, replay.text
            assert replay.json()["replayed"] is True
            assert replay.json()["stored_snapshot_id"] == snapshot_id

            selection = repository.get_active_import_selection(tenant_id)
            assert selection is not None and len(selection.aliases) == 3
            source_hashes = {
                repository.get_request(tenant_id, request_id)["items"][0]["source_sha256"]
                for request_id, _order, _import_id in selection.aliases
            }
            assert source_hashes == {hashlib.sha256(content).hexdigest() for _, content in files}

            zero_accepted_job = SimpleNamespace(
                job_id=uuid4(), state="completed",
                checkpoint={
                    "phase": "completed", "items_total": 1,
                    "items_completed": 1, "completed_item_orders": [0],
                    "item_request_ids": [completed.checkpoint["item_request_ids"][1]],
                    "accepted_items": 0, "quarantined_items": 1,
                },
            )
            with monkeypatch.context() as zero_case:
                zero_case.setattr(
                    admin_jobs, "find_target_job",
                    lambda *_args, **_kwargs: (
                        PilotUserTarget(tenant_id, user_id, APPROVED_PILOT_PROFILE_ID),
                        zero_accepted_job,
                    ),
                )
                zero_path = f"/v1/admin/jobs/{user_id}/{zero_accepted_job.job_id}/finalize"
                assert client.post(zero_path, json=body).status_code == 409
            assert repository.get_active_import_selection(tenant_id) == selection

            client.cookies.set("eidos_pilot_session", user_token)
            current_path = (
                "/v1/moonphase/current?conversation_choice=1&"
                f"selection_generation={selection.generation}"
            )
            readback = client.get(current_path)
            assert readback.status_code == 200, readback.text
            assert readback.json()["active_cell_count"] == final["summary"]["active_cell_count"]
            assert "stored_snapshot_id" not in readback.json()
            assert not any(source_hash in readback.text for source_hash in source_hashes)
            assert not any(request_id in readback.text for request_id, _, _ in selection.aliases)
            assert not any(str(import_id) in readback.text for _, _, import_id in selection.aliases)

            foreign_token = "synthetic-e101-final-foreign-user-session"
            app.state.pilot_identity_store.resolve_session = lambda token: (
                SimpleNamespace(
                    session_id=uuid4(), tenant_id=f"foreign-{tenant_id}",
                    user_id="synthetic-foreign", profile_id=APPROVED_PILOT_PROFILE_ID,
                    role="user",
                ) if token == foreign_token else IdentityStore.resolve_session(
                    app.state.pilot_identity_store, token,
                )
            )
            client.cookies.set("eidos_pilot_session", foreign_token)
            assert client.get(current_path).status_code == 404

            client.cookies.set("eidos_pilot_session", user_token)
            _, replacement_rights = authored_control_export()
            app.state.synthetic_rights_manifest = replacement_rights
            assert client.get(current_path).status_code == 404
    finally:
        if job_id is not None:
            current = job_store.get_job(tenant_id, job_id)
            if current is not None and current.state not in {"deleted", "pending", "running"}:
                try:
                    admin_jobs.delete_target_job(
                        app.state.pilot_identity_store, job_store, repository, user_id, job_id,
                    )
                except Exception:
                    pass
            with cleanup_engine.begin() as connection:
                connection.execute(text("SELECT set_config('eidos.tenant_id',:tenant,true)"),
                                   {"tenant": tenant_id})
                connection.execute(text(
                    "DELETE FROM eidos_pilot_admin_jobs WHERE tenant_id=:tenant AND job_id=:job"
                ), {"tenant": tenant_id, "job": job_id})
        cleanup_engine.dispose()
