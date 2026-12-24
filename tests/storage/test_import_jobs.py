from __future__ import annotations

import json
import os
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier
from uuid import uuid4

import pytest
from sqlalchemy import create_engine, text

from native_data import native_payload, native_conversation, prepare, process, claim as claim_job, finalize
from eidos.storage.repository import ImportJobBusyError, PostgresRepository

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests/environment"))
from db_guard import read_env_file, validate_config  # noqa: E402

_TENANTS: set[str] = set()


@pytest.fixture(scope="session")
def engine():
    values = read_env_file(ROOT / ".env")
    validate_config(values)
    url = os.environ.get("DATABASE_URL", values["EIDOS_DATABASE_URL"])
    validate_config({**values, "EIDOS_DATABASE_URL": url})
    created = create_engine(url, pool_pre_ping=True)
    yield created
    created.dispose()


@pytest.fixture
def repo(engine):
    return PostgresRepository(engine)


@pytest.fixture(autouse=True)
def cleanup(engine):
    yield
    for tenant in tuple(_TENANTS):
        with engine.begin() as connection:
            connection.execute(text("SELECT set_config('eidos.tenant_id',:tenant,true)"), {"tenant": tenant})
            connection.execute(text("DELETE FROM eidos_import_request_items WHERE tenant_id=:tenant"), {"tenant": tenant})
            connection.execute(text("DELETE FROM eidos_import_requests WHERE tenant_id=:tenant"), {"tenant": tenant})
            connection.execute(text("DELETE FROM eidos_parser_quarantine_records WHERE tenant_id=:tenant"), {"tenant": tenant})
            connection.execute(text("DELETE FROM eidos_imports WHERE tenant_id=:tenant"), {"tenant": tenant})
            connection.execute(text("DELETE FROM eidos_source_identity_fences WHERE tenant_id=:tenant"), {"tenant": tenant})
    _TENANTS.clear()


def _tenant() -> str:
    tenant = f"import-job-test-{uuid4()}"
    _TENANTS.add(tenant)
    return tenant


def _payload() -> bytes:
    return native_payload()


def _prepared(repo, tenant: str, request: str, payload: bytes | None = None):
    payload = payload or _payload()
    prepare(repo, tenant, request, [payload])
    return payload


def test_claim_commits_before_writes_and_competing_claim_is_busy(repo, engine) -> None:
    tenant, request = _tenant(), f"claim-{uuid4()}"
    payload = _prepared(repo, tenant, request)
    barrier = Barrier(2)

    def claim():
        barrier.wait()
        return claim_job(repo, tenant, request, [payload])

    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(claim), pool.submit(claim)]
        results = [future.result(timeout=10) for future in futures]
    states = [result.state for result in results]
    assert sorted(states) == ["busy", "claimed"]
    token = next(result.lease_token for result in results if result.state == "claimed")
    assert token is not None
    with pytest.raises(ImportJobBusyError):
        process(repo, tenant, request, [payload])
    with engine.begin() as connection:
        connection.execute(text("SELECT set_config('eidos.tenant_id',:tenant,true)"), {"tenant": tenant})
        assert connection.execute(text(
            "SELECT count(*) FROM eidos_imports WHERE tenant_id=:tenant"
        ), {"tenant": tenant}).scalar_one() == 0
        assert connection.execute(text(
            "SELECT count(*) FROM eidos_import_outbox WHERE tenant_id=:tenant"
        ), {"tenant": tenant}).scalar_one() == 0


