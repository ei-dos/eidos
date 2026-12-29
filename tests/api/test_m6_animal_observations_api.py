from __future__ import annotations

import hashlib
import json
import secrets
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import urlencode

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import text

pytest_plugins = ["test_project_api"]

from test_project_api import (  # noqa: E402
    _TENANT_A,
    _current_fixture,
    _demo_json,
    _demo_cookie,
    _get,
    _post,
)
from eidos.api.auth import Principal  # noqa: E402
from eidos.api.dependencies import _repository  # noqa: E402
from eidos.api.routes.moonphase import register_moonphase_routes  # noqa: E402
from eidos.api.routes.session import register_session_routes  # noqa: E402
from eidos.moonphase.domain import CellState, SEMANTIC_FORMULA_VERSION, Snapshot  # noqa: E402
from eidos.moonphase.geometry import APPROVED_GEOMETRY_VERSION, load_approved_geometry  # noqa: E402
from eidos.paths import ONTOLOGY_CATALOG_ROOT  # noqa: E402
from eidos.pdm.approved_bridge import APPROVED_MEANING_ID  # noqa: E402
from eidos.pdm.catalog_matching import SIMILARITY_CROSSWALK_VERSION  # noqa: E402
from eidos.pdm.meaning_catalog import APPROVED_MAP_VERSION, EXPECTED_AXES, load_approved_catalog  # noqa: E402
from e92_source import authored_control_export  # noqa: E402


def test_current_observation_contract_uses_demo_auth_and_stored_aggregate_only():
    rights_path = Path(__file__).resolve().parents[1] / "storage/fixtures/native_span_rights_v2.json"
    rights_bytes = rights_path.read_bytes()
    manifest = json.loads(rights_bytes)
    source = next(item for item in manifest["sources"] if item["path"].endswith("native_m1_music.json"))
    source_id = "chatgpt-native:approved-synthetic-observation"
    source_revision = "1"
    source_locator = source["path"] + "#/conversations/0"
    request_id = "synthetic-observation-request"
    import_id = "synthetic-observation-import"
    item = {
        "item_order": 0,
        "import_id": import_id,
        "item_status": "accepted",
        "source_id": source_id,
        "source_revision": source_revision,
        "source_sha256": source["sha256"],
        "source_locator": source_locator,
    }
    stored = {
        "import": {"import_id": import_id, "source_id": source_id, "source_revision": source_revision},
        "request_provenance": {"source_sha256": source["sha256"], "source_locator": source_locator},
    }
    geometry = load_approved_geometry(load_approved_catalog(ONTOLOGY_CATALOG_ROOT))
    slot = next(slot for slot in geometry.slots if slot.production_id == APPROVED_MEANING_ID)
    cell = CellState(
        slot_id=slot.production_id,
        coordinates=slot.coordinates,
        frequency=1.0,
        brightness=0.5,
        observation_count=1,
        observation_ids=("internal-observation-id",),
        selection_version="selection:test-v1",
        snapshot_id="content-snapshot:test-v1",
        map_version=APPROVED_MAP_VERSION,
        crosswalk_version=SIMILARITY_CROSSWALK_VERSION,
        formula_version=SEMANTIC_FORMULA_VERSION,
        geometry_version=APPROVED_GEOMETRY_VERSION,
        evidence_ids=("internal-evidence-id",),
    )
    snapshot = Snapshot(
        snapshot_id="content-snapshot:test-v1",
        selection_version="selection:test-v1",
        map_version=APPROVED_MAP_VERSION,
        crosswalk_version=SIMILARITY_CROSSWALK_VERSION,
        formula_version=SEMANTIC_FORMULA_VERSION,
        geometry_version=APPROVED_GEOMETRY_VERSION,
        start_utc=datetime(2026, 1, 1, tzinfo=timezone.utc),
        end_utc=datetime(2026, 1, 3, tzinfo=timezone.utc),
        timezone_name="UTC",
        observation_rule_versions=(),
        cell_states=(cell,),
        unassigned=(),
        unknown_time_observation_count=0,
    )

    class Repository:
        def get_active_import_selection(self, _tenant):
            return SimpleNamespace(generation=3, aliases=((request_id, 0, import_id),))

        def get_request(self, _tenant, _request):
            return {"items": [item]}

        def get_request_import(self, _tenant, _request, _order):
            return stored

        def find_current_moonphase_snapshot_id(self, *_args, **_kwargs):
            return "opaque-stored-snapshot-id"

        def get_moonphase_snapshot(self, *_args):
            return snapshot

    app = FastAPI()
    token = secrets.token_urlsafe(32)
    tenant = "synthetic-observation-tenant"
    demo_principal = Principal(tenant_id=tenant, synthetic_demo=True)
    app.state.principals = {token: Principal(tenant_id=tenant)}
    app.state.demo_principal = demo_principal
    app.state.demo_sessions = {}
    app.state.owner_local_rights_config = None
    app.state.synthetic_rights_manifest = rights_bytes
    app.state.qwen_embedder = SimpleNamespace(embed=lambda _text: pytest.fail("default GET called embedding"))
    app.dependency_overrides[_repository] = lambda: Repository()
    register_session_routes(app, demo_principal)
    register_moonphase_routes(app, None, "synthetic-sha-v1")

    with TestClient(app, base_url="http://127.0.0.1:8765", client=("127.0.0.1", 54321)) as client:
        path = "/v1/moonphase/current?conversation_choice=1&selection_generation=3"
        assert client.get(path).status_code == 401
        bearer = client.get(path, headers={"Authorization": f"Bearer {token}"})
        assert bearer.status_code == 403
        session = client.post("/v1/session", headers={"Origin": "http://127.0.0.1:8765"})
        assert session.status_code == 204
        response = client.get(path)
        assert response.status_code == 200, response.text
        body = response.json()
        assert len(body["profiles"]) == 12
        assert {profile["axis_id"] for profile in body["profiles"]} == set(EXPECTED_AXES)
        active = [profile for profile in body["profiles"] if profile["status"] == "observed"]
        assert len(active) == 1 and active[0]["axis_id"] == "preferences"
        assert len(active[0]["cell_states"]) == 1
        assert not ("internal-observation-id" in response.text or "internal-evidence-id" in response.text
                    or "opaque-stored-snapshot-id" in response.text or source_id in response.text)
        app.state.synthetic_rights_manifest = b"revoked"
        revoked = client.get(path)
        assert revoked.status_code == 404


