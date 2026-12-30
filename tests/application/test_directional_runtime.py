from __future__ import annotations

from datetime import datetime, timezone

from eidos.application.directional_runtime import read_current_directional_sparse
from eidos.hlm.embedding import EMBEDDING_VERSION, MODEL_REVISION
from eidos.moonphase.directional import ADDRESS_VERSION, FORMULA_VERSION, LAYOUT_VERSION, _address_id
from eidos.pdm.meaning_catalog import APPROVED_MAP_VERSION, EXPECTED_AXES


_CENTER = f"pdm:v0.7-m4/{EXPECTED_AXES[0]}/r01/m001"
_START = datetime(2026, 1, 1, tzinfo=timezone.utc)
_END = datetime(2026, 2, 1, tzinfo=timezone.utc)


class _Cache:
    def __init__(self, payload):
        self.payload = payload
        self.reads = []

    def read(self, tenant_id, request_id, item_order, key):
        self.reads.append((tenant_id, request_id, item_order, key))
        return self.payload


def test_current_directional_read_binds_versions_selection_and_period_without_model_call():
    payload = {
        "core_statistics": [{
            "meaning_id": _CENTER, "values": [0.5] * 12,
            "evidence_ids": ["synthetic-evidence"], "unknown_time_evidence_ids": [],
        }],
        "sparse_lights": [{
            "address_id": _address_id(_CENTER, None, 0), "display_brightness": 42,
        }],
    }
    cache = _Cache(payload)
    result = read_current_directional_sparse(
        cache,
        tenant_id="synthetic-tenant",
        request_id="synthetic-request",
        item_order=0,
        selection_generation=9,
        source_sha256="a" * 64,
        evidence_ids=("synthetic-evidence",),
        map_version=APPROVED_MAP_VERSION,
        start_utc=_START,
        end_utc=_END,
    )

    assert result is not None and result.status == "ready"
    assert result.selection_generation == 9
    assert (result.start_utc, result.end_utc) == (_START, _END)
    assert result.lights[0].address_id == _address_id(_CENTER, None, 0)
    assert result.lights[0].display_brightness == 42
    assert len(cache.reads) == 1
    tenant_id, request_id, item_order, key = cache.reads[0]
    assert (tenant_id, request_id, item_order) == (
        "synthetic-tenant", "synthetic-request", 0,
    )
    assert key.selection_generation == 9
    assert key.source_sha256 == "a" * 64
    assert key.evidence_ids == ("synthetic-evidence",)
    assert key.map_version == APPROVED_MAP_VERSION
    assert key.model_revision == MODEL_REVISION
    assert key.embedding_version == EMBEDDING_VERSION
    assert key.address_version == ADDRESS_VERSION
    assert key.layout_version == LAYOUT_VERSION
    assert key.formula_version == FORMULA_VERSION
    assert (key.period_start_utc, key.period_end_utc) == (_START, _END)


def test_current_directional_read_returns_missing_for_stale_cache():
    cache = _Cache(None)
    result = read_current_directional_sparse(
        cache,
        tenant_id="synthetic-tenant",
        request_id="synthetic-request",
        item_order=0,
        selection_generation=9,
        source_sha256="a" * 64,
        evidence_ids=("synthetic-evidence",),
        map_version=APPROVED_MAP_VERSION,
        start_utc=_START,
        end_utc=_END,
    )
    assert result is None
