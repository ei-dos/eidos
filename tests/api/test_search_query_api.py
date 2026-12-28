from __future__ import annotations

from datetime import datetime, timezone
from types import SimpleNamespace
from uuid import uuid4

from fastapi import FastAPI
from fastapi.testclient import TestClient

from eidos.api.auth import Principal, current_principal
from eidos.api.dependencies import _repository
from eidos.api.routes.search import register_search_routes
from eidos.hlm.embedding import EMBEDDING_VERSION


def test_visible_fusion_api_wires_local_query_embedding_and_index():
    request_id = "private-storage-request-id"
    import_id = uuid4()
    source_sha256 = "a" * 64
    start_utc = datetime(2026, 1, 1, tzinfo=timezone.utc)
    end_utc = datetime(2026, 1, 2, tzinfo=timezone.utc)
    calls: dict[str, object] = {}

    class LocalQueryEmbedder:
        def embed(self, text: str):
            calls["query_text"] = text
            return (1 / 32,) * 1024

        def index_evidence(self, _repository, _tenant_id, _request_id, _item_order,
                           evidence_id, exact_text, *, rights_manifest_bytes):
            calls["indexed_evidence"] = (evidence_id, exact_text, rights_manifest_bytes)

    class SyntheticRepository:
        def get_active_import_selection(self, _tenant_id):
            return SimpleNamespace(generation=7, aliases=((request_id, 0, import_id),))

        def get_request_import(self, _tenant_id, _request_id, _item_order):
            return {
                "import": {
                    "import_id": import_id,
                    "source_id": "chatgpt-native:synthetic-e93",
                    "source_revision": "synthetic-e93-v1",
                },
                "request_provenance": {"source_sha256": source_sha256},
            }

        def get_request_evidence(self, _tenant_id, _request_id, _item_order):
            return [{
                "evidence_id": "private-evidence-id",
                "source_role": "user",
                "exact_text": "synthetic selected evidence",
            }]

        def search_keyword_vector_fusion(self, *_args, **kwargs):
            calls.update(kwargs)
            match = SimpleNamespace(
                slot_id=None,
                exact_text="synthetic selected evidence",
                start_offset=0,
                end_offset=27,
                direct_match=False,
                similarity=0.72,
                brightness=72,
            )
            return SimpleNamespace(decision="candidate", matches=(match,))

    app = FastAPI()
    app.state.synthetic_rights_manifest = b"approved local synthetic manifest"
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
    assert response.status_code == 200
    assert response.json()["decision"] == "candidate"
    assert calls["query_text"] == "songs are pleasant"
    assert calls["indexed_evidence"] == (
        "private-evidence-id", "synthetic selected evidence", b"approved local synthetic manifest",
    )
    assert len(calls["query_vector"]) == 1024
    assert calls["embedding_version"] == EMBEDDING_VERSION
    assert calls["start_utc"] == start_utc and calls["end_utc"] == end_utc
    serialized = response.text
    assert request_id not in serialized and str(import_id) not in serialized

