from __future__ import annotations

import importlib
import json
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

from fastapi.testclient import TestClient
import pytest

from eidos.pdm.approved_bridge import BRIDGE_CROSSWALK_VERSION
from eidos.pdm.meaning_catalog import APPROVED_MAP_VERSION
from eidos.moonphase.geometry import APPROVED_GEOMETRY_VERSION

ROOT = Path(__file__).resolve().parents[2]
RIGHTS_PATH = ROOT / "tests/storage/fixtures/native_span_rights_v2.json"
TENANT = "journey-api-synthetic-tenant"
TOKEN = "journey-api-test-token-with-32-byte-length"
FOREIGN_TOKEN = "journey-api-foreign-token-with-32-byte-length"
REQUEST_ID = "journey-api-synthetic-request"
SOURCE_ID = "chatgpt-native:native-api-conversation"
SOURCE_SHA = "a84a2ae90b0b02dfae9b57c7422242f40d34d37df5b6970b342cd4b6b0cde7bd"
SOURCE_LOCATOR = "tests/storage/fixtures/native_m1_music.json#/0"
IMPORT_ID = uuid4()
SNAPSHOT_ID = "journey-api-snapshot"
EVIDENCE_ID = "journey-api-evidence"
SLOT_ID = "pdm:slot:fixture:preferences:music"
AT = datetime(2026, 1, 1, tzinfo=timezone.utc)


class JourneyRepository:
    def __init__(self) -> None:
        self.revoked = False
        self.snapshot = SimpleNamespace(
            snapshot_id="journey-api-content-snapshot",
            status="ready",
            map_version=APPROVED_MAP_VERSION,
            crosswalk_version=BRIDGE_CROSSWALK_VERSION,
            geometry_version=APPROVED_GEOMETRY_VERSION,
            start_utc=datetime(2026, 1, 1, tzinfo=timezone.utc),
            end_utc=datetime(2026, 1, 2, tzinfo=timezone.utc),
            unknown_time_observation_count=0,
            cell_states=(SimpleNamespace(
                slot_id=SLOT_ID, evidence_ids=(EVIDENCE_ID,), brightness=0.5,
            ),),
        )

    def get_active_import_selection(self, tenant_id):
        if tenant_id != TENANT:
            return None
        return SimpleNamespace(generation=1, aliases=((REQUEST_ID, 0, IMPORT_ID),))

    def get_request(self, tenant_id, request_id):
        if tenant_id != TENANT or request_id != REQUEST_ID:
            return None
        return {"items": [{
            "item_order": 0, "import_id": IMPORT_ID,
            "source_id": SOURCE_ID, "source_revision": "1",
            "source_sha256": SOURCE_SHA, "source_locator": SOURCE_LOCATOR,
            "item_status": "accepted",
        }]}

    def get_request_import(self, tenant_id, request_id, item_order):
        if tenant_id != TENANT or request_id != REQUEST_ID or item_order != 0:
            return None
        return {
            "import": {"import_id": IMPORT_ID},
            "request_provenance": {"source_sha256": SOURCE_SHA, "source_locator": SOURCE_LOCATOR},
        }

    def find_current_moonphase_snapshot_id(self, *_args, **_kwargs):
        return SNAPSHOT_ID

    def get_moonphase_snapshot(self, tenant_id, stored_id, request_id, item_order):
        if tenant_id != TENANT or self.revoked or stored_id != SNAPSHOT_ID:
            return None
        return self.snapshot

    def get_snapshot_cell_evidence(self, tenant_id, stored_id, request_id, item_order, slot_id, **_kwargs):
        if tenant_id != TENANT or self.revoked or stored_id != SNAPSHOT_ID or slot_id != SLOT_ID:
            return None
        return [{"observation_id": "journey-api-observation", "evidence_id": EVIDENCE_ID,
                 "request_id": REQUEST_ID, "item_order": 0}]

    def get_snapshot_cells_evidence(
        self, tenant_id, stored_id, request_id, item_order, slot_ids, **kwargs,
    ):
        return {
            slot_id: self.get_snapshot_cell_evidence(
                tenant_id, stored_id, request_id, item_order, slot_id, **kwargs,
            ) for slot_id in slot_ids
        }

    def get_snapshot_cell_lineage(self, tenant_id, *_args, observation_id=None):
        if tenant_id != TENANT or self.revoked:
            return None
        return {
            "message": {"source_time_state": "known", "source_time_utc": AT},
            "pdm": {
                "observation_id": observation_id or "journey-api-observation",
                "observation_time_state": "known", "observation_time_utc": AT,
                "membership_weight": 1.0, "cosine_similarity": None,
            },
            "snapshot": {
                "active_selection_generation": 1,
                "snapshot_id": self.snapshot.snapshot_id,
                "map_version": APPROVED_MAP_VERSION,
                "crosswalk_version": BRIDGE_CROSSWALK_VERSION,
                "geometry_version": APPROVED_GEOMETRY_VERSION,
            },
        }

    def get_snapshot_cell_lineages(self, tenant_id, stored_id, request_id, item_order, targets):
        return tuple(
            self.get_snapshot_cell_lineage(
                tenant_id, stored_id, request_id, item_order, target.slot_id,
                target.evidence_id, observation_id=target.observation_id,
            ) for target in targets
        )


