from __future__ import annotations

import hashlib
import json
import os
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from threading import Barrier
from uuid import uuid4

import pytest
from sqlalchemy import create_engine, text

from eidos.hlm import resolve_fixture_candidate
from eidos.ingestion import parse_document
from eidos.moonphase import aggregate_fixture
from eidos.pdm import observation_from_evidence
from eidos.pdm.crosswalk import (
    CROSSWALK_VERSION,
    MAP_VERSION,
    OBSERVATION_RULE_VERSION,
    project_fixture_crosswalk,
)
from eidos.storage.repository import PostgresRepository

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
    path = ROOT / "tests/fixtures/m1_synthetic.json"
    if source_id is None:
        return path.read_bytes()
    data = json.loads(path.read_text(encoding="utf-8"))
    data["source"]["source_id"] = source_id
    return json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode("utf-8")


def _unknown_time_payload() -> bytes:
    data = json.loads(_payload())
    data["source"]["source_id"] = f"synthetic:unknown-time-{uuid4()}"
    data["source"]["revision"] = "unknown-time-v1"
    for message in data["messages"]:
        message["source_time"] = None
        message["source_time_zone"] = None
    return json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode("utf-8")


def _seed(repo: PostgresRepository, tenant: str, request_id: str, payloads: list[bytes] | None = None):
    payloads = payloads or [_payload()]
    repo.prepare_request(tenant, request_id, payloads)
    return repo.process_request(tenant, request_id, payloads)


def _snapshot_for_imports(
    repo: PostgresRepository,
    tenant: str,
    request_payloads: list[tuple[str, bytes] | tuple[str, int, bytes]],
):
    observations = []
    memberships = []
    unassigned = []
    for entry in request_payloads:
        if len(entry) == 2:
            request_id, payload = entry
            item_order = 0
        else:
            request_id, item_order, payload = entry
        conversation = parse_document(payload)
        imported = repo.get_request_import(tenant, request_id, item_order)
        assert imported is not None
        import_id = imported["import"]["import_id"]
        messages = {message.source_message_id: message for message in conversation.messages}
        items = tuple(
            observation for span in conversation.evidence_spans
            if (observation := observation_from_evidence(
                messages[span.source_message_id], span,
                resolver=resolve_fixture_candidate, observation_id=f"pdm-observation:{conversation.provenance.source_id}:{span.evidence_id}",
                observation_type="direct_user", observation_version=OBSERVATION_RULE_VERSION,
                source_id=conversation.provenance.source_id, source_revision=conversation.provenance.source_revision,
            )) is not None
        )
        projection = project_fixture_crosswalk(items)
        repo.persist_pdm_projection(
            tenant, import_id, projection, map_version=MAP_VERSION, crosswalk_version=CROSSWALK_VERSION,
        )
        observations.extend(projection.observations)
        memberships.extend(projection.memberships)
        unassigned.extend(projection.unassigned)
    return aggregate_fixture(
        tuple(observations), tuple(memberships), tuple(unassigned),
        selection_version="pdm-selection:m2-fixture:v0.1.0",
        start_utc=datetime(2026, 1, 1, tzinfo=timezone.utc),
        end_utc=datetime(2026, 1, 3, tzinfo=timezone.utc),
    )


