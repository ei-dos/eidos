from __future__ import annotations

import json
from hashlib import sha256
import secrets
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import urlencode

from fastapi import FastAPI
from fastapi.testclient import TestClient

from eidos.api.auth import Principal
from eidos.application.animal_observation_detail import GeneratedAnimalDetail, GeneratedDetailClaim
from eidos.api.dependencies import _repository
from eidos.api.routes.moonphase import register_moonphase_routes
from eidos.api.routes.session import register_session_routes
from eidos.moonphase.domain import CellState, SEMANTIC_FORMULA_VERSION, Snapshot
from eidos.moonphase.geometry import APPROVED_GEOMETRY_VERSION, load_approved_geometry
from eidos.paths import ONTOLOGY_CATALOG_ROOT
from eidos.pdm.approved_bridge import APPROVED_MEANING_ID
from eidos.pdm.catalog_matching import SIMILARITY_CROSSWALK_VERSION
from eidos.pdm.meaning_catalog import APPROVED_MAP_VERSION, load_approved_catalog


def _detail_app(
    *,
    evidence: list[dict[str, object]] | None = None,
    configure_generator: bool = True,
    unknown_time_observation_count: int = 0,
    separate_evidence_cells: bool = False,
):
    rights_path = Path(__file__).resolve().parents[1] / "storage/fixtures/native_span_rights_v2.json"
    rights_bytes = rights_path.read_bytes()
    manifest = json.loads(rights_bytes)
    source = next(item for item in manifest["sources"] if item["path"].endswith("native_m1_music.json"))
    request_id, import_id = "detail-request", "detail-import"
    source_id, source_revision = "chatgpt-native:detail-fixture", "1"
    source_locator = source["path"] + "#/conversations/0"
    item = {
        "item_order": 0, "import_id": import_id, "item_status": "accepted",
        "source_id": source_id, "source_revision": source_revision,
        "source_sha256": source["sha256"], "source_locator": source_locator,
    }
    stored = {
        "import": {"import_id": import_id, "source_id": source_id, "source_revision": source_revision},
        "request_provenance": {"source_sha256": source["sha256"], "source_locator": source_locator},
    }
    cell_states = ()
    by_slot = {}
    if evidence:
        geometry = load_approved_geometry(load_approved_catalog(ONTOLOGY_CATALOG_ROOT))
        if separate_evidence_cells:
            slots=sorted((slot for slot in geometry.slots if "/preferences/" in slot.production_id),key=lambda slot:slot.production_id)
            grouped=zip(slots,([row] for row in evidence))
        else:
            slot = next(item for item in geometry.slots if item.production_id == APPROVED_MEANING_ID)
            grouped=[(slot,evidence)]
        states=[]
        for slot,rows in grouped:
            by_slot[slot.production_id]=rows
            evidence_ids=tuple(sorted(str(item["evidence_id"]) for item in rows))
            states.append(CellState(
                slot_id=slot.production_id, coordinates=slot.coordinates,
                frequency=1.0, brightness=0.5, observation_count=len(evidence_ids),
                observation_ids=tuple(f"detail-observation-{index}" for index in range(len(evidence_ids))),
                selection_version="detail-selection", snapshot_id="detail-snapshot",
                map_version=APPROVED_MAP_VERSION, crosswalk_version=SIMILARITY_CROSSWALK_VERSION,
                formula_version=SEMANTIC_FORMULA_VERSION, geometry_version=APPROVED_GEOMETRY_VERSION,
                evidence_ids=evidence_ids,
            ))
        cell_states=tuple(sorted(states,key=lambda cell:cell.slot_id))
    snapshot = Snapshot(
        snapshot_id="detail-snapshot", selection_version="detail-selection",
        map_version=APPROVED_MAP_VERSION, crosswalk_version=SIMILARITY_CROSSWALK_VERSION,
        formula_version=SEMANTIC_FORMULA_VERSION, geometry_version=APPROVED_GEOMETRY_VERSION,
        start_utc=datetime(2026, 1, 1, tzinfo=timezone.utc),
        end_utc=datetime(2026, 1, 3, tzinfo=timezone.utc), timezone_name="UTC",
        observation_rule_versions=(), cell_states=cell_states, unassigned=(),
        unknown_time_observation_count=unknown_time_observation_count,
    )

    evidence_reads=[]
    class Repository:
        def get_active_import_selection(self, _tenant):
            return SimpleNamespace(generation=7, aliases=((request_id, 0, import_id),))

        def get_request(self, _tenant, _request):
            return {"items": [item]}

        def get_request_import(self, _tenant, _request, _order):
            return stored

        def find_current_moonphase_snapshot_id(self, _tenant, _request, _order, _import, *, start_utc, end_utc, **_kwargs):
            if start_utc != snapshot.start_utc or end_utc != snapshot.end_utc:
                return None
            return "opaque-detail-snapshot"

        def get_moonphase_snapshot(self, *_args):
            return snapshot

        def get_snapshot_cell_evidence(self, _tenant, _snapshot, _request, _order, slot_id, **_kwargs):
            evidence_reads.append(slot_id)
            return by_slot.get(slot_id, [])

    class Generator:
        calls = 0

        def generate(self, request):
            self.calls += 1
            return GeneratedAnimalDetail((GeneratedDetailClaim(
                "Generated detail with a permitted citation.",
                tuple(item.evidence_id for item in request.evidence[:1]),
            ),))

    app = FastAPI()
    app.state.evidence_reads=evidence_reads
    tenant, token = "synthetic-detail-tenant", secrets.token_urlsafe(32)
    demo_principal = Principal(tenant_id=tenant, synthetic_demo=True)
    app.state.principals = {token: Principal(tenant_id=tenant)}
    app.state.demo_principal = demo_principal
    app.state.demo_sessions = {}
    app.state.synthetic_rights_manifest = rights_bytes
    app.state.owner_local_rights_config = None
    if configure_generator:
        app.state.animal_detail_generator = Generator()
    app.dependency_overrides[_repository] = lambda: Repository()
    register_session_routes(app, demo_principal)
    register_moonphase_routes(app, None, "synthetic-sha-v1")
    return app, token


