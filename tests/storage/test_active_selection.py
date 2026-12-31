from __future__ import annotations

import hashlib
import json
import os
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier
from urllib.parse import urlparse
from uuid import uuid4

import pytest
from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy import create_engine, text

from native_data import (
    native_payload,
    native_conversation,
    prepare,
    process,
)
from eidos.storage.repository import PostgresRepository

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests/environment"))
from db_guard import read_env_file, validate_config  # noqa: E402

_TENANTS: set[str] = set()


@pytest.fixture(scope="session")
def engine():
    task_url = os.environ.get("EIDOS_M6_TEST_DATABASE_URL")
    if task_url:
        parsed = urlparse(task_url)
        assert (parsed.scheme, parsed.hostname, parsed.port, parsed.path, parsed.username) == (
            "postgresql+psycopg", "127.0.0.1", 55447, "/eidos_m6_e110_test", "eidos_m6_e110_app",
        )
        created = create_engine(task_url, pool_pre_ping=True)
        with created.connect() as connection:
            identity = connection.execute(text(
                "SELECT current_database(),current_user,current_setting('server_version_num')::int,"
                "(SELECT extversion FROM pg_extension WHERE extname='vector'),"
                "(SELECT rolsuper FROM pg_roles WHERE rolname=current_user)"
            )).one()
        assert identity == ("eidos_m6_e110_test", "eidos_m6_e110_app", 180007, "0.8.7", False)
        yield created
        created.dispose()
        return
    values = read_env_file(ROOT / ".env")
    validate_config(values)
    url = os.environ.get("DATABASE_URL", values["EIDOS_DATABASE_URL"])
    validate_config({**values, "EIDOS_DATABASE_URL": url})
    created = create_engine(url, pool_pre_ping=True)
    yield created
    created.dispose()


@pytest.fixture(autouse=True)
def cleanup(engine):
    yield
    for tenant in tuple(_TENANTS):
        with engine.begin() as connection:
            connection.execute(text("SELECT set_config('eidos.tenant_id',:tenant,true)"), {"tenant": tenant})
            for table in (
                "eidos_moonphase_snapshots", "eidos_active_import_selection_refs",
                "eidos_active_import_selections", "eidos_import_request_items", "eidos_import_requests",
                "eidos_pdm_memberships", "eidos_pdm_unassigned", "eidos_pdm_import_observation_refs",
                "eidos_pdm_observations", "eidos_parser_quarantine_records", "eidos_imports",
                "eidos_source_identity_fences",
            ):
                connection.execute(text(f"DELETE FROM {table} WHERE tenant_id=:tenant"), {"tenant": tenant})
    _TENANTS.clear()


@pytest.fixture
def repo(engine):
    return PostgresRepository(engine)


def _tenant() -> str:
    value = f"active-selection-{uuid4()}"
    _TENANTS.add(value)
    return value


def _payload(source_id: str | None = None) -> bytes:
    return native_payload(source_id or "current-selection-test")


def _unknown_time_payload() -> bytes:
    return native_payload(f"native-unknown-time-{uuid4()}",timestamp=None)


def _seed(repo: PostgresRepository, tenant: str, request_id: str, payloads: list[bytes] | None = None):
    payloads = payloads or [_payload()]
    prepare(repo, tenant, request_id, payloads)
    return process(repo, tenant, request_id, payloads)


def test_item_delete_preserves_acked_outbox_history_but_revokes_storage_access(repo):
    """Acknowledged delivery is historical; stale item handles remain unreadable."""
    tenant = _tenant()
    request_id = f"e68-acked-{uuid4()}"
    source_b = f"synthetic:e68-acked-b-{uuid4()}"
    payload_a = _payload()
    payload_b = _payload(source_b)
    payloads = [payload_a, payload_b]
    intents = ["native-acked", "native-acked"]
    prepare(repo, tenant, request_id, payloads, import_intents=intents)
    assert process(repo, tenant, request_id, payloads, import_intents=intents).status == "completed"
    selection = repo.set_active_import_selection(tenant, [(request_id, 0), (request_id, 1)])
    assert selection.generation == 1

    events = repo.pending_import_events(tenant)
    assert len(events) == 1 and {row["item_order"] for row in events[0]["result_ids"]} == {0, 1}
    event_id = events[0]["event_id"]
    assert repo.ack_import_event(tenant, event_id)
    assert repo.delete_request_item(tenant, request_id, 0)

    with repo._engine.begin() as connection:
        connection.execute(text("SELECT set_config('eidos.tenant_id',:tenant,true)"), {"tenant": tenant})
        delivered = connection.execute(text(
            "SELECT state,result_ids FROM eidos_import_outbox WHERE tenant_id=:tenant AND event_id=:event"
        ), {"tenant": tenant, "event": event_id}).mappings().one()
    assert delivered["state"] == "acked"
    assert {row["item_order"] for row in delivered["result_ids"]} == {0, 1}
    assert repo.get_request_evidence(tenant, request_id, 0) is None
    assert repo.get_request_evidence(tenant, request_id, 1)