def test_current_animal_observations_are_authenticated_rights_bound_and_read_only(
    repo, api_server, monkeypatch,
):
    _, project, model = _current_fixture(repo, api_server, monkeypatch)
    projected_status, project_headers, _ = _post(
        api_server, project, api_server.token_a,
    )
    assert projected_status == 200 and project_headers["cache-control"] == "no-store"
    selection_generation = project["selection_generation"]
    path = "/v1/moonphase/current?" + urlencode({
        "conversation_choice": 1,
        "selection_generation": selection_generation,
    })

    with repo._engine.begin() as connection:
        connection.execute(text("SELECT set_config('eidos.tenant_id',:tenant,true)"), {"tenant": _TENANT_A})
        snapshots_before = connection.execute(text(
            "SELECT count(*) FROM eidos_moonphase_snapshots WHERE tenant_id=:tenant"
        ), {"tenant": _TENANT_A}).scalar_one()

    model_calls = 0
    original_embed = model.embed

    def count_model_call(value):
        nonlocal model_calls
        model_calls += 1
        return original_embed(value)

    monkeypatch.setattr(model, "embed", count_model_call)
    unauthenticated, unauthenticated_headers, _ = _demo_json(api_server, path, "")
    bearer, bearer_headers, _ = _get(api_server, path, api_server.token_a)
    assert unauthenticated == 401 and unauthenticated_headers["cache-control"] == "no-store"
    assert bearer == 403 and bearer_headers["cache-control"] == "no-store"

    demo_cookie = _demo_cookie(api_server)
    status, headers, body = _demo_json(api_server, path, demo_cookie)
    assert status == 200 and headers["cache-control"] == "no-store", body
    assert len(body["profiles"]) == 12
    assert {item["axis_id"] for item in body["profiles"]} == set(EXPECTED_AXES)
    assert sum(item["status"] == "observed" for item in body["profiles"]) == 1
    assert all(item["cell_states"] for item in body["profiles"] if item["status"] == "observed")
    assert all(not item["cell_states"] for item in body["profiles"] if item["status"] == "unobserved")
    assert not ({"request_id", "item_order", "stored_snapshot_id", "evidence_id", "exact_text"}
                & set(body))
    assert model_calls == 0

    with repo._engine.begin() as connection:
        connection.execute(text("SELECT set_config('eidos.tenant_id',:tenant,true)"), {"tenant": _TENANT_A})
        snapshots_after = connection.execute(text(
            "SELECT count(*) FROM eidos_moonphase_snapshots WHERE tenant_id=:tenant"
        ), {"tenant": _TENANT_A}).scalar_one()
    assert snapshots_after == snapshots_before

    source_bytes, rights_manifest = authored_control_export()
    source_sha256 = hashlib.sha256(source_bytes).hexdigest()
    try:
        assert repo.withdraw_native_span_rights(
            _TENANT_A, source_sha256, rights_manifest_bytes=rights_manifest,
        )
        withdrawn, withdrawn_headers, _ = _demo_json(api_server, path, demo_cookie)
        assert withdrawn == 404 and withdrawn_headers["cache-control"] == "no-store"
    finally:
        # This fixed E92 synthetic identity is reused by other focused API
        # tests, so remove only its tenant-scoped test tombstone after proof.
        with repo._engine.begin() as connection:
            connection.execute(text("SELECT set_config('eidos.tenant_id',:tenant,true)"), {"tenant": _TENANT_A})
            connection.execute(text(
                "DELETE FROM eidos_native_span_rights "
                "WHERE tenant_id=:tenant AND source_sha256=:source_sha256"
            ), {"tenant": _TENANT_A, "source_sha256": source_sha256})