def test_journey_unknown_time_is_no_data_and_inconsistent_lineage_fails_closed(journey_client):
    client, repository = journey_client
    path = "/v1/moonphase/journey?conversation_choice=1&selection_generation=1"
    repository.snapshot.cell_states = ()
    repository.snapshot.unknown_time_observation_count = 1
    no_data = client.get(path)
    assert no_data.status_code == 200
    assert no_data.json()["status"] == "no_data"
    assert no_data.json()["frames"] == []
    assert no_data.json()["unknown_time_observation_count"] == 1

    repository.snapshot.cell_states = (SimpleNamespace(slot_id=SLOT_ID, evidence_ids=(EVIDENCE_ID,)),)
    lineage = repository.get_snapshot_cell_lineage

    def mismatched_lineage(tenant_id, *args, **kwargs):
        result = lineage(tenant_id, *args, **kwargs)
        result["pdm"]["observation_time_utc"] = datetime(2026, 1, 1, 12, tzinfo=timezone.utc)
        return result

    repository.get_snapshot_cell_lineage = mismatched_lineage
    tampered = client.get(path)
    assert tampered.status_code == 404
    assert tampered.headers["cache-control"] == "no-store"


def test_journey_preserves_distinct_observations_with_duplicate_evidence_ids(journey_client):
    client, repository = journey_client
    repository.snapshot.cell_states = (SimpleNamespace(
        slot_id=SLOT_ID, evidence_ids=(EVIDENCE_ID, EVIDENCE_ID), brightness=0.6667,
    ),)
    duplicate_rows = (
        {"observation_id": "observation-one", "evidence_id": EVIDENCE_ID,
         "request_id": REQUEST_ID, "item_order": 0},
        {"observation_id": "observation-two", "evidence_id": EVIDENCE_ID,
         "request_id": REQUEST_ID, "item_order": 0},
    )
    repository.get_snapshot_cell_evidence = lambda *_args, **_kwargs: list(duplicate_rows)
    original_lineage = repository.get_snapshot_cell_lineage

    def lineage_for_observation(tenant_id, *args, observation_id=None):
        lineage = original_lineage(tenant_id, *args)
        lineage["pdm"]["observation_id"] = observation_id
        return lineage

    repository.get_snapshot_cell_lineage = lineage_for_observation
    response = client.get("/v1/moonphase/journey?conversation_choice=1&selection_generation=1")

    assert response.status_code == 200, response.text
    body = response.json()
    assert len(body["frames"]) == 1
    assert body["frames"][-1]["active_cell_count"] == 1
    assert body["frames"][-1]["cells"] == [{"slot_id": SLOT_ID, "brightness": 0.6667}]
    assert body["frames"][-1]["cells"][0]["brightness"] == repository.snapshot.cell_states[0].brightness


def test_journey_accepts_legacy_snapshot_with_rights_fenced_observation_lineage(journey_client):
    client, repository = journey_client
    repository.snapshot.cell_states = (SimpleNamespace(
        slot_id=SLOT_ID, evidence_ids=(), brightness=0.5,
    ),)

    response = client.get("/v1/moonphase/journey?conversation_choice=1&selection_generation=1")

    assert response.status_code == 200, response.text
    assert response.json()["frames"][-1]["cells"] == [{"slot_id": SLOT_ID, "brightness": 0.5}]

    repository.revoked = True
    revoked = client.get("/v1/moonphase/journey?conversation_choice=1&selection_generation=1")
    assert revoked.status_code == 404
    assert revoked.headers["cache-control"] == "no-store"


@pytest.fixture
def journey_client(monkeypatch):
    monkeypatch.setenv("EIDOS_DATABASE_URL", "postgresql+psycopg://local:local@127.0.0.1:55439/eidos_m1_test")
    monkeypatch.setenv("EIDOS_API_PRINCIPALS_JSON", json.dumps({
        TOKEN: TENANT, FOREIGN_TOKEN: "journey-api-foreign-tenant",
    }))
    monkeypatch.setenv("EIDOS_API_DEMO_SESSION_TOKEN", TOKEN)
    monkeypatch.setenv("EIDOS_API_DEMO_TENANT", TENANT)
    monkeypatch.setenv("EIDOS_SYNTHETIC_RIGHTS_MANIFEST", str(RIGHTS_PATH))
    monkeypatch.delenv("EIDOS_OWNER_LOCAL_RIGHTS_CONFIG", raising=False)
    module = importlib.reload(importlib.import_module("eidos.api.app"))
    with TestClient(module.create_app(), base_url="http://127.0.0.1", client=("127.0.0.1", 1234)) as client:
        repository = JourneyRepository()
        client.app.state.repository = repository
        response = client.post("/v1/session", headers={"Origin": "http://127.0.0.1"})
        assert response.status_code == 204
        yield client, repository


