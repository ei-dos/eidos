from __future__ import annotations

import json
import os
from datetime import datetime
from hashlib import sha256
from pathlib import Path
from types import SimpleNamespace
from uuid import UUID

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest

from eidos.api.auth import Principal
from eidos.api.dependencies import _repository
from eidos.api.routes import search as search_routes
from eidos.api.routes.search import register_search_routes
from eidos.application.owner_local_rights import OwnerLocalGrant
from eidos.hlm.embedding import LocalQwenEmbedding
from eidos.search import FusedSpanMatch, KeywordVectorFusionResult
from eidos.storage.pilot_identity import PilotPrincipal

_REQUEST_ID = f"eidos-v08-admin-{'a' * 32}"


def _pilot_search_app():
    rights_path = Path(__file__).resolve().parents[1] / "storage/fixtures/native_span_rights_v2.json"
    rights_bytes = rights_path.read_bytes()
    manifest = json.loads(rights_bytes)
    source = next(item for item in manifest["sources"] if item["path"].endswith("native_m1_music.json"))
    request_id, import_id = _REQUEST_ID, "pilot-search-import"
    source_id, source_revision = f"chatgpt-native:{request_id}:conversation", "1"
    source_locator = source["path"] + "#/0"
    exact_text = "I enjoy listening to music."
    evidence_id = "native-evidence:pilot-search-fixture"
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
    evidence = {
        "evidence_id": evidence_id,
        "source_role": "user",
        "exact_text": exact_text,
        "source_message_id": "pilot-search-message",
        "content_part_id": "pilot-search-part",
        "start_offset": 0,
        "end_offset": len(exact_text),
        "text_sha256": sha256(exact_text.encode("utf-8")).hexdigest(),
    }
    duplicate_request_id = f"{request_id}-item-0001"
    duplicate_import_id = "pilot-search-duplicate-import"
    foreign_request_id = f"{request_id}-item-0002"
    foreign_import_id = "pilot-search-foreign-import"
    deleted_request_id = f"{request_id}-item-0003"
    deleted_import_id = "pilot-search-deleted-import"
    duplicate_item = {**item, "import_id": duplicate_import_id}
    duplicate_stored = {
        "import": {"import_id": duplicate_import_id, "source_id": source_id,
                   "source_revision": source_revision},
        "request_provenance": {"source_sha256": source["sha256"], "source_locator": source_locator},
    }
    foreign_item = {
        **item,
        "import_id": foreign_import_id,
        "source_id": f"chatgpt-native:{request_id}:foreign-conversation",
        "source_sha256": "c" * 64,
        "source_locator": "foreign-export.json#/0",
    }
    foreign_stored = {
        "import": {"import_id": foreign_import_id, "source_id": foreign_item["source_id"],
                   "source_revision": source_revision},
        "request_provenance": {"source_sha256": "c" * 64, "source_locator": "foreign-export.json#/0"},
    }

    class Repository:
        def __init__(self):
            self.index_writes = 0
            self.search_calls = 0
            self.search_bounds = []
            self.query_vectors = []
            self.aliases = ((request_id, 0, import_id),)
            self.authorized_alias = (request_id, 0, import_id)
            self.duplicate_alias = (duplicate_request_id, 0, duplicate_import_id)
            self.foreign_alias = (foreign_request_id, 0, foreign_import_id)
            self.deleted_alias = (deleted_request_id, 0, deleted_import_id)

        def get_active_import_selection(self, _tenant):
            return SimpleNamespace(generation=7, aliases=self.aliases)

        def get_request(self, _tenant, request):
            if request == request_id:
                return {"items": [item]}
            if request == duplicate_request_id:
                return {"items": [duplicate_item]}
            if request == foreign_request_id:
                return {"items": [foreign_item]}
            return None

        def get_request_import(self, _tenant, request, _order):
            if request == duplicate_request_id:
                return duplicate_stored
            return foreign_stored if request == foreign_request_id else stored

        def current_owner_local_selection_read_allowed(self, _tenant, _request, _order, **_kwargs):
            return True

        def get_request_evidence(self, _tenant, _request, _order):
            return [evidence]

        def index_evidence_span(self, *_args, vector, **_kwargs):
            self.index_writes += 1
            vector()

        def search_keyword_vector_fusion(self, tenant_id, selected_request, item_order, **_kwargs):
            self.search_calls += 1
            self.search_bounds.append((_kwargs.get("start_utc"), _kwargs.get("end_utc")))
            self.query_vectors.append(_kwargs.get("query_vector"))
            return KeywordVectorFusionResult("direct", (FusedSpanMatch(
                tenant_id=tenant_id,
                request_id=selected_request,
                item_order=item_order,
                import_id=UUID(int=1),
                slot_id="pdm:slot:fixture:preferences:music",
                evidence_id=evidence_id,
                source_message_id="pilot-search-message",
                content_part_id="pilot-search-part",
                start_offset=0,
                end_offset=len(exact_text),
                text_sha256="a" * 64,
                exact_text=exact_text,
                direct_match=True,
                similarity=0.82,
                brightness=82,
                embedding_version="synthetic-qwen-v1",
            ),))

    repository = Repository()

    class PilotIdentityStore:
        def resolve_session(self, token):
            if token != "valid-pilot-session":
                return None
            return PilotPrincipal(
                session_id=UUID(int=2),
                tenant_id="synthetic-pilot-tenant",
                user_id="pilot-user",
                profile_id="approved-pilot-profile-v1",
                role="user",
            )

    class Embedder:
        def __init__(self):
            self.calls = 0

        def embed(self, _text):
            self.calls += 1
            return [1.0, 0.0]

    app = FastAPI()
    app.state.principals = {"personal-bearer-token-with-more-than-32-chars": Principal(
        tenant_id="synthetic-pilot-tenant",
    )}
    app.state.demo_sessions = {}
    app.state.pilot_identity_store = PilotIdentityStore()
    app.state.synthetic_rights_manifest = rights_bytes
    app.state.owner_local_rights_config = object()
    app.state.qwen_embedder = Embedder()
    app.dependency_overrides[_repository] = lambda: repository
    register_search_routes(app, "synthetic-qwen-v1")
    return app, repository