def test_expired_lease_reclaim_rejects_stale_token_and_finalizes_once(repo, engine) -> None:
    tenant, request, payload = _tenant(), f"expiry-{uuid4()}", _payload()
    _prepared(repo, tenant, request, payload)
    first = claim_job(repo, tenant, request, [payload])
    assert first.state == "claimed" and first.lease_token is not None
    with engine.begin() as connection:
        connection.execute(text("SELECT set_config('eidos.tenant_id',:tenant,true)"), {"tenant": tenant})
        connection.execute(text(
            "UPDATE eidos_import_jobs SET lease_expires_at=clock_timestamp()-interval '1 second' "
            "WHERE tenant_id=:tenant AND request_id=:request"
        ), {"tenant": tenant, "request": request})
    second = claim_job(repo, tenant, request, [payload])
    assert second.state == "claimed" and second.lease_token != first.lease_token
    with pytest.raises(ValueError, match="stale"):
        finalize(repo, tenant, request, [payload], first.lease_token)
    result = finalize(repo, tenant, request, [payload], second.lease_token)
    assert result.status == "completed"
    first_commit = claim_job(repo, tenant, request, [payload])
    assert first_commit.event_id is not None
    replay = process(repo, tenant, request, [payload])
    assert replay.status == "completed" and replay.replayed
    retry_commit = claim_job(repo, tenant, request, [payload])
    events = repo.pending_import_events(tenant)
    assert len(events) == 1 and events[0]["outcome_status"] == "completed"
    assert len(events[0]["result_ids"]) == 1
    assert first_commit.event_id == retry_commit.event_id == events[0]["event_id"]
    assert first_commit.result_ids == retry_commit.result_ids == tuple(events[0]["result_ids"])
    stored_ids = repo.get_request(tenant, request)["items"]
    assert first_commit.result_ids == ({"item_order": 0, "import_id": str(stored_ids[0]["import_id"]), "native_disposition": "accepted"},)
    assert "text" not in json.dumps(events[0], default=str).lower()


def test_finalize_recomputes_fingerprint_and_changed_body_conflicts(repo) -> None:
    tenant, request = _tenant(), f"changed-{uuid4()}"
    payload = _prepared(repo, tenant, request)
    claim = claim_job(repo, tenant, request, [payload])
    assert claim.lease_token is not None
    changed = json.loads(payload)
    changed[0]["mapping"][changed[0]["current_node"]]["message"]["content"]["parts"][0] += " changed"
    changed_bytes = json.dumps(changed, ensure_ascii=False, separators=(",", ":")).encode()
    with pytest.raises(ValueError, match="fingerprint"):
        finalize(repo, tenant, request, [changed_bytes], claim.lease_token)
    assert repo.get_request(tenant, request)["request"]["status"] == "received"
    assert repo.pending_import_events(tenant) == []


def test_finalize_rollback_keeps_lease_and_writes_no_event(repo, engine, monkeypatch) -> None:
    tenant, request, payload = _tenant(), f"rollback-{uuid4()}", _payload()
    _prepared(repo, tenant, request, payload)
    claim = claim_job(repo, tenant, request, [payload])
    assert claim.lease_token is not None

    def fail(*_args, **_kwargs):
        raise RuntimeError("injected transaction rollback")

    monkeypatch.setattr(repo, "_import_conversation", fail)
    with pytest.raises(RuntimeError, match="rollback"):
        finalize(repo, tenant, request, [payload], claim.lease_token)
    monkeypatch.undo()
    with engine.begin() as connection:
        connection.execute(text("SELECT set_config('eidos.tenant_id',:tenant,true)"), {"tenant": tenant})
        row = connection.execute(text(
            "SELECT state,lease_token FROM eidos_import_jobs WHERE tenant_id=:tenant AND request_id=:request"
        ), {"tenant": tenant, "request": request}).one()
        assert row.state == "claimed" and row.lease_token == claim.lease_token
        assert connection.execute(text(
            "SELECT count(*) FROM eidos_imports WHERE tenant_id=:tenant"
        ), {"tenant": tenant}).scalar_one() == 0
        assert connection.execute(text(
            "SELECT count(*) FROM eidos_import_outbox WHERE tenant_id=:tenant"
        ), {"tenant": tenant}).scalar_one() == 0


def test_cancel_invalidates_claim_without_outcome_or_event(repo, engine) -> None:
    tenant, request, payload = _tenant(), f"cancel-lease-{uuid4()}", _payload()
    _prepared(repo, tenant, request, payload)
    claim = claim_job(repo, tenant, request, [payload])
    assert claim.lease_token is not None
    assert repo.cancel_request(tenant, request)
    with pytest.raises(ValueError, match="stale|terminal"):
        finalize(repo, tenant, request, [payload], claim.lease_token)
    with engine.begin() as connection:
        connection.execute(text("SELECT set_config('eidos.tenant_id',:tenant,true)"), {"tenant": tenant})
        assert connection.execute(text(
            "SELECT count(*) FROM eidos_imports WHERE tenant_id=:tenant"
        ), {"tenant": tenant}).scalar_one() == 0
        job = connection.execute(text(
            "SELECT state,lease_token FROM eidos_import_jobs WHERE tenant_id=:tenant AND request_id=:request"
        ), {"tenant": tenant, "request": request}).one()
        assert job.state == "cancelled" and job.lease_token is None