def test_authenticated_journey_uses_current_lineage_and_fails_closed_after_revocation(journey_client):
    client, repository = journey_client
    path = "/v1/moonphase/journey?conversation_choice=1&selection_generation=1"
    response = client.get(path)
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["status"] == "ready"
    assert body["frames"] == [{
        "source_time_utc": "2026-01-01T00:00:00Z",
        "active_cell_count": 1,
        "cells": [{"slot_id": SLOT_ID, "brightness": 0.5}],
    }]
    assert not ({"request_id", "item_order", "import_id", "stored_snapshot_id", "evidence_id"} & set(body))

    client.cookies.clear()
    unauthenticated = client.get(path)
    assert unauthenticated.status_code == 401
    foreign = client.get(path, headers={"Authorization": f"Bearer {FOREIGN_TOKEN}"})
    assert foreign.status_code == 403
    session = client.post("/v1/session", headers={"Origin": "http://127.0.0.1"})
    assert session.status_code == 204
    repository.revoked = True
    withdrawn = client.get(path)
    assert withdrawn.status_code == 404
    assert withdrawn.headers["cache-control"] == "no-store"


def test_journey_uses_bounded_bulk_lineage_reads(journey_client):
    client, repository = journey_client
    evidence_calls = []
    lineage_calls = []
    scalar_evidence_calls = []
    scalar_lineage_calls = []
    original_evidence = repository.get_snapshot_cell_evidence
    original_lineage = repository.get_snapshot_cell_lineage

    def bulk_evidence(tenant_id, snapshot_id, request_id, item_order, slots, **kwargs):
        evidence_calls.append((len(slots), kwargs))
        return {
            slot: original_evidence(tenant_id, snapshot_id, request_id, item_order, slot, **kwargs)
            for slot in slots
        }

    def bulk_lineage(tenant_id, snapshot_id, request_id, item_order, targets):
        lineage_calls.append(len(targets))
        return tuple(
            original_lineage(
                tenant_id, snapshot_id, request_id, item_order, target.slot_id,
                target.evidence_id, observation_id=target.observation_id,
            )
            for target in targets
        )

    def counted_evidence(*args, **kwargs):
        scalar_evidence_calls.append(args[4])
        return original_evidence(*args, **kwargs)

    def counted_lineage(*args, **kwargs):
        scalar_lineage_calls.append(args)
        return original_lineage(*args, **kwargs)

    repository.get_snapshot_cells_evidence = bulk_evidence
    repository.get_snapshot_cell_lineages = bulk_lineage
    repository.get_snapshot_cell_evidence = counted_evidence
    repository.get_snapshot_cell_lineage = counted_lineage

    journey = client.get("/v1/moonphase/journey?conversation_choice=1&selection_generation=1")

    assert journey.status_code == 200, journey.text
    assert journey.json()["frames"][-1]["cells"][0]["slot_id"] == SLOT_ID
    assert EVIDENCE_ID not in journey.text
    assert evidence_calls == [(1, {}), (1, {})]
    assert lineage_calls == [1]
    assert scalar_evidence_calls == []
    assert scalar_lineage_calls == []


def test_current_and_journey_do_not_fallback_to_scalar_snapshot_reads(journey_client):
    client, repository = journey_client
    scalar_evidence_calls = []
    scalar_lineage_calls = []
    original_evidence = repository.get_snapshot_cell_evidence
    original_lineage = repository.get_snapshot_cell_lineage

    def counted_evidence(*args, **kwargs):
        scalar_evidence_calls.append(args)
        return original_evidence(*args, **kwargs)

    def counted_lineage(*args, **kwargs):
        scalar_lineage_calls.append(args)
        return original_lineage(*args, **kwargs)

    repository.get_snapshot_cells_evidence = None
    repository.get_snapshot_cell_lineages = None
    repository.get_snapshot_cell_evidence = counted_evidence
    repository.get_snapshot_cell_lineage = counted_lineage

    current = client.get("/v1/moonphase/current?conversation_choice=1&selection_generation=1")
    journey = client.get("/v1/moonphase/journey?conversation_choice=1&selection_generation=1")

    assert scalar_evidence_calls == []
    assert current.status_code == 404
    assert journey.status_code == 404
    assert current.headers["cache-control"] == "no-store"
    assert journey.headers["cache-control"] == "no-store"

    repository.get_snapshot_cells_evidence = lambda *_args, **_kwargs: {
        SLOT_ID: [{
            "observation_id": "journey-api-observation", "evidence_id": EVIDENCE_ID,
            "request_id": REQUEST_ID, "item_order": 0,
        }],
    }
    journey_without_bulk_lineage = client.get(
        "/v1/moonphase/journey?conversation_choice=1&selection_generation=1",
    )
    assert scalar_evidence_calls == []
    assert scalar_lineage_calls == []
    assert journey_without_bulk_lineage.status_code == 404
    assert journey_without_bulk_lineage.headers["cache-control"] == "no-store"