def test_set_get_replay_generation_and_snapshot_fence(repo):
    tenant = _tenant()
    a, b = f"selection-a-{uuid4()}", f"selection-b-{uuid4()}"
    payload_a, payload_b = _payload(f"synthetic:selection-a-{uuid4()}"), _payload(f"synthetic:selection-b-{uuid4()}")
    assert _seed(repo, tenant, a, [payload_a]).status == "completed"
    assert _seed(repo, tenant, b, [payload_b]).status == "completed"
    import_a = repo.get_request_import(tenant, a, 0)["import"]["import_id"]
    import_b = repo.get_request_import(tenant, b, 0)["import"]["import_id"]
    assert import_a != import_b
    assert repo.get_active_import_selection(tenant) is None

    legacy_snapshot = _snapshot_for_imports(repo, tenant, [(a, payload_a)])
    legacy = repo.persist_moonphase_snapshot(tenant, legacy_snapshot, [(a, 0)])
    assert repo.get_moonphase_snapshot(tenant, legacy.stored_snapshot_id, a, 0) == legacy_snapshot

    first = repo.set_active_import_selection(tenant, [(b, 0), (a, 0)])
    assert first.generation == 1 and not first.replayed and len(first.aliases) == 2
    assert dict((request_id, import_id) for request_id, _, import_id in first.aliases) == {a: import_a, b: import_b}
    assert repo.get_active_import_selection(tenant) == first
    assert repo.get_active_import_selection(f"other-{uuid4()}") is None
    assert repo.get_moonphase_snapshot(tenant, legacy.stored_snapshot_id, a, 0) is None

    same = repo.set_active_import_selection(tenant, [(a, 0), (b, 0)])
    assert same.generation == 1 and same.replayed and same.aliases == first.aliases
    snapshot = _snapshot_for_imports(repo, tenant, [(a, payload_a), (b, payload_b)])
    stored = repo.persist_moonphase_snapshot(tenant, snapshot, [(a, 0), (b, 0)])
    assert not stored.replayed
    assert repo.get_moonphase_snapshot(tenant, stored.stored_snapshot_id, a, 0) == snapshot
    cell_id = snapshot.cell_states[0].slot_id
    assert repo.get_snapshot_cell_evidence(tenant, stored.stored_snapshot_id, a, 0, cell_id) is not None
    replay = repo.persist_moonphase_snapshot(tenant, snapshot, [(a, 0), (b, 0)])
    assert replay.replayed and replay.stored_snapshot_id == stored.stored_snapshot_id

    excluded = repo.set_active_import_selection(tenant, [(a, 0)])
    assert excluded.generation == 2 and not excluded.replayed
    assert repo.get_moonphase_snapshot(tenant, stored.stored_snapshot_id, a, 0) is None
    assert repo.get_snapshot_cell_evidence(tenant, stored.stored_snapshot_id, a, 0, cell_id) is None
    restored = repo.set_active_import_selection(tenant, [(a, 0), (b, 0)])
    assert restored.generation == 3 and not restored.replayed
    assert repo.get_moonphase_snapshot(tenant, stored.stored_snapshot_id, a, 0) is None
    regenerated = repo.persist_moonphase_snapshot(tenant, snapshot, [(a, 0), (b, 0)])
    assert regenerated.stored_snapshot_id != stored.stored_snapshot_id