def test_quarantine_outbox_has_fixed_reason_and_no_parser_text(repo) -> None:
    tenant, request, invalid = _tenant(), f"quarantine-{uuid4()}", b"\xff private payload"
    prepare(repo, tenant, request, [invalid])
    result = process(repo, tenant, request, [invalid])
    assert result.status == "quarantined"
    event = repo.pending_import_events(tenant)[0]
    assert event["reason_code"] == "parser_quarantine"
    assert event["result_ids"][0]["quarantine_record_id"]
    encoded = json.dumps(event, default=str).lower()
    assert "private payload" not in encoded
    assert "utf-8 json" not in encoded


def test_outbox_ack_is_idempotent_and_request_delete_revokes_pending_event(repo, engine) -> None:
    tenant, request, payload = _tenant(), f"outbox-delete-{uuid4()}", _payload()
    _prepared(repo, tenant, request, payload)
    process(repo, tenant, request, [payload])
    event = repo.pending_import_events(tenant)[0]
    assert repo.pending_import_events(_tenant()) == []
    assert repo.ack_import_event(tenant, event["event_id"])
    assert repo.ack_import_event(tenant, event["event_id"])
    assert repo.pending_import_events(tenant) == []

    request2 = f"outbox-revoke-{uuid4()}"
    _prepared(repo, tenant, request2, payload)
    process(repo, tenant, request2, [payload])
    event2 = next(row for row in repo.pending_import_events(tenant) if row["request_id"] == request2)
    assert repo.delete_request(tenant, request2)
    assert all(row["event_id"] != event2["event_id"] for row in repo.pending_import_events(tenant))
    with engine.begin() as connection:
        connection.execute(text("SELECT set_config('eidos.tenant_id',:tenant,true)"), {"tenant": tenant})
        assert connection.execute(text(
            "SELECT state FROM eidos_import_outbox WHERE tenant_id=:tenant AND event_id=:event"
        ), {"tenant": tenant, "event": event2["event_id"]}).scalar_one() == "revoked"
        assert connection.execute(text(
            "SELECT count(*) FROM eidos_import_outbox WHERE tenant_id=:tenant AND request_id=:request"
        ), {"tenant": tenant, "request": request2}).scalar_one() == 1


def test_source_delete_revokes_pending_event_and_prevents_expired_claim_replay(repo, engine) -> None:
    tenant, request, payload = _tenant(), f"source-revoke-{uuid4()}", _payload()
    _prepared(repo, tenant, request, payload)
    claim = claim_job(repo, tenant, request, [payload])
    assert claim.lease_token is not None
    # A second request completes first and leaves an event for this source identity.
    completed_request = f"source-event-{uuid4()}"
    _prepared(repo, tenant, completed_request, payload)
    process(repo, tenant, completed_request, [payload])
    event = next(row for row in repo.pending_import_events(tenant) if row["request_id"] == completed_request)
    source = native_conversation(payload).provenance
    # Native deletion refuses a live claimed job; cancel the claim first.
    with pytest.raises(ValueError, match="completed or cancelled"):
        repo.delete_source(tenant, source.source_id, source.source_revision)
    assert repo.cancel_request(tenant, request)
    assert repo.delete_source(tenant, source.source_id, source.source_revision)
    assert all(row["event_id"] != event["event_id"] for row in repo.pending_import_events(tenant))
    with pytest.raises(ValueError, match="terminal|stale"):
        finalize(repo, tenant, request, [payload], claim.lease_token)
    with engine.begin() as connection:
        connection.execute(text("SELECT set_config('eidos.tenant_id',:tenant,true)"), {"tenant": tenant})
        assert connection.execute(text(
            "SELECT state FROM eidos_import_outbox WHERE tenant_id=:tenant AND event_id=:event"
        ), {"tenant": tenant, "event": event["event_id"]}).scalar_one() == "revoked"