def test_native_user_evidence_selection_does_not_require_pdm_projection(repo, engine):
    tenant, request_id = _tenant(), f"m1-only-{uuid4()}"
    payload = _payload(f"synthetic:m1-only-{uuid4()}")
    assert _seed(repo, tenant, request_id, [payload]).status == "completed"
    selected = repo.set_active_import_selection(tenant, [(request_id, 0)])
    assert selected.generation == 1 and selected.aliases[0][0:2] == (request_id, 0)
    with engine.begin() as connection:
        connection.execute(text("SELECT set_config('eidos.tenant_id',:tenant,true)"), {"tenant": tenant})
        assert connection.execute(text(
            "SELECT count(*) FROM eidos_pdm_import_observation_refs WHERE tenant_id=:tenant"
        ), {"tenant": tenant}).scalar_one() == 0
    still_selected = repo.set_active_import_selection(tenant, [(request_id, 0)])
    assert still_selected.generation == 1 and still_selected.replayed


def test_mixed_request_is_selectable_but_invalid_and_duplicate_sets_are_atomic(repo):
    tenant = _tenant()
    good, invalid = f"good-{uuid4()}", f"invalid-{uuid4()}"
    mixed = _seed(repo, tenant, good, [_payload(), b"\xff"])
    assert mixed.status == "completed_with_errors"
    assert repo.get_request_evidence(tenant, good, 0)
    invalid_result = _seed(repo, tenant, invalid, [b"\xff"])
    assert invalid_result.status == "quarantined"

    current = repo.set_active_import_selection(tenant, [(good, 0)])
    with pytest.raises(ValueError, match="selection aliases"):
        repo.set_active_import_selection(tenant, [(good, 0), (invalid, 0)])
    with pytest.raises(ValueError, match="distinct"):
        repo.set_active_import_selection(tenant, [(good, 0), (good, 0)])
    assert repo.get_active_import_selection(tenant) == current


def test_unknown_time_user_evidence_is_selectable(repo):
    tenant, request_id = _tenant(), f"unknown-{uuid4()}"
    payload = _unknown_time_payload()
    assert _seed(repo, tenant, request_id, [payload]).status == "completed"
    imported = repo.get_request_import(tenant, request_id, 0)
    assert imported is not None
    assert all(message["source_time_state"] == "unknown" for message in imported["messages"])
    selection = repo.set_active_import_selection(tenant, [(request_id, 0)])
    assert selection.generation == 1 and selection.aliases[0][0:2] == (request_id, 0)


def test_selection_rejects_item_import_lineage_mismatch(repo, engine):
    tenant, request_id = _tenant(), f"mismatch-{uuid4()}"
    assert _seed(repo, tenant, request_id).status == "completed"
    with engine.begin() as connection:
        connection.execute(text("SELECT set_config('eidos.tenant_id',:tenant,true)"), {"tenant": tenant})
        connection.execute(text(
            "UPDATE eidos_import_request_items SET identity_sha256=:digest WHERE tenant_id=:tenant "
            "AND request_id=:request AND item_order=0"
        ), {"digest": "0" * 64, "tenant": tenant, "request": request_id})
    with pytest.raises(ValueError, match="accepted items"):
        repo.set_active_import_selection(tenant, [(request_id, 0)])
    assert repo.get_active_import_selection(tenant) is None


def test_delete_request_updates_selection_generation_and_source_delete_clears_it(repo):
    tenant = _tenant()
    a, b, c = f"delete-a-{uuid4()}", f"delete-b-{uuid4()}", f"delete-c-{uuid4()}"
    payload_a = _payload(f"synthetic:delete-a-{uuid4()}")
    payload_b = _payload(f"synthetic:delete-b-{uuid4()}")
    payload_c = _payload(f"synthetic:delete-c-{uuid4()}")
    assert _seed(repo, tenant, a, [payload_a]).status == "completed"
    assert _seed(repo, tenant, b, [payload_b]).status == "completed"
    assert _seed(repo, tenant, c, [payload_c]).status == "completed"
    assert repo.get_request_import(tenant, a, 0)["import"]["import_id"] != repo.get_request_import(tenant, b, 0)["import"]["import_id"]
    selected = repo.set_active_import_selection(tenant, [(a, 0), (b, 0)])
    assert repo.delete_source(tenant, native_conversation(payload_c).provenance.source_id, native_conversation(payload_c).provenance.source_revision)
    unchanged = repo.get_active_import_selection(tenant)
    assert unchanged is not None and unchanged.generation == selected.generation and unchanged.aliases == selected.aliases
    assert repo.delete_request(tenant, a)
    after_request_delete = repo.get_active_import_selection(tenant)
    assert after_request_delete is not None
    assert after_request_delete.generation == selected.generation + 1
    assert [(request_id, order) for request_id, order, _ in after_request_delete.aliases] == [(b, 0)]
    assert repo.delete_source(tenant, native_conversation(payload_b).provenance.source_id, native_conversation(payload_b).provenance.source_revision)
    after_source_delete = repo.get_active_import_selection(tenant)
    assert after_source_delete is not None
    assert after_source_delete.generation == after_request_delete.generation + 1
    assert after_source_delete.aliases == ()


