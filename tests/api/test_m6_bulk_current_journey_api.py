from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import importlib
import json
import os
from pathlib import Path
import sys
from uuid import uuid4

from fastapi.testclient import TestClient
from sqlalchemy import event

from eidos.application import import_native_exports
from eidos.hlm.resolver import resolve_native_catalog_utterance
from eidos.moonphase.domain import SEMANTIC_FORMULA_VERSION, CellState, Snapshot
from eidos.moonphase.geometry import APPROVED_GEOMETRY_VERSION, load_approved_geometry
from eidos.paths import ONTOLOGY_CATALOG_ROOT
from eidos.pdm.approved_bridge import BRIDGE_CROSSWALK_VERSION
from eidos.pdm.catalog_matching import (
    EMBEDDING_VERSION, MODEL_REVISION, SIMILARITY_CROSSWALK_VERSION, SIMILARITY_REASON,
)
from eidos.pdm.crosswalk import CrosswalkProjection, OBSERVATION_RULE_VERSION
from eidos.pdm.domain import Membership, observation_from_evidence
from eidos.pdm.meaning_catalog import APPROVED_MAP_VERSION, load_approved_catalog
from eidos.storage.evidence import _rehydrate_stored_evidence

ROOT = Path(__file__).resolve().parents[2]
RIGHTS_PATH = ROOT / "tests/storage/fixtures/native_span_rights_v2.json"
SOURCE_PATH = "tests/storage/fixtures/native_m1_music.json"
TOKEN = "e110-current-journey-test-token-with-32-byte-length"
TENANT = f"e110-current-journey-{uuid4()}"


def _guarded_database_url() -> str:
    url = os.environ.get("EIDOS_M6_TEST_DATABASE_URL")
    if not url:
        import pytest
        pytest.skip("requires the isolated EIDOS-110 PostgreSQL target")
    from urllib.parse import urlparse
    parsed = urlparse(url)
    assert (parsed.scheme, parsed.hostname, parsed.port, parsed.path, parsed.username) == (
        "postgresql+psycopg", "127.0.0.1", 55447, "/eidos_m6_e110_test", "eidos_m6_e110_app",
    )
    return url


def _seed_multi_cell_snapshot(repository, tenant_id, cell_count: int):
    rights_bytes = RIGHTS_PATH.read_bytes()
    rights = json.loads(rights_bytes)
    source_entry = next(item for item in rights["sources"] if item["path"] == SOURCE_PATH)
    source_bytes = (ROOT / SOURCE_PATH).read_bytes()
    assert hashlib.sha256(source_bytes).hexdigest() == source_entry["sha256"]
    catalog = load_approved_catalog(ONTOLOGY_CATALOG_ROOT)
    geometry = load_approved_geometry(catalog)
    slots = geometry.slots[:cell_count]
    meanings = {item.production_id: item for item in catalog.meanings}
    aliases = []
    observations = []
    memberships = []

    for alias_index in range(12):
        namespace = f"eidos-e110-sql-count-{cell_count}-{alias_index}"
        request_id = f"e110-sql-count-{cell_count}-{alias_index:03d}-{uuid4()}"
        imported = import_native_exports(
            [(SOURCE_PATH, source_bytes)], export_namespace=namespace,
            tenant_id=tenant_id, request_id=request_id, repository=repository,
            import_intent=f"eidos-m6-current-journey-count-{cell_count}",
        )
        assert imported.request.status == "completed"
        item = repository.get_request_import(tenant_id, request_id, 0)
        assert item is not None
        messages, spans = _rehydrate_stored_evidence(item)
        imported_observations = []
        for evidence_id, span in sorted(spans.items()):
            message = messages[span.source_message_id]
            if message.role != "user":
                continue
            resolution = resolve_native_catalog_utterance(evidence_id, message.role, span.text)
            observation = observation_from_evidence(
                message, span, observation_id=f"e110-observation:{namespace}:{evidence_id}",
                observation_type="direct_user", observation_version=OBSERVATION_RULE_VERSION,
                source_id=item["import"]["source_id"],
                source_revision=item["import"]["source_revision"],
                precomputed_resolution=resolution,
            )
            if observation is not None:
                imported_observations.append(observation)
        assert len(imported_observations) == 1
        observations.extend(imported_observations)
        selected_slots = slots[alias_index:alias_index + 1] if cell_count == 12 else slots[
            alias_index * 10:(alias_index + 1) * 10
        ]
        assert len(selected_slots) == (1 if cell_count == 12 else 10)
        for slot in selected_slots:
            meaning = meanings[slot.production_id]
            memberships.append(Membership(
                imported_observations[0].observation_id, slot.production_id,
                APPROVED_MAP_VERSION, SIMILARITY_CROSSWALK_VERSION, SIMILARITY_REASON,
                1.0, 0.75, MODEL_REVISION, EMBEDDING_VERSION, meaning.rule_sha256,
            ))
        projection = CrosswalkProjection(tuple(imported_observations), tuple(
            membership for membership in memberships
            if membership.observation_id == imported_observations[0].observation_id
        ), ())
        repository.persist_pdm_projection(
            tenant_id, item["import"]["import_id"], projection,
            map_version=APPROVED_MAP_VERSION,
            crosswalk_version=SIMILARITY_CROSSWALK_VERSION,
        )
        aliases.append((request_id, 0))

    aliases = sorted(aliases)
    selection = repository.set_active_import_selection(tenant_id, aliases)
    # Test-only deterministic memberships spread exact approved synthetic spans
    # across geometry slots to exercise API read cardinality; this is not an M2
    # semantic mapping claim.
    snapshot_id = f"e110-synthetic-count-snapshot-{cell_count}-{uuid4()}"
    cells = tuple(CellState(
        slot_id=slot.production_id,
        coordinates=slot.coordinates,
        frequency=1.0,
        brightness=0.75,
        observation_count=1,
        observation_ids=(membership.observation_id,),
        selection_version=f"eidos-m6-sql-count:{cell_count}",
        snapshot_id=snapshot_id,
        map_version=APPROVED_MAP_VERSION,
        crosswalk_version=SIMILARITY_CROSSWALK_VERSION,
        formula_version=SEMANTIC_FORMULA_VERSION,
        geometry_version=APPROVED_GEOMETRY_VERSION,
        evidence_ids=(next(
            item.evidence_id for item in observations
            if item.observation_id == membership.observation_id
        ),),
    ) for slot, membership in zip(
        (slot for alias_index in range(12)
         for slot in (slots[alias_index:alias_index + 1] if cell_count == 12
                      else slots[alias_index * 10:(alias_index + 1) * 10])),
        memberships,
    ))
    snapshot = Snapshot(
        snapshot_id=snapshot_id,
        selection_version=f"eidos-m6-sql-count:{cell_count}",
        map_version=APPROVED_MAP_VERSION,
        crosswalk_version=SIMILARITY_CROSSWALK_VERSION,
        formula_version=SEMANTIC_FORMULA_VERSION,
        geometry_version=APPROVED_GEOMETRY_VERSION,
        start_utc=datetime(2026, 1, 1, tzinfo=timezone.utc),
        end_utc=datetime(2026, 1, 2, tzinfo=timezone.utc),
        timezone_name="UTC",
        observation_rule_versions=tuple(sorted({item.observation_version for item in observations})),
        cell_states=cells,
        unassigned=(),
        unknown_time_observation_count=0,
    )
    active = repository.get_active_import_selection(tenant_id)
    expected = tuple((request_id, item_order, repository.get_request_import(
        tenant_id, request_id, item_order,
    )["import"]["import_id"]) for request_id, item_order in aliases)
    assert active is not None and active.aliases == expected
    stored = repository.persist_moonphase_snapshot(tenant_id, snapshot, aliases)
    return selection, stored.stored_snapshot_id, snapshot, tuple(aliases)