def test_same_text_distinct_items_in_one_request_can_be_deleted_independently(repo):
    """One multi-item request can delete A without revoking same-text B."""
    tenant = _tenant()
    request_id = f"e68-multi-{uuid4()}"
    source_a, source_b = "synthetic:canonical-conversation", f"synthetic:e68-b-{uuid4()}"
    intent = "e68-synthetic-same-intent"

    def payload(source_id: str, conversation_id: str) -> bytes:
        data = json.loads(_payload(source_id))
        data["conversation_id"] = conversation_id
        return json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode("utf-8")

    payload_a = _payload()
    payload_b = payload(source_b, f"conversation-b-{uuid4()}")
    conversation_a, conversation_b = parse_document(payload_a), parse_document(payload_b)
    assert conversation_a.provenance.source_id != conversation_b.provenance.source_id
    assert conversation_a.conversation_id != conversation_b.conversation_id
    assert [message.content_parts for message in conversation_a.messages] == [
        message.content_parts for message in conversation_b.messages
    ]

    def accessible() -> list[str]:
        selection = repo.get_active_import_selection(tenant)
        if selection is None:
            return []
        source_ids = []
        for request_id, item_order, _import_id in selection.aliases:
            item = repo.get_request_import(tenant, request_id, item_order)
            if item is not None:
                source_ids.append(item["import"]["source_id"])
        return source_ids

    payloads = [payload_a, payload_b]
    intents = [intent, intent]
    repo.prepare_request(tenant, request_id, payloads, import_intents=intents)
    assert repo.process_request(tenant, request_id, payloads, import_intents=intents).status == "completed"
    selection_a = repo.set_active_import_selection(tenant, [(request_id, 0)])
    assert selection_a.generation == 1
    assert accessible() == [source_a]  # 1 accessible source

    selection_ab = repo.set_active_import_selection(tenant, [(request_id, 0), (request_id, 1)])
    assert selection_ab.generation == 2
    assert accessible() == [source_a, source_b]  # 2 accessible sources

    repo.prepare_request(tenant, request_id, payloads, import_intents=intents)
    retry = repo.process_request(tenant, request_id, payloads, import_intents=intents)
    assert retry.status == "completed" and retry.replayed
    replayed_selection = repo.set_active_import_selection(tenant, [(request_id, 0), (request_id, 1)])
    assert replayed_selection.generation == 2 and replayed_selection.replayed
    assert accessible() == [source_a, source_b]  # same-intent retry remains at 2

    snapshot = _snapshot_for_imports(
        repo, tenant, [(request_id, 0, payload_a), (request_id, 1, payload_b)]
    )
    stored = repo.persist_moonphase_snapshot(tenant, snapshot, [(request_id, 0), (request_id, 1)])
    slot_id = "pdm:slot:fixture:preferences:music"
    assert repo.get_moonphase_snapshot(tenant, stored.stored_snapshot_id, request_id, 0) == snapshot
    assert repo.get_snapshot_cell_evidence(
        tenant, stored.stored_snapshot_id, request_id, 0, slot_id
    ) is not None
    assert repo.get_snapshot_cell_lineage(
        tenant, stored.stored_snapshot_id, request_id, 0, slot_id, "E1"
    ) is not None
    assert repo.get_request_evidence(tenant, request_id, 0)
    assert repo.get_request_evidence(tenant, request_id, 1)
    import_a = repo.get_request_import(tenant, request_id, 0)["import"]["import_id"]
    import_b = repo.get_request_import(tenant, request_id, 1)["import"]["import_id"]
    projection_a = repo.get_pdm_projection(tenant, import_a)
    projection_b = repo.get_pdm_projection(tenant, import_b)
    assert projection_a is not None and projection_b is not None
    pending_events = repo.pending_import_events(tenant)
    assert len(pending_events) == 1
    assert {result["item_order"] for result in pending_events[0]["result_ids"]} == {0, 1}
    search_a = repo.search_music_preference_evidence(
        tenant, request_id, 0,
        source_id=source_a,
        source_revision=conversation_a.provenance.source_revision,
        source_sha256=conversation_a.provenance.source_sha256_utf8,
    )
    assert search_a is not None

    assert repo.delete_request_item(tenant, request_id, 9) is False
    assert repo.delete_request_item(_tenant(), request_id, 0) is False
    assert repo.get_active_import_selection(tenant).generation == 2
    assert repo.delete_request_item(tenant, request_id, 0)
    assert repo.delete_request_item(tenant, request_id, 0) is False
    pending_events = repo.pending_import_events(tenant)
    assert len(pending_events) == 1
    assert [result["item_order"] for result in pending_events[0]["result_ids"]] == [1]
    remaining = repo.get_active_import_selection(tenant)
    assert remaining is not None and remaining.generation == 3
    assert [(rid, order) for rid, order, _ in remaining.aliases] == [(request_id, 1)]
    assert accessible() == [source_b]  # 1 accessible source; B survives
    assert repo.get_request_import(tenant, request_id, 0) is None
    assert repo.get_request_import(tenant, request_id, 1) is not None
    assert repo.get_pdm_projection(tenant, import_a) is None
    assert repo.get_pdm_projection(tenant, import_b) == projection_b
    replay_claim = repo.claim_import_job(
        tenant, request_id, payloads, import_intents=intents,
    )
    assert replay_claim.state == "completed"
    assert replay_claim.result_ids == ({"item_order": 1, "import_id": str(import_b)},)
    assert repo.get_request_evidence(tenant, request_id, 0) is None
    assert repo.get_request_evidence(tenant, request_id, 1)
    assert repo.get_moonphase_snapshot(tenant, stored.stored_snapshot_id, request_id, 0) is None
    assert repo.get_snapshot_cell_evidence(
        tenant, stored.stored_snapshot_id, request_id, 0, slot_id
    ) is None
    assert repo.get_snapshot_cell_lineage(
        tenant, stored.stored_snapshot_id, request_id, 0, slot_id, "E1"
    ) is None
    assert repo.search_music_preference_evidence(
        tenant, request_id, 0,
        source_id=source_a,
        source_revision=conversation_a.provenance.source_revision,
        source_sha256=conversation_a.provenance.source_sha256_utf8,
    ) is None
    b_snapshot = _snapshot_for_imports(repo, tenant, [(request_id, 1, payload_b)])
    stored_b = repo.persist_moonphase_snapshot(tenant, b_snapshot, [(request_id, 1)])
    assert repo.get_moonphase_snapshot(tenant, stored_b.stored_snapshot_id, request_id, 1) == b_snapshot
    assert repo.get_snapshot_cell_evidence(
        tenant, stored_b.stored_snapshot_id, request_id, 1, slot_id
    ) is not None
    assert repo.get_snapshot_cell_lineage(
        tenant, stored_b.stored_snapshot_id, request_id, 1, slot_id, "E1"
    ) is not None