def test_selection_and_source_delete_race_leaves_no_deleted_alias(repo):
    tenant, request_id = _tenant(), f"source-race-{uuid4()}"
    payload = _payload(f"synthetic:source-race-{uuid4()}")
    assert _seed(repo, tenant, request_id, [payload]).status == "completed"
    source_id = native_conversation(payload).provenance.source_id
    barrier = Barrier(2)

    def set_selection():
        barrier.wait()
        try:
            return repo.set_active_import_selection(tenant, [(request_id, 0)])
        except ValueError:
            return None

    def delete_source():
        barrier.wait()
        return repo.delete_source(tenant, source_id, native_conversation(payload).provenance.source_revision)

    with ThreadPoolExecutor(max_workers=2) as pool:
        selected_future = pool.submit(set_selection)
        deleted_future = pool.submit(delete_source)
        selected_future.result(timeout=10)
        assert deleted_future.result(timeout=10)
    selection = repo.get_active_import_selection(tenant)
    assert selection is None or selection.aliases == ()
    assert repo.get_request_import(tenant, request_id, 0) is None
    assert repo.get_request_evidence(tenant, request_id, 0) is None
    assert repo.get_request(tenant, request_id)["items"] == []


def test_selection_and_request_delete_race_leaves_no_deleted_alias(repo):
    tenant, request_id = _tenant(), f"race-{uuid4()}"
    assert _seed(repo, tenant, request_id).status == "completed"
    barrier = Barrier(2)

    def set_selection():
        barrier.wait()
        try:
            return repo.set_active_import_selection(tenant, [(request_id, 0)])
        except ValueError:
            return None

    def delete_request():
        barrier.wait()
        return repo.delete_request(tenant, request_id)

    with ThreadPoolExecutor(max_workers=2) as pool:
        selected_future = pool.submit(set_selection)
        deleted_future = pool.submit(delete_request)
        selected_future.result(timeout=10)
        assert deleted_future.result(timeout=10)
    selection = repo.get_active_import_selection(tenant)
    assert selection is None or selection.aliases == ()
    assert repo.get_request(tenant, request_id)["request"]["status"] == "deleted"


def test_migration_head_and_checksum(engine):
    migration = ROOT / "migrations/versions/0007_import_job_outbox.py"
    snapshot_migration = ROOT / "migrations/versions/0020_whole_directional_snapshot.py"
    manifest = json.loads((ROOT / "migrations/checksums.json").read_text(encoding="utf-8"))
    script = ScriptDirectory.from_config(Config(str(ROOT / "migrations/alembic.ini")))
    assert script.get_heads() == ["0020_whole_directional_snapshot"]
    assert script.get_current_head() == "0020_whole_directional_snapshot"
    assert script.get_revision("0020_whole_directional_snapshot").down_revision == "0019_directional_cache"
    assert script.get_revision("0019_directional_cache").down_revision == "0018_m7_deletion_ledger"
    snapshot_sha256 = hashlib.sha256(snapshot_migration.read_bytes()).hexdigest()
    assert manifest[snapshot_migration.name] == snapshot_sha256 == (
        "6e20f9aaf646c18db2438dc9e7074841bebf45266576cdbe09bab7902d59c6a6"
    )
    with engine.connect() as connection:
        assert connection.execute(text("SELECT version_num FROM alembic_version")).scalar_one() == script.get_current_head()
        assert connection.execute(text(
            "SELECT sha256 FROM eidos_migration_checksums WHERE revision='0007_import_job_outbox'"
        )).scalar_one() == manifest[migration.name] == hashlib.sha256(migration.read_bytes()).hexdigest()
        assert connection.execute(text(
            "SELECT sha256 FROM eidos_migration_checksums WHERE revision='0020_whole_directional_snapshot'"
        )).scalar_one() == snapshot_sha256
