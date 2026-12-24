from __future__ import annotations

import json
import os
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Event, Lock, current_thread
from uuid import uuid4

import pytest
from sqlalchemy import create_engine, text

import eidos.storage.repositories.common as repository_module
from native_data import native_payload, native_conversation, prepare, process, claim as claim_job, finalize
from eidos.storage import PostgresRepository

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests/environment"))
from db_guard import read_env_file, validate_config  # noqa: E402

TENANTS: set[str] = set()


@pytest.fixture(scope="session")
def database_url() -> str:
    values = read_env_file(ROOT / ".env")
    validate_config(values)
    url = os.environ.get("DATABASE_URL", values["EIDOS_DATABASE_URL"])
    validate_config({**values, "EIDOS_DATABASE_URL": url})
    return url


@pytest.fixture(scope="session")
def engine(database_url: str):
    created = create_engine(database_url, pool_pre_ping=True)
    yield created
    created.dispose()


@pytest.fixture
def repo(engine):
    repository = PostgresRepository(engine)
    yield repository
    for tenant in tuple(TENANTS):
        with engine.begin() as connection:
            connection.execute(text("SELECT set_config('eidos.tenant_id',:tenant,true)"), {"tenant": tenant})
            connection.execute(text("DELETE FROM eidos_active_import_selection_refs WHERE tenant_id=:tenant"), {"tenant": tenant})
            connection.execute(text("DELETE FROM eidos_active_import_selections WHERE tenant_id=:tenant"), {"tenant": tenant})
            connection.execute(text("DELETE FROM eidos_import_request_items WHERE tenant_id=:tenant"), {"tenant": tenant})
            connection.execute(text("DELETE FROM eidos_import_requests WHERE tenant_id=:tenant"), {"tenant": tenant})
            connection.execute(text("DELETE FROM eidos_parser_quarantine_records WHERE tenant_id=:tenant"), {"tenant": tenant})
            connection.execute(text("DELETE FROM eidos_imports WHERE tenant_id=:tenant"), {"tenant": tenant})
            connection.execute(text("DELETE FROM eidos_source_identity_fences WHERE tenant_id=:tenant"), {"tenant": tenant})
    TENANTS.clear()


def _tenant() -> str:
    tenant = f"request-status-{uuid4()}"
    TENANTS.add(tenant)
    return tenant


def _payload() -> bytes:
    return native_payload()


def test_received_claimed_expired_cancelled_and_deleted_status(repo: PostgresRepository, engine) -> None:
    tenant, request_id, payload = _tenant(), f"status-{uuid4()}", _payload()
    prepare(repo, tenant, request_id, [payload])
    received = repo.get_request_item_status(tenant, request_id, 0)
    assert received is not None
    assert (received.request_phase, received.job_phase, received.item_outcome) == (
        "received", "not_started", "pending"
    )
    assert received.import_id is None and received.selection_generation is None

    claim = claim_job(repo, tenant, request_id, [payload])
    assert claim.state == "claimed"
    claimed = repo.get_request_item_status(tenant, request_id, 0)
    assert claimed is not None
    assert (claimed.request_phase, claimed.job_phase, claimed.item_outcome) == (
        "received", "claimed", "pending"
    )
    assert not hasattr(claimed, "lease_token")

    with engine.begin() as connection:
        connection.execute(text("SELECT set_config('eidos.tenant_id',:tenant,true)"), {"tenant": tenant})
        connection.execute(text(
            "UPDATE eidos_import_jobs SET lease_expires_at=clock_timestamp()-interval '1 second' "
            "WHERE tenant_id=:tenant AND request_id=:request"
        ), {"tenant": tenant, "request": request_id})
    retryable = repo.get_request_item_status(tenant, request_id, 0)
    assert retryable is not None and retryable.job_phase == "retryable"

    assert repo.cancel_request(tenant, request_id)
    cancelled = repo.get_request_item_status(tenant, request_id, 0)
    assert cancelled is not None
    assert (cancelled.request_phase, cancelled.job_phase, cancelled.item_outcome) == (
        "cancelled", "cancelled", "cancelled"
    )
    assert repo.delete_request(tenant, request_id)
    assert repo.get_request_item_status(tenant, request_id, 0) is None
    assert repo.get_request_item_status(tenant, request_id, 1) is None


def test_completed_status_exposes_only_current_selected_accepted_alias(repo: PostgresRepository) -> None:
    tenant, request_a, request_b, payload = (
        _tenant(), f"status-complete-a-{uuid4()}", f"status-complete-b-{uuid4()}", _payload()
    )
    prepare(repo, tenant, request_a, [payload], import_intents=["intent-a"])
    prepare(repo, tenant, request_b, [payload], import_intents=["intent-b"])
    assert process(repo, tenant, request_a, [payload], import_intents=["intent-a"]).status == "completed"
    assert process(repo, tenant, request_b, [payload], import_intents=["intent-b"]).status == "completed"
    replay = process(repo, tenant, request_a, [payload], import_intents=["intent-a"])
    assert replay.replayed and replay.status == "completed"
    imported = repo.get_request_import(tenant, request_a, 0)
    assert imported is not None
    import_id = str(imported["import"]["import_id"])

    unselected = repo.get_request_item_status(tenant, request_a, 0)
    assert unselected is not None
    assert (unselected.request_phase, unselected.job_phase, unselected.item_outcome) == (
        "completed", "completed", "accepted"
    )
    assert not unselected.selected and unselected.import_id is None
    assert unselected.contract_version is None and unselected.parser_version is None

    selected = repo.set_active_import_selection(tenant, [(request_a, 0)])
    usable = repo.get_request_item_status(tenant, request_a, 0)
    assert usable is not None
    assert usable.selected and usable.selection_generation == selected.generation
    assert usable.import_id == import_id
    assert usable.contract_version == imported["import"]["contract_version"]
    assert usable.parser_version == imported["import"]["parser_version"]

    unselected_b = repo.get_request_item_status(tenant, request_b, 0)
    assert unselected_b is not None and not unselected_b.selected and unselected_b.import_id is None
    selected_b = repo.set_active_import_selection(tenant, [(request_b, 0)])
    revoked_a = repo.get_request_item_status(tenant, request_a, 0)
    usable_b = repo.get_request_item_status(tenant, request_b, 0)
    assert revoked_a is not None and not revoked_a.selected and revoked_a.import_id is None
    assert usable_b is not None and usable_b.selected
    assert usable_b.selection_generation == selected_b.generation

    excluded = repo.set_active_import_selection(tenant, [])
    stale = repo.get_request_item_status(tenant, request_b, 0)
    assert stale is not None
    assert not stale.selected and stale.selection_generation == excluded.generation
    assert stale.import_id is None and stale.contract_version is None and stale.parser_version is None
    assert repo.get_request_item_status(f"other-{tenant}", request_b, 0) is None


