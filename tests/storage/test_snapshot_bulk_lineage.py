from __future__ import annotations

from contextlib import nullcontext
from datetime import date, datetime, timezone
from hashlib import sha256
import os
from pathlib import Path
import sys
from uuid import UUID
from uuid import uuid4
from urllib.parse import urlparse

import pytest
from sqlalchemy import create_engine, text

from eidos.pdm.approved_bridge import BRIDGE_CROSSWALK_VERSION
from eidos.pdm.meaning_catalog import APPROVED_MAP_VERSION
from eidos.moonphase.geometry import APPROVED_GEOMETRY_VERSION
from eidos.storage.repositories import snapshot_lineage


class _Result:
    def __init__(self, rows=()):
        self.rows = list(rows)

    def mappings(self):
        return self

    def one_or_none(self):
        return self.rows[0] if len(self.rows) == 1 else None

    def first(self):
        return self.rows[0] if self.rows else None

    def all(self):
        return self.rows


class _CountingConnection:
    def __init__(self, slots):
        self.slots = tuple(slots)
        self.statements = []
        self.import_id = UUID("c54d6f34-f565-4abd-9e49-060090b212f1")
        self.digest = sha256(b"synthetic observed span").hexdigest()
        self.snapshot = {
            "map_version": APPROVED_MAP_VERSION,
            "crosswalk_version": BRIDGE_CROSSWALK_VERSION,
            "geometry_version": APPROVED_GEOMETRY_VERSION,
            "active_selection_generation": 1,
        }

    def execute(self, statement, params=None):
        sql = str(statement)
        self.statements.append(sql)
        params = params or {}
        if "SELECT map_version,crosswalk_version,geometry_version" in sql:
            return _Result([self.snapshot])
        if "FROM eidos_moonphase_cell_observations cell_ref" in sql:
            slots = params.get("slots", [params.get("slot")])
            return _Result([self.evidence_row(slot) for slot in slots if slot in self.slots])
        raise AssertionError(f"unexpected SQL in synthetic count fixture: {sql}")

    def evidence_row(self, slot):
        evidence_id = f"evidence:{slot}"
        return {
            "slot_id": slot,
            "observation_id": f"observation:{slot}",
            "cell_import_id": self.import_id,
            "cell_observation_row_id": f"row:{slot}",
            "selected_observation_row_id": f"row:{slot}",
            "evidence_id": evidence_id,
            "source_id": "synthetic:bulk-read",
            "source_revision": "1",
            "source_message_id": f"message:{slot}",
            "content_part_id": f"part:{slot}",
            "source_role": "user",
            "evidence_start": 0,
            "evidence_end": len("synthetic observed span"),
            "evidence_sha256_utf8": self.digest,
            "membership_slot_id": slot,
            "map_version": APPROVED_MAP_VERSION,
            "crosswalk_version": BRIDGE_CROSSWALK_VERSION,
            "weight": 1.0,
            "stored_evidence_id": evidence_id,
            "evidence_message_id": f"message:{slot}",
            "evidence_role": "user",
            "evidence_part_id": f"part:{slot}",
            "start_offset": 0,
            "end_offset": len("synthetic observed span"),
            "exact_text": "synthetic observed span",
            "text_sha256": self.digest,
            "stored_message_id": f"message:{slot}",
            "message_role": "user",
            "stored_part_id": f"part:{slot}",
            "part_type": "text",
            "text_content": "synthetic observed span",
            "import_source_id": "synthetic:bulk-read",
            "import_source_revision": "1",
        }


class _Engine:
    def __init__(self, connection):
        self.connection = connection

    def begin(self):
        return nullcontext(self.connection)


@pytest.fixture(scope="session")
def guarded_engine():
    url = os.environ.get("EIDOS_M6_TEST_DATABASE_URL")
    if not url:
        pytest.skip("requires the isolated EIDOS-110 PostgreSQL target")
    parsed = urlparse(url)
    assert (parsed.scheme, parsed.hostname, parsed.port, parsed.path, parsed.username) == (
        "postgresql+psycopg", "127.0.0.1", 55447, "/eidos_m6_e110_test", "eidos_m6_e110_app",
    )
    engine = create_engine(url, pool_pre_ping=True)
    with engine.connect() as connection:
        identity = connection.execute(text(
            "SELECT current_database(),current_user,current_setting('server_version_num')::int,"
            "(SELECT extversion FROM pg_extension WHERE extname='vector'),"
            "(SELECT rolsuper FROM pg_roles WHERE rolname=current_user)"
        )).one()
    assert identity == ("eidos_m6_e110_test", "eidos_m6_e110_app", 180007, "0.8.7", False)
    yield engine
    engine.dispose()


