from __future__ import annotations

from datetime import datetime, timezone
from types import SimpleNamespace
from urllib.parse import urlencode

from fastapi import FastAPI
from fastapi.testclient import TestClient

from eidos.api.auth import Principal
from eidos.api.dependencies import _repository
from eidos.api.routes.moonphase import register_moonphase_routes
from eidos.moonphase.directional import _address_id
from eidos.pdm.meaning_catalog import EXPECTED_AXES

_TENANT_A = "synthetic-directional-tenant-a"
_TENANT_B = "synthetic-directional-tenant-b"
_START = datetime(2026, 1, 1, tzinfo=timezone.utc)
_END = datetime(2026, 2, 1, tzinfo=timezone.utc)
_CENTER = f"pdm:v0.7-m4/{EXPECTED_AXES[0]}/r01/m001"


class _SyntheticRepository:
    def __init__(self):
        self.deleted = False

    def get_active_import_selection(self, tenant_id):
        if tenant_id != _TENANT_A or self.deleted:
            return None
        return SimpleNamespace(generation=7, aliases=(("synthetic-request", 0, "synthetic-import"),))

    def get_request(self, tenant_id, request_id):
        if tenant_id != _TENANT_A or request_id != "synthetic-request" or self.deleted:
            return None
        return {"items": [{
            "item_order": 0, "import_id": "synthetic-import",
            "source_id": "synthetic-source", "source_revision": "synthetic-v1",
            "item_status": "accepted",
        }]}

    def get_request_import(self, tenant_id, request_id, item_order):
        if self.get_request(tenant_id, request_id) is None or item_order != 0:
            return None
        return {
            "import": {
                "import_id": "synthetic-import", "source_id": "synthetic-source",
                "source_revision": "synthetic-v1",
            },
            "request_provenance": {"source_sha256": "a" * 64},
        }

    def get_request_evidence(self, tenant_id, request_id, item_order):
        if self.get_request(tenant_id, request_id) is None or item_order != 0:
            return None
        return [{"evidence_id": "synthetic-evidence-a", "exact_text": "never returned"}]


class _SyntheticDirectionalCache:
    def __init__(self):
        self.reads = []
        self.payload = {
            "core_statistics": [{
                "meaning_id": _CENTER, "values": [0.5] * 12,
                "evidence_ids": ["synthetic-evidence-a"], "unknown_time_evidence_ids": [],
            }],
            "sparse_lights": [{
                "address_id": _address_id(_CENTER, None, 0), "display_brightness": 42,
            }],
        }

    def read(self, tenant_id, request_id, item_order, key):
        self.reads.append((tenant_id, request_id, item_order, key))
        if (tenant_id, request_id, item_order, key.selection_generation,
                key.period_start_utc, key.period_end_utc) != (
                _TENANT_A, "synthetic-request", 0, 7, _START, _END):
            return None
        return self.payload


def test_signed_in_current_sparse_read_binds_selection_period_and_denies_stale_or_deleted():
    app = FastAPI()
    app.state.principals = {
        "synthetic-current-token": Principal(_TENANT_A, synthetic_demo=True),
        "synthetic-foreign-token": Principal(_TENANT_B, synthetic_demo=True),
        "synthetic-ordinary-token": Principal(_TENANT_A),
    }
    app.state.demo_sessions = {}
    repository = _SyntheticRepository()
    cache = _SyntheticDirectionalCache()
    app.state.directional_sparse_cache = cache
    app.dependency_overrides[_repository] = lambda: repository
    register_moonphase_routes(app, None, "unused-synthetic-version")
    path = "/v1/moonphase/current/directional?" + urlencode({
        "conversation_choice": 1,
        "selection_generation": 7,
        "start_utc": _START.isoformat(),
        "end_utc": _END.isoformat(),
    })

    with TestClient(app, base_url="http://127.0.0.1", client=("127.0.0.1", 48227)) as client:
        assert client.get(path).status_code == 401
        denied = client.get(path, headers={"Authorization": "Bearer synthetic-ordinary-token"})
        assert denied.status_code == 403
        response = client.get(path, headers={"Authorization": "Bearer synthetic-current-token"})
        assert response.status_code == 200, response.text[:300]
        body = response.json()
        assert body["selection_generation"] == 7
        assert body["start_utc"] == _START.isoformat().replace("+00:00", "Z")
        assert body["end_utc"] == _END.isoformat().replace("+00:00", "Z")
        assert body["status"] == "ready"
        assert body["lights"] == [{"address_id": _address_id(_CENTER, None, 0), "display_brightness": 42}]
        assert "tenant_id" not in body and "request_id" not in body and "evidence_id" not in response.text
        wrong_period = "/v1/moonphase/current/directional?" + urlencode({
            "conversation_choice": 1,
            "selection_generation": 7,
            "start_utc": datetime(2026, 1, 2, tzinfo=timezone.utc).isoformat(),
            "end_utc": _END.isoformat(),
        })
        assert client.get(wrong_period, headers={
            "Authorization": "Bearer synthetic-current-token",
        }).status_code == 404
        foreign = client.get(path, headers={"Authorization": "Bearer synthetic-foreign-token"})
        assert foreign.status_code == 404
        stale = client.get(path.replace("selection_generation=7", "selection_generation=6"), headers={
            "Authorization": "Bearer synthetic-current-token",
        })
        assert stale.status_code == 404
        repository.deleted = True
        deleted = client.get(path, headers={"Authorization": "Bearer synthetic-current-token"})
        assert deleted.status_code == 404

    tenant_id, request_id, item_order, key = cache.reads[0]
    assert (tenant_id, request_id, item_order) == (_TENANT_A, "synthetic-request", 0)
    assert key.selection_generation == 7
    assert (key.period_start_utc, key.period_end_utc) == (_START, _END)
    assert len(cache.reads) == 2