def test_completed_with_errors_and_quarantine_use_only_fixed_reason_codes(repo: PostgresRepository) -> None:
    tenant, mixed_id, payload = _tenant(), f"status-mixed-{uuid4()}", _payload()
    prepare(repo, tenant, mixed_id, [payload, b"\xff"])
    assert process(repo, tenant, mixed_id, [payload, b"\xff"]).status == "completed_with_errors"
    accepted = repo.get_request_item_status(tenant, mixed_id, 0)
    rejected = repo.get_request_item_status(tenant, mixed_id, 1)
    assert accepted is not None and rejected is not None
    assert accepted.request_phase == accepted.job_phase == "completed_with_errors"
    assert accepted.item_outcome == "accepted" and accepted.reason_code is None
    assert rejected.item_outcome == "quarantined"
    assert rejected.reason_code == "parser_quarantine"
    assert "UTF-8" not in json.dumps(rejected.__dict__)

    quarantine_id = f"status-quarantine-{uuid4()}"
    prepare(repo, tenant, quarantine_id, [b"\xff"])
    assert process(repo, tenant, quarantine_id, [b"\xff"]).status == "quarantined"
    quarantined = repo.get_request_item_status(tenant, quarantine_id, 0)
    assert quarantined is not None
    assert (quarantined.request_phase, quarantined.job_phase, quarantined.item_outcome) == (
        "quarantined", "quarantined", "quarantined"
    )
    assert quarantined.reason_code == "parser_quarantine"
    assert quarantined.import_id is None


def test_source_deleted_request_is_not_returned(repo: PostgresRepository) -> None:
    tenant, request_id, payload = _tenant(), f"status-source-delete-{uuid4()}", _payload()
    prepare(repo, tenant, request_id, [payload])
    assert process(repo, tenant, request_id, [payload]).status == "completed"
    assert repo.delete_source(tenant, native_conversation(payload).provenance.source_id, native_conversation(payload).provenance.source_revision)
    assert repo.get_request_item_status(tenant, request_id, 0) is None


def test_status_read_is_consistent_with_concurrent_finalization(repo: PostgresRepository) -> None:
    tenant, request_id, payload = _tenant(), f"status-race-{uuid4()}", _payload()
    prepare(repo, tenant, request_id, [payload])
    start = Event()

    def read_status():
        start.wait(timeout=5)
        return repo.get_request_item_status(tenant, request_id, 0)

    def finalize():
        start.wait(timeout=5)
        return process(repo, tenant, request_id, [payload])

    with ThreadPoolExecutor(max_workers=2, thread_name_prefix="status_reader") as pool:
        read_future = pool.submit(read_status)
        finalize_future = pool.submit(finalize)
        start.set()
        result = read_future.result(timeout=10)
        final = finalize_future.result(timeout=10)
    assert final.status == "completed"
    assert result is not None
    if result.request_phase == "received":
        assert result.item_outcome == "pending"
        assert result.job_phase in {"not_started", "claimed"}
    else:
        assert (result.request_phase, result.job_phase, result.item_outcome) == (
            "completed", "completed", "accepted"
        )


def test_status_read_serializes_with_request_deletion(repo: PostgresRepository, monkeypatch) -> None:
    tenant, request_id, payload = _tenant(), f"status-delete-race-{uuid4()}", _payload()
    prepare(repo, tenant, request_id, [payload])
    identity_locked, finish_reader, deletion_started = Event(), Event(), Event()
    original_lock = repository_module._lock_identities
    pause_once = Lock()
    paused = False

    def gated_lock(connection, identities) -> None:
        nonlocal paused
        original_lock(connection, identities)
        with pause_once:
            should_pause = current_thread().name.startswith("status_reader") and not paused
            if should_pause:
                paused = True
        if should_pause:
            identity_locked.set()
            assert finish_reader.wait(timeout=5)

    monkeypatch.setattr(repository_module, "_lock_identities", gated_lock)
    with ThreadPoolExecutor(max_workers=2, thread_name_prefix="status_reader") as pool:
        read = pool.submit(lambda: repo.get_request_item_status(tenant, request_id, 0))
        assert identity_locked.wait(timeout=5)

        def delete_request() -> bool:
            deletion_started.set()
            return repo.delete_request(tenant, request_id)

        delete = pool.submit(delete_request)
        assert deletion_started.wait(timeout=5)
        assert not delete.done()
        finish_reader.set()
        status = read.result(timeout=5)
        assert status is not None and status.request_phase == "received"
        assert delete.result(timeout=5)
    assert repo.get_request_item_status(tenant, request_id, 0) is None
