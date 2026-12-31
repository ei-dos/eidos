from __future__ import annotations

import importlib
import json
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

from fastapi.testclient import TestClient
import pytest

from eidos.moonphase.domain import CellState, SEMANTIC_FORMULA_VERSION, Snapshot
from eidos.moonphase.geometry import APPROVED_GEOMETRY_VERSION, load_approved_geometry
from eidos.moonphase.expression_layout import read_expression_layout
from eidos.paths import ONTOLOGY_CATALOG_ROOT
from eidos.pdm.approved_bridge import APPROVED_MEANING_ID
from eidos.pdm.catalog_matching import MULTILINGUAL_SIMILARITY_CROSSWALK_VERSION
from eidos.pdm.meaning_catalog import APPROVED_MAP_VERSION, load_approved_catalog

ROOT = Path(__file__).resolve().parents[2]
RIGHTS_PATH = ROOT / "tests/storage/fixtures/native_span_rights_v2.json"
TENANT = "urban-expression-test-tenant"
TOKEN = "urban-expression-test-token-with-32-byte-length"
FOREIGN_TOKEN = "urban-expression-foreign-token-with-32-byte-length"
REQUEST_ID = "urban-expression-test-request"
IMPORT_ID = uuid4()
SNAPSHOT_ID = "urban-expression-test-snapshot"
SOURCE_ID = "chatgpt-native:native-api-conversation"
SOURCE_SHA = "a84a2ae90b0b02dfae9b57c7422242f40d34d37df5b6970b342cd4b6b0cde7bd"
SOURCE_LOCATOR = "tests/storage/fixtures/native_m1_music.json#/0"
START = datetime(2026, 1, 1, tzinfo=timezone.utc)
FIRST = datetime(2026, 1, 1, 12, tzinfo=timezone.utc)
SECOND = datetime(2026, 1, 2, 12, tzinfo=timezone.utc)