def test_animal_detail_red_auth_period_and_insufficient_evidence():
    app, token = _detail_app()
    start_utc, end_utc = "2026-01-01T00:00:00Z", "2026-01-03T00:00:00Z"
    path = "/v1/moonphase/current/animals/preferences/detail?" + urlencode({
        "conversation_choice": 1, "selection_generation": 7,
        "start_utc": start_utc, "end_utc": end_utc,
    })
    with TestClient(app, base_url="http://127.0.0.1:8765", client=("127.0.0.1", 54321)) as client:
        assert client.get(path).status_code == 401
        assert client.get(path, headers={"Authorization": f"Bearer {token}"}).status_code == 403
        session = client.post("/v1/session", headers={"Origin": "http://127.0.0.1:8765"})
        assert session.status_code == 204
        detail = client.get(path)
        assert detail.status_code == 200, detail.text
        body = detail.json()
        assert body["status"] == "insufficient_evidence"
        assert body["evidence"] == []
        assert body["period"] == {"start_utc": start_utc, "end_utc": end_utc}
        assert app.state.animal_detail_generator.calls == 0
        wrong_period = "/v1/moonphase/current/animals/preferences/detail?" + urlencode({
            "conversation_choice": 1,
            "selection_generation": 7,
            "start_utc": "2026-01-02T00:00:00Z",
            "end_utc": end_utc,
        })
        assert client.get(wrong_period).status_code == 404
        app.state.synthetic_rights_manifest = b"withdrawn"
        assert client.get(path).status_code == 404


