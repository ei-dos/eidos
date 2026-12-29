from __future__ import annotations

import json
from datetime import datetime, timezone
from hashlib import sha256
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

from fastapi import FastAPI
from fastapi.testclient import TestClient

from eidos.api.auth import Principal, current_principal
from eidos.api.dependencies import _repository
from eidos.api.routes.search import register_search_routes
from eidos.hlm.embedding import EMBEDDING_VERSION


def test_visible_fusion_api_wires_one_query_embedding_and_read_only_index():
    request_id = "private-storage-request-id"
    import_id = uuid4()
    rights_path = Path(__file__).resolve().parents[1] / "storage/fixtures/native_span_rights_v2.json"
    rights_bytes = rights_path.read_bytes()
    source = next(
        item for item in json.loads(rights_bytes)["sources"]
        if item["path"].endswith("native_m1_music.json")
    )
    source_sha256 = source["sha256"]
    source_id = "chatgpt-native:synthetic-e93"
    source_revision = "synthetic-e93-v1"
    source_locator = source["path"] + "#/conversations/0"
    exact_text = "synthetic selected evidence"
    text_sha256 = sha256(exact_text.encode("utf-8")).hexdigest()
    item = {
        "item_order": 0,
        "import_id": import_id,
        "item_status": "accepted",
        "source_id": source_id,
        "source_revision": source_revision,
        "source_sha256": source_sha256,
        "source_locator": source_locator,
    }
    start_utc = datetime(2026, 1, 1, tzinfo=timezone.utc)
    end_utc = datetime(2026, 1, 2, tzinfo=timezone.utc)
    calls: dict[str, object] = {}

    class LocalQueryEmbedder:
        def embed(self, text: str):
            calls["query_text"] = text
            calls["embedding_calls"] = calls.get("embedding_calls", 0) + 1
            return (1 / 32,) * 1024

    class SyntheticRepository:
        def get_active_import_selection(self, _tenant_id):
            return SimpleNamespace(generation=7, aliases=((request_id, 0, import_id),))

        def get_request_import(self, _tenant_id, _request_id, _item_order):
            return {
                "import": {
                    "import_id": import_id,
                    "source_id": source_id,
                    "source_revision": source_revision,
                },
                "request_provenance": {
                    "source_sha256": source_sha256,
                    "source_locator": source_locator,
                },
            }

        def get_request(self, _tenant_id, _request_id):
            return {"items": [item]}

        def native_span_source_withdrawn(self, tenant_id, digest):
            assert tenant_id == "synthetic-e93-tenant" and digest == source_sha256
            calls["rights_checks"] = calls.get("rights_checks", 0) + 1
            return False
        def current_owner_local_selection_read_allowed(self, *_args, **_kwargs):
            return True

        def index_evidence_span(self, *_args, **_kwargs):
            calls["index_writes"] = calls.get("index_writes", []) + [("write",)]

        def get_request_evidence(self, _tenant_id, _request_id, _item_order):
            calls["get_request_evidence_calls"] = calls.get("get_request_evidence_calls", 0) + 1
            return [{
                "evidence_id": "private-evidence-id",
                "source_role": "user",
                "exact_text": "synthetic selected evidence",
            }]

        def search_keyword_vector_fusion(self, *_args, **kwargs):
            calls.update(kwargs)
            match = SimpleNamespace(
                slot_id=None,
                evidence_id="private-evidence-id",
                source_message_id="private-message-id",
                exact_text="synthetic selected evidence",
                start_offset=0,
                end_offset=27,
                direct_match=False,
                similarity=0.72,
                brightness=72,
            )
            return SimpleNamespace(decision="candidate", matches=(match,))

    app = FastAPI()
    app.state.synthetic_rights_manifest = rights_bytes
    app.state.qwen_embedder = LocalQueryEmbedder()
    session_id = "synthetic-e93-session"
    app.state.demo_sessions = {
        session_id: (Principal("synthetic-e93-tenant", synthetic_demo=True), float("inf")),
    }
    app.state.principals = {}
    app.dependency_overrides[_repository] = lambda: SyntheticRepository()
    register_search_routes(app, "unused-personal-version")

    with TestClient(
        app, base_url="http://127.0.0.1", client=("127.0.0.1", 48123),
    ) as client:
        unauthorized = client.post("/v1/evidence/search", json={
            "conversation_choice": 1,
            "selection_generation": 7,
            "query_text": "songs are pleasant",
        })
        client.cookies.set("eidos_demo_session", session_id)
        response = client.post("/v1/evidence/search", json={
            "conversation_choice": 1,
            "selection_generation": 7,
            "query_text": "songs are pleasant",
            "start_utc": start_utc.isoformat(),
            "end_utc": end_utc.isoformat(),
        })

    assert unauthorized.status_code == 401
    assert response.status_code == 200, response.text
    assert response.json()["decision"] == "candidate"
    assert calls["query_text"] == "songs are pleasant"
    assert calls.get("index_writes", []) == []
    assert calls["embedding_calls"] == 1
    assert calls["rights_checks"] == 2
    assert calls.get("get_request_evidence_calls", 0) == 0
    assert len(calls["query_vector"]) == 1024
    assert calls["embedding_version"] == EMBEDDING_VERSION
    assert calls["start_utc"] == start_utc and calls["end_utc"] == end_utc
    serialized = response.text
    assert request_id not in serialized and str(import_id) not in serialized



def test_frozen_span_manifest_binds_exact_locator_not_just_digest():
    from eidos.storage.repositories.common import native_span_source_allowed
    raw = (Path(__file__).resolve().parents[1] / "storage/fixtures/native_span_rights_v2.json").read_bytes()
    entry = json.loads(raw)["sources"][0]
    assert native_span_source_allowed(raw, "query", entry["sha256"], source_locator=entry["path"]+"#/0")
    assert not native_span_source_allowed(raw, "query", entry["sha256"], source_locator="other.json#/0")