def test_current_evidence_sql_count_is_bounded_for_12_vs_120_observed_cells(monkeypatch):
    selected_import = UUID("c54d6f34-f565-4abd-9e49-060090b212f1")
    monkeypatch.setattr(snapshot_lineage, "_set_tenant", lambda *_args: None)
    monkeypatch.setattr(snapshot_lineage, "_lock_snapshot_request_aliases", lambda *_args: ([{
        "request_id": "bulk-request", "item_order": 0, "import_id": selected_import,
    }], selected_import))
    monkeypatch.setattr(snapshot_lineage, "_snapshot_selection_is_current", lambda *_args: True)
    monkeypatch.setattr(snapshot_lineage, "_snapshot_native_rights_are_current", lambda *_args: True)
    monkeypatch.setattr(snapshot_lineage, "_snapshot_slots", lambda _snapshot: {
        slot: (0.0, 0.0, 0.0) for slot in _snapshot["slots"]
    })

    counts = {}
    baseline_counts = {}
    results = {}
    references = {}
    for cell_count in (12, 120):
        slots = tuple(f"synthetic:slot:{index:03}" for index in range(cell_count))
        connection = _CountingConnection(slots)
        connection.snapshot["slots"] = slots
        repository = snapshot_lineage.SnapshotLineageRepository()
        repository._engine = _Engine(connection)
        expected = tuple(
            repository.get_snapshot_cell_evidence(
                "synthetic:tenant", "synthetic:snapshot", "bulk-request", 0, slot,
            )
            for slot in slots
        )
        baseline_counts[cell_count] = len(connection.statements)
        references[cell_count] = expected
        connection.statements.clear()
        actual = repository.get_snapshot_cells_evidence(
            "synthetic:tenant", "synthetic:snapshot", "bulk-request", 0, slots,
        )
        results[cell_count] = tuple(actual[slot] for slot in slots)
        counts[cell_count] = len(connection.statements)

    assert all(len(rows) == 1 for rows in results[12])
    assert all(len(rows) == 1 for rows in results[120])
    assert results == references
    # Independent expected values do not rely on the scalar wrapper.
    for count, groups in results.items():
        for index, rows in enumerate(groups):
            slot = f"synthetic:slot:{index:03}"
            assert rows == [{
                "observation_id": f"observation:{slot}",
                "evidence_id": f"evidence:{slot}",
                "source_message_id": f"message:{slot}",
                "source_role": "user",
                "content_part_id": f"part:{slot}",
                "start_offset": 0,
                "end_offset": len("synthetic observed span"),
                "text_sha256": sha256(b"synthetic observed span").hexdigest(),
                "exact_text": "synthetic observed span",
            }]
    assert baseline_counts == {12: 24, 120: 240}
    assert counts[12] == counts[120] == 2


def test_bulk_evidence_preserves_unobserved_vs_unavailable_cell_semantics(monkeypatch):
    selected_import = UUID("c54d6f34-f565-4abd-9e49-060090b212f1")
    observed, unobserved, unavailable = "synthetic:observed", "synthetic:unobserved", "synthetic:outside-geometry"
    connection = _CountingConnection((observed,))
    connection.snapshot["slots"] = (observed, unobserved)
    monkeypatch.setattr(snapshot_lineage, "_set_tenant", lambda *_args: None)
    monkeypatch.setattr(snapshot_lineage, "_lock_snapshot_request_aliases", lambda *_args: ([{
        "request_id": "bulk-request", "item_order": 0, "import_id": selected_import,
    }], selected_import))
    monkeypatch.setattr(snapshot_lineage, "_snapshot_selection_is_current", lambda *_args: True)
    monkeypatch.setattr(snapshot_lineage, "_snapshot_native_rights_are_current", lambda *_args: True)
    monkeypatch.setattr(snapshot_lineage, "_snapshot_slots", lambda snapshot: {
        slot: (0.0, 0.0, 0.0) for slot in snapshot["slots"]
    })
    repository = snapshot_lineage.SnapshotLineageRepository()
    repository._engine = _Engine(connection)

    result = repository.get_snapshot_cells_evidence(
        "synthetic:tenant", "synthetic:snapshot", "bulk-request", 0,
        (observed, unobserved, unavailable),
    )

    assert len(result[observed]) == 1
    assert result[unobserved] == []
    assert result[unavailable] is None