def test_animal_detail_makes_one_explicit_attempt_and_returns_only_cited_ids():
    evidence_id = "native-evidence:synthetic-detail-span"
    exact_text = "I prefer a calmer listening environment."
    evidence = [{
        "evidence_id": evidence_id,
        "source_role": "user",
        "exact_text": exact_text,
        "text_sha256": sha256(exact_text.encode("utf-8")).hexdigest(),
    }]
    app, _ = _detail_app(evidence=evidence, unknown_time_observation_count=1)
    with TestClient(app, base_url="http://127.0.0.1:8765", client=("127.0.0.1", 54321)) as client:
        assert client.post("/v1/session", headers={"Origin": "http://127.0.0.1:8765"}).status_code == 204
        path = "/v1/moonphase/current/animals/preferences/detail?" + urlencode({
            "conversation_choice": 1,
            "selection_generation": 7,
            "start_utc": "2026-01-01T00:00:00Z",
            "end_utc": "2026-01-03T00:00:00Z",
        })
        response = client.get(path)
        assert response.status_code == 200, response.text
        body = response.json()
        assert body["status"] == "generated"
        assert body["claims"][0]["text"] == "Generated detail with a permitted citation."
        assert [item["evidence_id"] for item in body["claims"][0]["evidence"]] == [evidence_id]
        assert [item["evidence_id"] for item in body["evidence"]] == [evidence_id]
        assert body["uncertainty"] == "includes_unknown_time"
        assert exact_text not in response.text
        assert app.state.animal_detail_generator.calls == 1

        replay = client.get(path)
        assert replay.status_code == 200
        assert app.state.animal_detail_generator.calls == 1
        app.state.synthetic_rights_manifest = b"withdrawn"
        assert client.get(path).status_code == 404


def test_animal_detail_returns_cited_meaning_fallback_without_local_generator():
    exact_text = "I prefer a calmer listening environment."
    evidence = [{
        "evidence_id": "native-evidence:synthetic-detail-span",
        "source_role": "user",
        "exact_text": exact_text,
        "text_sha256": sha256(exact_text.encode("utf-8")).hexdigest(),
    }]
    app, _ = _detail_app(evidence=evidence, configure_generator=False)
    with TestClient(app, base_url="http://127.0.0.1:8765", client=("127.0.0.1", 54321)) as client:
        assert client.post("/v1/session", headers={"Origin": "http://127.0.0.1:8765"}).status_code == 204
        path = "/v1/moonphase/current/animals/preferences/detail?" + urlencode({
            "conversation_choice": 1,
            "selection_generation": 7,
            "start_utc": "2026-01-01T00:00:00Z",
            "end_utc": "2026-01-03T00:00:00Z",
        })
        response = client.get(path)
        assert response.status_code == 200, response.text
        body = response.json()
        assert body["status"] == "fallback"
        meaning = next(m for m in load_approved_catalog(ONTOLOGY_CATALOG_ROOT).meanings
                       if m.production_id == APPROVED_MEANING_ID)
        assert body["claims"] == [{"text": f"Observed meaning: {meaning.label}",
                                    "evidence": [{"evidence_id": evidence[0]["evidence_id"],
                                                  "source_role": "user"}]}]
        assert exact_text not in response.text
        app.state.synthetic_rights_manifest = b"withdrawn"
        assert client.get(path).status_code == 404


def test_detail_reads_only_five_representative_cells_then_revalidates_each_once():
    rows=[]
    for i in range(12):
        value=f"synthetic representative {i}"
        rows.append({"evidence_id":f"synthetic-evidence-{i:02d}","source_role":"user","exact_text":value,"text_sha256":sha256(value.encode()).hexdigest()})
    app,_=_detail_app(evidence=rows,separate_evidence_cells=True)
    path="/v1/moonphase/current/animals/preferences/detail?"+urlencode({"conversation_choice":1,"selection_generation":7,"start_utc":"2026-01-01T00:00:00Z","end_utc":"2026-01-03T00:00:00Z"})
    with TestClient(app,base_url="http://127.0.0.1:8765",client=("127.0.0.1",54321)) as client:
        assert client.post("/v1/session",headers={"Origin":"http://127.0.0.1:8765"}).status_code==204
        response=client.get(path)
        assert response.status_code==200,response.text
        assert len(response.json()["evidence"])==5
        assert len(app.state.evidence_reads)==10
        assert len(set(app.state.evidence_reads))==5