class ExpressionRepository:
    def __init__(self):
        geometry = load_approved_geometry(load_approved_catalog(ONTOLOGY_CATALOG_ROOT))
        coordinate = next(row.coordinates for row in geometry.slots
                          if row.production_id == APPROVED_MEANING_ID)
        self.revoked = False
        self.snapshot = Snapshot(
            snapshot_id=SNAPSHOT_ID,
            selection_version="urban-expression-selection-v1",
            map_version=APPROVED_MAP_VERSION,
            crosswalk_version=MULTILINGUAL_SIMILARITY_CROSSWALK_VERSION,
            formula_version=SEMANTIC_FORMULA_VERSION,
            geometry_version=APPROVED_GEOMETRY_VERSION,
            start_utc=START,
            end_utc=datetime(2026, 1, 3, tzinfo=timezone.utc),
            timezone_name="UTC",
            observation_rule_versions=("urban-expression-observation-v1",),
            cell_states=(CellState(
                slot_id=APPROVED_MEANING_ID,
                coordinates=coordinate,
                frequency=2.0,
                brightness=0.6,
                observation_count=2,
                observation_ids=("observation-one", "observation-two"),
                selection_version="urban-expression-selection-v1",
                snapshot_id=SNAPSHOT_ID,
                map_version=APPROVED_MAP_VERSION,
                crosswalk_version=MULTILINGUAL_SIMILARITY_CROSSWALK_VERSION,
                formula_version=SEMANTIC_FORMULA_VERSION,
                geometry_version=APPROVED_GEOMETRY_VERSION,
                evidence_ids=("evidence-one", "evidence-two"),
            ),),
            unassigned=(),
            unknown_time_observation_count=0,
        )
        self.rows = (
            {"observation_id": "observation-one", "evidence_id": "evidence-one",
             "source_time_state": "known", "source_time_utc": FIRST, "similarity": 0.4},
            {"observation_id": "observation-two", "evidence_id": "evidence-two",
             "source_time_state": "known", "source_time_utc": SECOND, "similarity": 0.8},
        )

    def get_active_import_selection(self, tenant_id):
        if tenant_id != TENANT or self.revoked:
            return None
        return SimpleNamespace(generation=7, aliases=((REQUEST_ID, 0, IMPORT_ID),))

    def get_request(self, tenant_id, request_id):
        if tenant_id != TENANT or request_id != REQUEST_ID or self.revoked:
            return None
        return {"items": [{
            "item_order": 0, "import_id": IMPORT_ID, "source_id": SOURCE_ID,
            "source_revision": "1", "source_sha256": SOURCE_SHA,
            "source_locator": SOURCE_LOCATOR, "item_status": "accepted",
        }]}

    def get_request_import(self, tenant_id, request_id, item_order):
        if tenant_id != TENANT or request_id != REQUEST_ID or item_order != 0 or self.revoked:
            return None
        return {
            "import": {"import_id": IMPORT_ID, "source_id": SOURCE_ID, "source_revision": "1"},
            "request_provenance": {"source_sha256": SOURCE_SHA, "source_locator": SOURCE_LOCATOR},
        }

    def find_current_moonphase_snapshot_id(self, *_args, **_kwargs):
        return None if self.revoked else SNAPSHOT_ID

    def get_moonphase_snapshot(self, tenant_id, stored_id, request_id, item_order):
        if tenant_id != TENANT or stored_id != SNAPSHOT_ID or self.revoked:
            return None
        return self.snapshot

    def get_snapshot_cell_evidence(self, tenant_id, stored_id, request_id, item_order, slot_id, **_kwargs):
        if (tenant_id != TENANT or stored_id != SNAPSHOT_ID or request_id != REQUEST_ID
                or item_order != 0 or slot_id != APPROVED_MEANING_ID or self.revoked):
            return None
        return [{
            "observation_id": row["observation_id"], "evidence_id": row["evidence_id"],
            "request_id": REQUEST_ID, "item_order": 0,
        } for row in self.rows]

    def get_snapshot_cells_evidence(
        self, tenant_id, stored_id, request_id, item_order, slot_ids, **kwargs,
    ):
        return {
            slot_id: self.get_snapshot_cell_evidence(
                tenant_id, stored_id, request_id, item_order, slot_id, **kwargs,
            ) for slot_id in slot_ids
        }

    def search_music_preference_evidence(self, tenant_id, request_id, item_order, **_kwargs):
        if tenant_id != TENANT or request_id != REQUEST_ID or item_order != 0 or self.revoked:
            return None
        return SimpleNamespace(evidence=[{"evidence_id": row["evidence_id"]} for row in self.rows])

    def get_snapshot_cell_lineage(self, tenant_id, _stored_id, _request_id, _order,
                                  _slot_id, evidence_id, *, observation_id=None):
        if tenant_id != TENANT or self.revoked:
            return None
        row = next((row for row in self.rows if row["evidence_id"] == evidence_id
                    and row["observation_id"] == observation_id), None)
        if row is None:
            return None
        return {
            "message": {"source_time_state": row["source_time_state"],
                        "source_time_utc": row["source_time_utc"]},
            "pdm": {"observation_id": observation_id,
                    "observation_time_state": row["source_time_state"],
                    "observation_time_utc": row["source_time_utc"],
                    "membership_weight": 1.0,
                    "cosine_similarity": row["similarity"]},
            "snapshot": {"active_selection_generation": 7, "snapshot_id": SNAPSHOT_ID,
                         "map_version": APPROVED_MAP_VERSION,
                         "crosswalk_version": MULTILINGUAL_SIMILARITY_CROSSWALK_VERSION,
                         "geometry_version": APPROVED_GEOMETRY_VERSION},
        }

    def get_snapshot_cell_lineages(self, tenant_id, stored_id, request_id, item_order, targets):
        return tuple(
            self.get_snapshot_cell_lineage(
                tenant_id, stored_id, request_id, item_order, target.slot_id,
                target.evidence_id, observation_id=target.observation_id,
            ) for target in targets
        )

    def get_snapshot_cell_lineages_for_aliases(self, tenant_id, stored_id, targets):
        return tuple(
            self.get_snapshot_cell_lineage(
                tenant_id, stored_id, request_id, item_order, target.slot_id,
                target.evidence_id, observation_id=target.observation_id,
            ) for request_id, item_order, target in targets
        )