def test_guarded_bulk_reads_keep_membership_rows_scoped_to_each_cell_slot(guarded_engine):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "environment"))
    from eidos.application import import_native_exports
    from eidos.hlm.resolver import resolve_native_catalog_utterance
    from eidos.moonphase.aggregate import _aggregate
    from eidos.moonphase.domain import GEOMETRY_VERSION, SLOT_COORDINATES
    from eidos.pdm.crosswalk import (
        CAREER_DATA_ENGINEERING_SLOT,
        CROSSWALK_VERSION,
        MAP_VERSION,
        MUSIC_PREFERENCE_SLOT,
        OBSERVATION_RULE_VERSION,
        CrosswalkProjection,
    )
    from eidos.pdm.domain import Membership, observation_from_evidence
    from eidos.storage.evidence import _rehydrate_stored_evidence
    from eidos.storage.repository import PostgresRepository

    tenant = f"e110-multislot-{uuid4()}"
    request_id = f"e110-multislot-request-{uuid4()}"
    repository = PostgresRepository(guarded_engine)
    source = (Path(__file__).parent / "fixtures" / "native_unicode_music.json").read_bytes()
    result = import_native_exports(
        [("native-unicode-music.json", source)], export_namespace="eidos-e110-multislot-test",
        tenant_id=tenant, request_id=request_id, repository=repository,
        import_intent="eidos-m6-multislot-lineage-test",
    )
    assert result.request.status == "completed"
    repository.set_active_import_selection(tenant, [(request_id, 0)])
    stored = repository.get_request_import(tenant, request_id, 0)
    assert stored is not None
    messages, spans = _rehydrate_stored_evidence(stored)
    imported = stored["import"]
    observation = None
    for evidence_id, span in spans.items():
        message = messages[span.source_message_id]
        resolution = resolve_native_catalog_utterance(evidence_id, message.role, span.text)
        if resolution.decision == "mapped":
            observation = observation_from_evidence(
                message, span, observation_id=f"e110-multislot:{evidence_id}",
                observation_type="direct_user", observation_version=OBSERVATION_RULE_VERSION,
                source_id=imported["source_id"], source_revision=imported["source_revision"],
                precomputed_resolution=resolution,
            )
            break
    assert observation is not None
    slots = (MUSIC_PREFERENCE_SLOT, CAREER_DATA_ENGINEERING_SLOT)
    projection = CrosswalkProjection(
        (observation,),
        tuple(Membership(
            observation.observation_id, slot, MAP_VERSION, CROSSWALK_VERSION,
            "fixture_direct_support", 0.5,
        ) for slot in slots),
        (),
    )
    repository.persist_pdm_projection(
        tenant, imported["import_id"], projection,
        map_version=MAP_VERSION, crosswalk_version=CROSSWALK_VERSION,
    )
    snapshot = _aggregate(
        (observation,), projection.memberships, (), selection_version="e110-multislot-v1",
        start_utc=datetime(2026, 1, 1, tzinfo=timezone.utc),
        end_utc=datetime(2026, 1, 2, tzinfo=timezone.utc), timezone_name="UTC",
        map_version=MAP_VERSION, crosswalk_version=CROSSWALK_VERSION,
        geometry_version=GEOMETRY_VERSION, coordinates=SLOT_COORDINATES,
    )
    saved = repository.persist_moonphase_snapshot(tenant, snapshot, [(request_id, 0)])

    expected = {
        slot: repository.get_snapshot_cell_evidence(tenant, saved.stored_snapshot_id, request_id, 0, slot)
        for slot in slots
    }
    assert all(len(rows or ()) == 1 for rows in expected.values())
    assert repository.get_snapshot_cells_evidence(
        tenant, saved.stored_snapshot_id, request_id, 0, slots,
    ) == expected
    targets = tuple(
        snapshot_lineage.SnapshotLineageTarget(slot, rows[0]["evidence_id"], rows[0]["observation_id"])
        for slot, rows in expected.items() if rows
    )
    scalar_lineages = tuple(
        repository.get_snapshot_cell_lineage(
            tenant, saved.stored_snapshot_id, request_id, 0,
            target.slot_id, target.evidence_id, observation_id=target.observation_id,
        ) for target in targets
    )
    assert repository.get_snapshot_cell_lineages(
        tenant, saved.stored_snapshot_id, request_id, 0, targets,
    ) == scalar_lineages