def test_guarded_current_and_journey_match_at_12_and_120_cells(monkeypatch):
    database_url = _guarded_database_url()
    monkeypatch.setenv("EIDOS_DATABASE_URL", database_url)
    monkeypatch.setenv("EIDOS_API_PRINCIPALS_JSON", json.dumps({TOKEN: TENANT}))
    monkeypatch.setenv("EIDOS_API_DEMO_SESSION_TOKEN", TOKEN)
    monkeypatch.setenv("EIDOS_API_DEMO_TENANT", TENANT)
    monkeypatch.setenv("EIDOS_SYNTHETIC_RIGHTS_MANIFEST", str(RIGHTS_PATH))
    monkeypatch.delenv("EIDOS_OWNER_LOCAL_RIGHTS_CONFIG", raising=False)
    module = importlib.reload(importlib.import_module("eidos.api.app"))

    with TestClient(module.create_app(), base_url="http://127.0.0.1",
                    client=("127.0.0.1", 48227)) as client:
        repository = client.app.state.repository
        opened = client.post("/v1/session", headers={"Origin": "http://127.0.0.1"})
        assert opened.status_code == 204
        counts = {}
        for cell_count in (12, 120):
            selection, _stored_id, snapshot, _aliases = _seed_multi_cell_snapshot(
                repository, TENANT, cell_count,
            )
            statements = []

            def count_statement(_connection, _cursor, statement, _parameters, _context, _executemany):
                statements.append(statement)

            event.listen(repository._engine, "before_cursor_execute", count_statement)
            try:
                selector = f"conversation_choice=1&selection_generation={selection.generation}"
                current = client.get("/v1/moonphase/current?" + selector)
                current_count = len(statements)
                statements.clear()
                journey = client.get("/v1/moonphase/journey?" + selector)
                journey_count = len(statements)
            finally:
                event.remove(repository._engine, "before_cursor_execute", count_statement)

            assert current.status_code == 200, current.text
            assert journey.status_code == 200, journey.text
            current_body = current.json()
            journey_body = journey.json()
            assert len(current_body["cell_states"]) == cell_count
            assert len(journey_body["frames"][-1]["cells"]) == cell_count
            assert tuple((cell["slot_id"], cell["brightness"]) for cell in current_body["cell_states"]) == tuple(
                (cell["slot_id"], cell["brightness"]) for cell in journey_body["frames"][-1]["cells"]
            )
            assert "evidence_id" not in current_body and "request_id" not in current_body
            assert "evidence_id" not in journey_body and "request_id" not in journey_body
            assert current_body["active_cell_count"] == len(snapshot.cell_states) == cell_count
            counts[cell_count] = (current_count, journey_count)

        # Whole-snapshot Journey shares one authorization/lineage batch across
        # all 12 aliases. The prior 575-query budget repeated that preflight.
        assert counts == {12: (120, 190), 120: (120, 190)}

        # Deleting one selected native alias invalidates this snapshot for both
        # API views; the rows above remain synthetic and are not returned again.
        deleted_request_id = _aliases[0][0]
        assert repository.delete_request_item(TENANT, deleted_request_id, 0) is True
        selector = f"conversation_choice=1&selection_generation={selection.generation}"
        deleted_current = client.get("/v1/moonphase/current?" + selector)
        deleted_journey = client.get("/v1/moonphase/journey?" + selector)
        assert deleted_current.status_code == 404
        assert deleted_journey.status_code == 404
        assert deleted_current.headers["cache-control"] == "no-store"
        assert deleted_journey.headers["cache-control"] == "no-store"