def test_pilot_hybrid_search_accepts_pilot_session_and_reuses_index_read_only(monkeypatch):
    rights_path = Path(__file__).resolve().parents[1] / "storage/fixtures/native_span_rights_v2.json"
    approved_sha = next(
        item["sha256"] for item in json.loads(rights_path.read_bytes())["sources"]
        if item["path"].endswith("native_m1_music.json")
    )
    approved_path = next(
        item["path"] for item in json.loads(rights_path.read_bytes())["sources"]
        if item["path"].endswith("native_m1_music.json")
    )

    grant = OwnerLocalGrant(
        manifest_sha256="b" * 64,
        tenant_id="synthetic-pilot-tenant",
        request_namespace=_REQUEST_ID,
        source_pairs=((approved_sha, approved_path),),
        operations=frozenset({"read"}),
    )
    monkeypatch.setattr(search_routes, "_owner_local_grant_provider", lambda _config: lambda: grant)
    app, repository = _pilot_search_app()
    body = {
        "conversation_choice": 1,
        "selection_generation": 7,
        "query_text": "I enjoy listening to music.",
    }
    with TestClient(app, base_url="http://127.0.0.1:8765", client=("127.0.0.1", 54321)) as client:
        assert client.post("/v1/evidence/search", json=body).status_code == 401
        personal = client.post(
            "/v1/evidence/search",
            json=body,
            headers={"Authorization": "Bearer personal-bearer-token-with-more-than-32-chars"},
        )
        assert personal.status_code == 403
        tenant_selector = client.post(
            "/v1/evidence/search",
            json={**body, "tenant_id": "foreign-tenant"},
            headers={
                "Cookie": "eidos_pilot_session=valid-pilot-session",
                "Origin": "http://127.0.0.1:8765",
            },
        )
        assert tenant_selector.status_code == 422
        pilot = client.post(
            "/v1/evidence/search",
            json=body,
            headers={
                "Cookie": "eidos_pilot_session=valid-pilot-session",
                "Origin": "http://127.0.0.1:8765",
            },
        )
        assert pilot.status_code == 200, pilot.text
        assert pilot.json()["decision"] == "direct"
        assert app.state.qwen_embedder.calls == 1
        assert repository.index_writes == 0
        assert repository.search_calls == 1