def test_guarded_postgres_bulk_reads_match_scalar_and_keep_tenant_selection_fences(guarded_engine):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "environment"))
    from eidos.application import import_native_exports
    from eidos.storage.repository import PostgresRepository
    from native_search_state import seed_native_search_snapshot

    tenant = f"e110-bulk-{uuid4()}"
    request_id = f"e110-bulk-request-{uuid4()}"
    repository = PostgresRepository(guarded_engine)
    source = (Path(__file__).parent / "fixtures" / "native_unicode_music.json").read_bytes()
    imported = import_native_exports(
        [("native-unicode-music.json", source)], export_namespace="eidos-e110-bulk-test",
        tenant_id=tenant, request_id=request_id, repository=repository,
        import_intent="eidos-m6-bulk-lineage-test",
    )
    assert imported.request.status == "completed"
    alternate_request_id = f"e110-bulk-alternate-{uuid4()}"
    alternate = import_native_exports(
        [("native-unicode-music.json", source)], export_namespace="eidos-e110-bulk-test",
        tenant_id=tenant, request_id=alternate_request_id, repository=repository,
        import_intent="eidos-m6-bulk-lineage-test",
    )
    assert alternate.request.status == "completed"
    repository.set_active_import_selection(tenant, [(request_id, 0)])
    seeded = seed_native_search_snapshot(
        repository, tenant_id=tenant, request_id=request_id, item_order=0,
        start_date=date(2026, 1, 1), end_date=date(2026, 1, 2), timezone_name="UTC",
    )
    stored_snapshot_id = seeded.stored_snapshot_id
    stored_snapshot = repository.get_moonphase_snapshot(tenant, stored_snapshot_id, request_id, 0)
    assert stored_snapshot is not None and len(stored_snapshot.cell_states) == 1
    cell = stored_snapshot.cell_states[0]
    scalar_evidence = repository.get_snapshot_cell_evidence(
        tenant, stored_snapshot_id, request_id, 0, cell.slot_id,
    )
    assert scalar_evidence and len(scalar_evidence) == 1
    assert scalar_evidence[0]["exact_text"] == "I enjoy listening to music."
    assert scalar_evidence[0]["text_sha256"] == sha256(b"I enjoy listening to music.").hexdigest()
    targets = tuple(
        snapshot_lineage.SnapshotLineageTarget(cell.slot_id, row["evidence_id"], row["observation_id"])
        for row in scalar_evidence
    )
    from sqlalchemy import event
    statement_log = []
    def count_statement(_connection, _cursor, statement, _parameters, _context, _executemany):
        statement_log.append(statement)
    event.listen(guarded_engine, "before_cursor_execute", count_statement)
    evidence_counts = {}
    lineage_counts = {}
    try:
        expected_evidence = {cell.slot_id: repository.get_snapshot_cell_evidence(
            tenant, stored_snapshot_id, request_id, 0, cell.slot_id,
        )}
        scalar_evidence_count = len(statement_log)
        statement_log.clear()
        actual_evidence = repository.get_snapshot_cells_evidence(
            tenant, stored_snapshot_id, request_id, 0, (cell.slot_id,),
        )
        evidence_counts[1] = len(statement_log)
        assert actual_evidence == expected_evidence
        assert evidence_counts[1] == scalar_evidence_count

        statement_log.clear()
        scalar_lineages = tuple(
            repository.get_snapshot_cell_lineage(
                tenant, stored_snapshot_id, request_id, 0,
                target.slot_id, target.evidence_id, observation_id=target.observation_id,
            ) for target in targets
        )
        scalar_lineage_count = len(statement_log)
        statement_log.clear()
        actual_lineages = repository.get_snapshot_cell_lineages(
            tenant, stored_snapshot_id, request_id, 0, targets,
        )
        lineage_counts[1] = len(statement_log)
        assert actual_lineages == scalar_lineages
        assert lineage_counts[1] == scalar_lineage_count
    finally:
        event.remove(guarded_engine, "before_cursor_execute", count_statement)

    assert repository.get_snapshot_cells_evidence(
        f"{tenant}-foreign", stored_snapshot_id, request_id, 0, [cell.slot_id],
    ) == {cell.slot_id: None}
    assert repository.get_snapshot_cell_lineages(
        f"{tenant}-foreign", stored_snapshot_id, request_id, 0, targets,
    ) == (None,)

    repository.set_active_import_selection(tenant, [(alternate_request_id, 0)])
    assert repository.get_snapshot_cells_evidence(
        tenant, stored_snapshot_id, request_id, 0, [cell.slot_id],
    ) == {cell.slot_id: None}
    assert repository.get_snapshot_cell_lineages(
        tenant, stored_snapshot_id, request_id, 0, targets,
    ) == (None,)
    repository.set_active_import_selection(tenant, [(request_id, 0)])
    refreshed = repository.persist_moonphase_snapshot(tenant, stored_snapshot, [(request_id, 0)])
    assert refreshed.stored_snapshot_id != stored_snapshot_id
    rights_bytes = (Path(__file__).parent / "fixtures" / "native_unicode_span_rights_v1.json").read_bytes()
    repository.withdraw_native_span_rights(
        tenant, sha256(source).hexdigest(), rights_manifest_bytes=rights_bytes,
    )
    assert repository.get_snapshot_cells_evidence(
        tenant, refreshed.stored_snapshot_id, request_id, 0, [cell.slot_id],
    ) == {cell.slot_id: None}
    assert repository.get_snapshot_cell_lineages(
        tenant, refreshed.stored_snapshot_id, request_id, 0, targets,
    ) == (None,)