def test_item_delete_preserves_acked_outbox_history_but_revokes_storage_access(repo):
    """Acknowledged delivery is historical; stale item handles remain unreadable."""
    tenant = _tenant()
    request_id = f"e68-acked-{uuid4()}"
    source_b = f"synthetic:e68-acked-b-{uuid4()}"
    payload_a = _payload()
    data_b = json.loads(_payload())
    data_b["source"]["source_id"] = source_b
    data_b["conversation_id"] = f"e68-acked-conversation-{uuid4()}"
    payload_b = json.dumps(data_b, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    payloads = [payload_a, payload_b]
    intents = ["e68-acked-a", "e68-acked-b"]
    repo.prepare_request(tenant, request_id, payloads, import_intents=intents)
    assert repo.process_request(tenant, request_id, payloads, import_intents=intents).status == "completed"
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


def test_m1_user_evidence_selection_does_not_require_pdm_projection(repo, engine):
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
    _snapshot_for_imports(repo, tenant, [(request_id, payload)])
    still_selected = repo.set_active_import_selection(tenant, [(request_id, 0)])
    assert still_selected.generation == 1 and still_selected.replayed


def test_first_empty_selection_initializes_and_fences_legacy_snapshots(repo):
    tenant, request_id = _tenant(), f"empty-{uuid4()}"
    assert _seed(repo, tenant, request_id).status == "completed"
    snapshot = _snapshot_for_imports(repo, tenant, [(request_id, _payload())])
    legacy = repo.persist_moonphase_snapshot(tenant, snapshot, [(request_id, 0)])
    first = repo.set_active_import_selection(tenant, [])
    assert first.generation == 1 and not first.replayed and first.aliases == ()
    assert repo.get_moonphase_snapshot(tenant, legacy.stored_snapshot_id, request_id, 0) is None
    replay = repo.set_active_import_selection(tenant, [])
    assert replay.generation == 1 and replay.replayed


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
    assert repo.delete_source(tenant, parse_document(payload_c).provenance.source_id, "1")
    unchanged = repo.get_active_import_selection(tenant)
    assert unchanged is not None and unchanged.generation == selected.generation and unchanged.aliases == selected.aliases
    assert repo.delete_request(tenant, a)
    after_request_delete = repo.get_active_import_selection(tenant)
    assert after_request_delete is not None
    assert after_request_delete.generation == selected.generation + 1
    assert [(request_id, order) for request_id, order, _ in after_request_delete.aliases] == [(b, 0)]
    assert repo.delete_source(tenant, parse_document(payload_b).provenance.source_id, "1")
    after_source_delete = repo.get_active_import_selection(tenant)
    assert after_source_delete is not None
    assert after_source_delete.generation == after_request_delete.generation + 1
    assert after_source_delete.aliases == ()


def test_selection_and_source_delete_race_leaves_no_deleted_alias(repo):
    tenant, request_id = _tenant(), f"source-race-{uuid4()}"
    payload = _payload(f"synthetic:source-race-{uuid4()}")
    assert _seed(repo, tenant, request_id, [payload]).status == "completed"
    source_id = parse_document(payload).provenance.source_id
    barrier = Barrier(2)

    def set_selection():
        barrier.wait()
        try:
            return repo.set_active_import_selection(tenant, [(request_id, 0)])
        except ValueError:
            return None

    def delete_source():
        barrier.wait()
        return repo.delete_source(tenant, source_id, "1")

    with ThreadPoolExecutor(max_workers=2) as pool:
        selected_future = pool.submit(set_selection)
        deleted_future = pool.submit(delete_source)
        selected_future.result(timeout=10)
        assert deleted_future.result(timeout=10)
    selection = repo.get_active_import_selection(tenant)
    assert selection is None or selection.aliases == ()
    assert repo.get_request(tenant, request_id)["request"]["status"] == "source_deleted"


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
    manifest = json.loads((ROOT / "migrations/checksums.json").read_text(encoding="utf-8"))
    with engine.connect() as connection:
        assert connection.execute(text("SELECT version_num FROM alembic_version")).scalar_one() == "0013_meaning_vectors"
        assert connection.execute(text(
            "SELECT sha256 FROM eidos_migration_checksums WHERE revision='0007_import_job_outbox'"
        )).scalar_one() == manifest[migration.name] == hashlib.sha256(migration.read_bytes()).hexdigest()