def test_pilot_search_defaults_to_authorized_records_and_rejects_foreign_or_deleted(monkeypatch):
    rights_path = Path(__file__).resolve().parents[1] / "storage/fixtures/native_span_rights_v2.json"
    manifest = json.loads(rights_path.read_bytes())
    source = next(item for item in manifest["sources"] if item["path"].endswith("native_m1_music.json"))
    grant = OwnerLocalGrant(
        manifest_sha256="b" * 64,
        tenant_id="synthetic-pilot-tenant",
        request_namespace=_REQUEST_ID,
        source_pairs=((source["sha256"], source["path"]),),
        operations=frozenset({"read"}),
    )
    monkeypatch.setattr(search_routes, "_owner_local_grant_provider", lambda _config: lambda: grant)
    app, repository = _pilot_search_app()
    repository.aliases = (
        repository.authorized_alias, repository.duplicate_alias,
        repository.foreign_alias, repository.deleted_alias,
    )
    headers = {
        "Cookie": "eidos_pilot_session=valid-pilot-session",
        "Origin": "http://127.0.0.1:8765",
    }
    with TestClient(app, base_url="http://127.0.0.1:8765", client=("127.0.0.1", 54321)) as client:
        foreign_origin = client.post(
            "/v1/evidence/search",
            headers={**headers, "Origin": "https://foreign.example"},
            json={"selection_generation": 7, "query_text": "music"},
        )
        assert foreign_origin.status_code == 403
        assert app.state.qwen_embedder.calls == 0
        default = client.post(
            "/v1/evidence/search",
            headers=headers,
            json={"selection_generation": 7, "query_text": "music",
                  "start_utc": "2026-01-01T00:00:00Z", "end_utc": "2026-01-03T00:00:00Z"},
        )
        assert default.status_code == 200, default.text
        assert default.json()["decision"] == "direct"
        assert len(default.json()["matches"]) == 1
        assert not any(value in default.text for value in (
            _REQUEST_ID, "pilot-search-import", "native-evidence:pilot-search-fixture",
        ))
        assert app.state.qwen_embedder.calls == 1
        assert repository.search_calls == 2
        assert repository.search_bounds == [
            (datetime.fromisoformat("2026-01-01T00:00:00+00:00"),
             datetime.fromisoformat("2026-01-03T00:00:00+00:00")),
            (datetime.fromisoformat("2026-01-01T00:00:00+00:00"),
             datetime.fromisoformat("2026-01-03T00:00:00+00:00")),
        ]

        foreign = client.post(
            "/v1/evidence/search",
            headers=headers,
            json={"conversation_choice": 3, "selection_generation": 7, "query_text": "music"},
        )
        deleted = client.post(
            "/v1/evidence/search",
            headers=headers,
            json={"conversation_choice": 4, "selection_generation": 7, "query_text": "music"},
        )
        stale = client.post(
            "/v1/evidence/search",
            headers=headers,
            json={"selection_generation": 8, "query_text": "music"},
        )
        assert foreign.status_code == deleted.status_code == stale.status_code == 404
        assert app.state.qwen_embedder.calls == 1

        monkeypatch.setattr(search_routes, "_owner_local_grant_provider", lambda _config: lambda: None)
        revoked = client.post(
            "/v1/evidence/search",
            headers=headers,
            json={"conversation_choice": 1, "selection_generation": 7, "query_text": "music"},
        )
        assert revoked.status_code == 404
        assert app.state.qwen_embedder.calls == 1


@pytest.mark.skipif(not os.environ.get("EIDOS_QWEN_SNAPSHOT"), reason="local Qwen snapshot is not configured")
def test_pilot_search_uses_one_pinned_local_qwen_query_embedding(monkeypatch):
    rights_path = Path(__file__).resolve().parents[1] / "storage/fixtures/native_span_rights_v2.json"
    source = next(
        item for item in json.loads(rights_path.read_bytes())["sources"]
        if item["path"].endswith("native_m1_music.json")
    )
    grant = OwnerLocalGrant(
        manifest_sha256="b" * 64,
        tenant_id="synthetic-pilot-tenant",
        request_namespace=_REQUEST_ID,
        source_pairs=((source["sha256"], source["path"]),),
        operations=frozenset({"read"}),
    )
    monkeypatch.setattr(search_routes, "_owner_local_grant_provider", lambda _config: lambda: grant)
    app, repository = _pilot_search_app()

    class CountingLocalQwen:
        def __init__(self):
            self.model = LocalQwenEmbedding(os.environ["EIDOS_QWEN_SNAPSHOT"])
            self.calls = 0

        def embed(self, value):
            self.calls += 1
            return self.model.embed(value)

    embedder = CountingLocalQwen()
    app.state.qwen_embedder = embedder
    with TestClient(app, base_url="http://127.0.0.1:8765", client=("127.0.0.1", 54321)) as client:
        response = client.post(
            "/v1/evidence/search",
            headers={
                "Cookie": "eidos_pilot_session=valid-pilot-session",
                "Origin": "http://127.0.0.1:8765",
            },
            json={"conversation_choice": 1, "selection_generation": 7,
                  "query_text": "I enjoy listening to music."},
        )
    assert response.status_code == 200, response.text
    assert embedder.calls == 1
    assert len(repository.query_vectors) == 1 and len(repository.query_vectors[0]) == 1024
    assert repository.index_writes == 0