def test_whole_lineage_read_shares_one_preflight_across_aliases(monkeypatch):
    ids = [uuid4() for _ in range(120)]
    slot = "synthetic:slot"
    refs = [{"request_id": f"request-{i}", "item_order": 0, "import_id": key}
            for i, key in enumerate(ids)]
    preflight_calls = []
    geometry_calls = []
    class Connection:
        def execute(self, statement, params=None):
            sql = str(statement)
            if "SELECT stored_snapshot_id,content_snapshot_id" in sql:
                return _Result([{"active_selection_generation": 1, "map_version": APPROVED_MAP_VERSION,
                                 "crosswalk_version": BRIDGE_CROSSWALK_VERSION}])
            assert "FROM targets JOIN" in sql
            assert params["imports"] == ids[:len(params["indices"])]
            return _Result([{"target_index": i, "import_id": imp}
                            for i, imp in zip(params["indices"], params["imports"])])
    def preflight(*args):
        preflight_calls.append(args[-2:])
        return refs, ids[0]
    def geometry(_snapshot):
        geometry_calls.append(True)
        return {slot: (0.0, 0.0, 0.0)}
    monkeypatch.setattr(snapshot_lineage, "_set_tenant", lambda *_args: None)
    monkeypatch.setattr(snapshot_lineage, "_lock_snapshot_request_aliases", preflight)
    monkeypatch.setattr(snapshot_lineage, "_snapshot_selection_is_current", lambda *_args: True)
    monkeypatch.setattr(snapshot_lineage, "_snapshot_native_rights_are_current", lambda *_args: True)
    monkeypatch.setattr(snapshot_lineage, "_snapshot_slots", geometry)
    monkeypatch.setattr(snapshot_lineage, "_snapshot_lineage_result", lambda row, _snapshot, _refs, selected, _slot:
                        {"import": selected} if row["import_id"] == selected else None)
    repository = snapshot_lineage.SnapshotLineageRepository()
    repository._engine = _Engine(Connection())
    for count in (12, 120):
        target = snapshot_lineage.SnapshotLineageTarget(slot, "evidence", "observation")
        batch = tuple((f"request-{i}", 0, target) for i in range(count))
        assert repository.get_snapshot_cell_lineages_for_aliases("tenant", "snapshot", batch) == tuple(
            {"import": key} for key in ids[:count])
    assert len(preflight_calls) == len(geometry_calls) == 2