@pytest.fixture
def expression_client(monkeypatch):
    monkeypatch.setenv("EIDOS_DATABASE_URL", "postgresql+psycopg://local:local@127.0.0.1:55447/eidos_m4_e109_test")
    monkeypatch.setenv("EIDOS_API_PRINCIPALS_JSON", json.dumps({
        TOKEN: TENANT, FOREIGN_TOKEN: "urban-expression-foreign-tenant",
    }))
    monkeypatch.setenv("EIDOS_API_DEMO_SESSION_TOKEN", TOKEN)
    monkeypatch.setenv("EIDOS_API_DEMO_TENANT", TENANT)
    monkeypatch.setenv("EIDOS_SYNTHETIC_RIGHTS_MANIFEST", str(RIGHTS_PATH))
    monkeypatch.delenv("EIDOS_OWNER_LOCAL_RIGHTS_CONFIG", raising=False)
    module = importlib.reload(importlib.import_module("eidos.api.app"))
    with TestClient(module.create_app(), base_url="http://127.0.0.1",
                    client=("127.0.0.1", 1234)) as client:
        repository = ExpressionRepository()
        client.app.state.repository = repository
        opened = client.post("/v1/session", headers={"Origin": "http://127.0.0.1"})
        assert opened.status_code == 204
        yield client, repository


def test_current_and_journey_use_distinct_evidence_ids_and_match_final_expression(expression_client):
    client, _repository = expression_client
    selector = "conversation_choice=1&selection_generation=7"
    current = client.get("/v1/moonphase/current?" + selector)
    assert current.status_code == 200, current.text
    current_expression = current.json()["expression"]
    assert current_expression["layout_version"] == read_expression_layout().version
    assert current_expression["current"] == [{
        "meaning_id": APPROVED_MEANING_ID,
        "active_count": 58,
        "brightness": 60,
        "evidence_count": 2,
    }]

    journey = client.get("/v1/moonphase/journey?" + selector)
    assert journey.status_code == 200, journey.text
    replay_expression = journey.json()["expression"]
    assert replay_expression["layout_version"] == current_expression["layout_version"]
    assert replay_expression["frames"][-1]["current"] == current_expression["current"]
    assert replay_expression["frames"][-1]["final"] is True
    assert not ({"request_id", "item_order", "import_id", "stored_snapshot_id",
                 "evidence_id", "observation_id"} & set(current.json()))


def test_current_and_journey_dispatch_evidence_and_lineage_through_bulk_reads(expression_client):
    client, repository = expression_client
    evidence_batches = []
    lineage_batches = []
    bulk_evidence = repository.get_snapshot_cells_evidence
    bulk_lineages = repository.get_snapshot_cell_lineages_for_aliases

    def count_evidence(*args, **kwargs):
        evidence_batches.append(len(args[4]))
        return bulk_evidence(*args, **kwargs)

    def count_lineages(*args, **kwargs):
        lineage_batches.append(len(args[2]))
        return bulk_lineages(*args, **kwargs)

    repository.get_snapshot_cells_evidence = count_evidence
    repository.get_snapshot_cell_lineages_for_aliases = count_lineages
    selector = "conversation_choice=1&selection_generation=7"
    current = client.get("/v1/moonphase/current?" + selector)
    journey = client.get("/v1/moonphase/journey?" + selector)

    assert current.status_code == journey.status_code == 200
    assert current.json()["expression"]["current"] == journey.json()["expression"]["frames"][-1]["current"]
    assert evidence_batches == [1, 1]
    assert lineage_batches == [2, 2]


def test_duplicate_evidence_ids_do_not_inflate_current_or_journey(expression_client, monkeypatch):
    client, repository = expression_client
    monkeypatch.setattr("eidos.api.moonphase_presenter.ordered_profiles", lambda _snapshot: ())
    original = repository.snapshot
    cell = original.cell_states[0]
    repository.snapshot = SimpleNamespace(**{
        name: getattr(original, name)
        for name in (
            "snapshot_id", "selection_version", "map_version", "crosswalk_version",
            "formula_version", "geometry_version", "start_utc", "end_utc",
            "timezone_name", "observation_rule_versions", "unassigned",
            "unknown_time_observation_count", "status", "active_cell_count",
        )
    }, cell_states=(SimpleNamespace(
        slot_id=cell.slot_id, coordinates=cell.coordinates, frequency=2.0, brightness=0.6,
        observation_count=3,
        observation_ids=("observation-one", "observation-three", "observation-two"),
        evidence_ids=("evidence-one", "evidence-one", "evidence-two"),
    ),))
    repository.rows = (
        {"observation_id": "observation-one", "evidence_id": "evidence-one",
         "source_time_state": "known", "source_time_utc": FIRST, "similarity": 0.4},
        {"observation_id": "observation-two", "evidence_id": "evidence-one",
         "source_time_state": "known", "source_time_utc": FIRST, "similarity": 0.4},
        {"observation_id": "observation-three", "evidence_id": "evidence-two",
         "source_time_state": "known", "source_time_utc": SECOND, "similarity": 0.8},
    )
    selector = "conversation_choice=1&selection_generation=7"

    current = client.get("/v1/moonphase/current?" + selector)
    journey = client.get("/v1/moonphase/journey?" + selector)

    assert current.status_code == journey.status_code == 200
    current_cells = current.json()["expression"]["current"]
    final_cells = journey.json()["expression"]["frames"][-1]["current"]
    assert current_cells == final_cells
    assert current_cells[0]["evidence_count"] == 2
    assert current_cells[0]["active_count"] == 58
    assert current_cells[0]["brightness"] == 60


def test_current_and_journey_fail_closed_for_foreign_and_withdrawn_selection(expression_client):
    client, repository = expression_client
    selector = "/v1/moonphase/current?conversation_choice=1&selection_generation=7"
    journey_path = "/v1/moonphase/journey?conversation_choice=1&selection_generation=7"
    client.cookies.clear()
    foreign = client.get(selector, headers={"Authorization": f"Bearer {FOREIGN_TOKEN}"})
    assert foreign.status_code == 403
    client.post("/v1/session", headers={"Origin": "http://127.0.0.1"})
    repository.revoked = True
    for path in (selector, journey_path):
        denied = client.get(path)
        assert denied.status_code == 404
        assert denied.headers["cache-control"] == "no-store"


def test_current_and_journey_fail_closed_when_lineage_is_tampered(expression_client):
    client, repository = expression_client
    original = repository.get_snapshot_cell_lineage

    def tampered(*args, **kwargs):
        result = original(*args, **kwargs)
        result["pdm"]["cosine_similarity"] = 1.2
        return result

    repository.get_snapshot_cell_lineage = tampered
    selector = "?conversation_choice=1&selection_generation=7"
    for path in ("/v1/moonphase/current", "/v1/moonphase/journey"):
        denied = client.get(path + selector)
        assert denied.status_code == 404
        assert denied.headers["cache-control"] == "no-store"


def test_whole_expression_fails_closed_when_cross_alias_bulk_read_is_unavailable(expression_client):
    client, repository = expression_client
    repository.get_snapshot_cell_lineages_for_aliases = None
    def forbidden(*_args, **_kwargs):
        raise AssertionError("whole snapshot must not fall back to per-alias reads")
    repository.get_snapshot_cell_lineages = forbidden
    query = "?conversation_choice=1&selection_generation=7"
    for route in ("/v1/moonphase/current", "/v1/moonphase/journey"):
        response = client.get(route+query)
        assert response.status_code == 404
        assert response.headers["cache-control"] == "no-store"
