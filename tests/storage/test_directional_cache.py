from __future__ import annotations

import hashlib
import json
from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path
import os
from threading import Barrier, Event
from urllib.parse import urlparse
from uuid import uuid4

import pytest
from sqlalchemy import create_engine, text

from eidos.ingestion.native import parse_native_exports
from eidos.moonphase.directional import ADDRESS_VERSION, FORMULA_VERSION, LAYOUT_VERSION, _address_id
from eidos.pdm.meaning_catalog import APPROVED_MAP_VERSION, EXPECTED_AXES
from eidos.hlm.embedding import EMBEDDING_VERSION, MODEL_REVISION
from eidos.storage.directional_cache import (
    DirectionalCacheConflict,
    DirectionalCacheKey,
    DirectionalSparseCache,
    StaleDirectionalCacheWrite,
    _validated_payload,
)
from eidos.storage.external_deletion_ledger import ExternalDeletionLedger
from eidos.storage.repository import PostgresRepository

ROOT = Path(__file__).resolve().parents[2]
PROJECT_ROOT = ROOT.parent.parent if ROOT.parent.name == ".worktrees" else ROOT
RUNTIME_ENV = PROJECT_ROOT / ".runtime" / "eidos-106-synthetic-pg" / ".env"
RIGHTS_PATH = ROOT / "tests" / "storage" / "fixtures" / "native_span_rights_v2.json"
RIGHTS_SHA256 = "e6c23c54c561f9dc5122f0ba8e188abf53043775fd3e43ec6ef7f5582f93e8ca"

_TENANTS: set[str] = set()
_CENTER_ID = f"pdm:v0.7-m4/{EXPECTED_AXES[0]}/r01/m001"


def test_directional_cache_read_stops_before_lookup_when_current_fence_fails(monkeypatch) -> None:
    class Result:
        def mappings(self):
            return self

        def one_or_none(self):
            return None

    class Connection:
        def __init__(self):
            self.cache_selects = 0

        def execute(self, statement, _params=None):
            if "FROM eidos_directional_sparse_cache" in str(statement):
                self.cache_selects += 1
            return Result()

    connection = Connection()

    class Engine:
        def begin(self):
            return nullcontext(connection)

    monkeypatch.setattr("eidos.storage.directional_cache._set_tenant", lambda *_args: None)
    monkeypatch.setattr(
        "eidos.storage.directional_cache._lock_deletion_scope", lambda *_args: None,
    )
    monkeypatch.setattr(
        "eidos.storage.directional_cache._lock_current_input", lambda *_args: False,
    )
    key = DirectionalCacheKey(
        selection_generation=1,
        source_sha256="a" * 64,
        evidence_ids=("synthetic-evidence",),
        map_version=APPROVED_MAP_VERSION,
        model_revision=MODEL_REVISION,
        embedding_version=EMBEDDING_VERSION,
        address_version=ADDRESS_VERSION,
        layout_version=LAYOUT_VERSION,
        formula_version=FORMULA_VERSION,
        period_start_utc=datetime(2026, 1, 1, tzinfo=timezone.utc),
        period_end_utc=datetime(2026, 2, 1, tzinfo=timezone.utc),
    )

    assert DirectionalSparseCache(Engine()).read(
        "synthetic-tenant", "synthetic-request", 0, key,
    ) is None
    assert connection.cache_selects == 0


def _selected_synthetic_import(repository, tenant_id: str, request_id: str):
    source_path = ROOT / "tests" / "storage" / "fixtures" / "native_m1_music.json"
    source_bytes = source_path.read_bytes()
    rights_bytes = RIGHTS_PATH.read_bytes()
    assert hashlib.sha256(rights_bytes).hexdigest() == RIGHTS_SHA256
    rights = json.loads(rights_bytes)
    approved = next(
        source for source in rights["sources"]
        if source["path"].endswith("native_m1_music.json")
    )
    assert hashlib.sha256(source_bytes).hexdigest() == approved["sha256"]
    assert {"local_read", "transform", "index", "rebuild", "delete"} <= set(rights["operations"])
    batch = parse_native_exports(
        [(source_path.name, source_bytes)],
        export_namespace=request_id,
        import_intent="eidos-106-directional-cache-test-v1",
    )
    repository.prepare_native_request(tenant_id, request_id, batch.conversations)
    assert repository.process_native_request(
        tenant_id, request_id, batch.conversations,
    ).status == "completed"
    selection = repository.set_active_import_selection(tenant_id, [(request_id, 0)])
    return source_path, source_bytes, batch, selection


def _core_row(batch, values: list[float]) -> dict[str, object]:
    evidence_ids = sorted({span.evidence_id for span in batch.conversations[0].evidence_spans})
    return {
        "meaning_id": _CENTER_ID,
        "values": values,
        "evidence_ids": evidence_ids,
        "unknown_time_evidence_ids": [],
    }


def test_directional_cache_payload_keeps_unknown_time_evidence_separate() -> None:
    evidence_ids = ["eidos-synthetic:known-evidence", "eidos-synthetic:unknown-evidence"]
    key = DirectionalCacheKey(
        selection_generation=1,
        source_sha256="a" * 64,
        evidence_ids=tuple(evidence_ids),
        map_version=APPROVED_MAP_VERSION,
        model_revision=MODEL_REVISION,
        embedding_version=EMBEDDING_VERSION,
        address_version=ADDRESS_VERSION,
        layout_version=LAYOUT_VERSION,
        formula_version=FORMULA_VERSION,
        period_start_utc=datetime(2026, 1, 1, tzinfo=timezone.utc),
        period_end_utc=datetime(2027, 1, 1, tzinfo=timezone.utc),
    )
    payload = {
        "core_statistics": [{
            "meaning_id": _CENTER_ID,
            "values": [0.5] * 12,
            "evidence_ids": evidence_ids,
            "unknown_time_evidence_ids": ["eidos-synthetic:unknown-evidence"],
        }],
        "sparse_lights": [],
    }
    assert _validated_payload(payload, key) == payload
    payload["core_statistics"][0]["unknown_time_evidence_ids"] = ["eidos-synthetic:missing-evidence"]
    with pytest.raises(ValueError, match="lineage"):
        _validated_payload(payload, key)


@pytest.fixture(scope="session")
def engine():
    values = {}
    if RUNTIME_ENV.is_file():
        for line in RUNTIME_ENV.read_text(encoding="utf-8").splitlines():
            key, separator, value = line.partition("=")
            if separator and key and not key.lstrip().startswith("#"):
                values[key] = value
    url = os.environ.get("EIDOS_M2_TEST_DATABASE_URL") or values.get("EIDOS_M2_APP_URL", "")
    if not url:
        pytest.skip("task-owned E106 synthetic PostgreSQL target is unavailable")
    parsed = urlparse(url)
    assert parsed.hostname in {"127.0.0.1", "localhost"}
    assert parsed.port == 55446 and parsed.path == "/eidos_m2_e106_test"
    assert parsed.username == "eidos_m2_e106_app"
    created = create_engine(url, pool_pre_ping=True)
    with created.connect() as connection:
        identity = connection.execute(text(
            "SELECT current_database(),current_user,current_setting('server_version_num')::int,"
            "(SELECT extversion FROM pg_extension WHERE extname='vector'),"
            "(SELECT rolsuper FROM pg_roles WHERE rolname=current_user)"
        )).one()
        assert identity[:2] == ("eidos_m2_e106_test", "eidos_m2_e106_app")
        assert identity[2] // 10_000 == 18 and identity[3:] == ("0.8.7", False)
    yield created
    created.dispose()


@pytest.fixture(autouse=True)
def cleanup_test_tenants(request):
    if "engine" not in request.fixturenames:
        yield
        return
    engine = request.getfixturevalue("engine")
    yield
    for tenant in tuple(_TENANTS):
        with engine.begin() as connection:
            connection.execute(text("SELECT set_config('eidos.tenant_id',:tenant,true)"),
                               {"tenant": tenant})
            connection.execute(text(
                "DELETE FROM eidos_directional_sparse_cache WHERE tenant_id=:tenant"
            ), {"tenant": tenant})
            for table in (
                "eidos_moonphase_snapshots", "eidos_active_import_selection_refs",
                "eidos_native_span_index", "eidos_native_span_rights",
                "eidos_active_import_selections", "eidos_import_request_items",
                "eidos_import_requests", "eidos_parser_quarantine_records",
                "eidos_imports", "eidos_source_identity_fences", "eidos_deletion_ledger",
            ):
                connection.execute(text(f"DELETE FROM {table} WHERE tenant_id=:tenant"),
                                   {"tenant": tenant})
    _TENANTS.clear()


def test_delete_after_compute_starts_rejects_stale_sparse_cache_write(
    engine, tmp_path, monkeypatch,
) -> None:
    tenant_id = f"e106-directional-race-{uuid4()}"
    request_id = f"e106-directional-race-request-{uuid4()}"
    _TENANTS.add(tenant_id)
    ledger_path = tmp_path / "deletion-ledger.json"
    monkeypatch.setenv("EIDOS_DELETION_LEDGER_PATH", str(ledger_path))
    ExternalDeletionLedger(ledger_path).initialize()

    repository = PostgresRepository(engine)
    source_path, source_bytes, batch, selection = _selected_synthetic_import(
        repository, tenant_id, request_id,
    )
    source_sha256 = hashlib.sha256(source_bytes).hexdigest()
    assert selection.generation > 0

    key = DirectionalCacheKey(
        selection_generation=selection.generation,
        source_sha256=source_sha256,
        evidence_ids=tuple(sorted({
            span.evidence_id for span in batch.conversations[0].evidence_spans
        })),
        map_version=APPROVED_MAP_VERSION,
        model_revision=MODEL_REVISION,
        embedding_version=EMBEDDING_VERSION,
        address_version=ADDRESS_VERSION,
        layout_version=LAYOUT_VERSION,
        formula_version=FORMULA_VERSION,
        period_start_utc=datetime(2026, 1, 1, tzinfo=timezone.utc),
        period_end_utc=datetime(2027, 1, 1, tzinfo=timezone.utc),
    )
    cache = DirectionalSparseCache(engine)
    compute_started = Event()
    allow_compute_to_finish = Event()
    computed = {
        "core_statistics": [_core_row(batch, [0.25] * 12)],
        "sparse_lights": [{
            "address_id": _address_id(_CENTER_ID, EXPECTED_AXES[1], 1),
            "display_brightness": 25,
        }],
    }
    existing_key = replace(
        key,
        period_start_utc=datetime(2025, 1, 1, tzinfo=timezone.utc),
        period_end_utc=datetime(2026, 1, 1, tzinfo=timezone.utc),
    )
    a_calls = []
    existing_a_value = {
        "core_statistics": [_core_row(batch, [0.1] * 12)],
        "sparse_lights": [{
            "address_id": _address_id(_CENTER_ID, EXPECTED_AXES[1], 2),
            "display_brightness": 10,
        }],
    }
    assert cache.get_or_compute(
        tenant_id, request_id, 0, existing_key,
        lambda: a_calls.append("compute") or existing_a_value,
    ) == existing_a_value
    assert cache.get_or_compute(
        tenant_id, request_id, 0, existing_key,
        lambda: a_calls.append("unexpected-recompute") or {},
    ) == existing_a_value
    assert a_calls == ["compute"]

    def compute_after_signal():
        compute_started.set()
        assert allow_compute_to_finish.wait(timeout=10), "compute release event timed out"
        return computed

    try:
        # A pre-existing same-key cache in tenant B is reusable only inside B.
        tenant_b = f"e106-directional-tenant-b-{uuid4()}"
        request_b = f"e106-directional-tenant-b-request-{uuid4()}"
        _TENANTS.add(tenant_b)
        _path_b, _bytes_b, batch_b, selection_b = _selected_synthetic_import(
            repository, tenant_b, request_b,
        )
        key_b = DirectionalCacheKey(
            selection_generation=selection_b.generation,
            source_sha256=source_sha256,
            evidence_ids=key.evidence_ids,
            map_version=key.map_version,
            model_revision=key.model_revision,
            embedding_version=key.embedding_version,
            address_version=key.address_version,
            layout_version=key.layout_version,
            formula_version=key.formula_version,
            period_start_utc=key.period_start_utc,
            period_end_utc=key.period_end_utc,
        )
        b_calls = []
        b_value = {
            "core_statistics": [_core_row(batch_b, [0.5] * 12)],
            "sparse_lights": [{
                "address_id": _address_id(_CENTER_ID, EXPECTED_AXES[1], 3),
                "display_brightness": 50,
            }],
        }
        b_result = cache.get_or_compute(
            tenant_b, request_b, 0, key_b,
            lambda: b_calls.append("compute") or b_value,
        )
        assert cache.get_or_compute(
            tenant_b, request_b, 0, key_b,
            lambda: b_calls.append("unexpected-recompute") or {},
        ) == b_result
        assert b_calls == ["compute"]
        assert cache.read(tenant_id, request_id, 0, key) is None
        assert cache.read(tenant_id, request_b, 0, key_b) is None

        key_b_v2 = replace(key_b, formula_version=f"{key_b.formula_version}-synthetic-v2")
        b_v2_value = {
            "core_statistics": [_core_row(batch_b, [0.75] * 12)],
            "sparse_lights": [{
                "address_id": _address_id(_CENTER_ID, EXPECTED_AXES[1], 4),
                "display_brightness": 75,
            }],
        }
        assert cache.get_or_compute(
            tenant_b, request_b, 0, key_b_v2, lambda: b_v2_value,
        ) == b_v2_value

        with ThreadPoolExecutor(max_workers=2) as executor:
            write_future = executor.submit(
                cache.get_or_compute,
                tenant_id,
                request_id,
                0,
                key,
                compute_after_signal,
            )
            assert compute_started.wait(timeout=10), "cache computation did not start"
            delete_future = executor.submit(
                repository.delete_file,
                tenant_id,
                source_sha256=source_sha256,
            )
            try:
                assert delete_future.result(timeout=10) is True
            finally:
                allow_compute_to_finish.set()
            with pytest.raises(StaleDirectionalCacheWrite):
                write_future.result(timeout=10)

        assert cache.read(tenant_id, request_id, 0, key) is None
        assert cache.read(tenant_b, request_b, 0, key_b) == b_value
        with engine.connect() as connection:
            connection.execute(text("SELECT set_config('eidos.tenant_id',:tenant,true)"),
                               {"tenant": tenant_id})
            count_a = connection.execute(text(
                "SELECT count(*) FROM eidos_directional_sparse_cache WHERE tenant_id=:tenant"
            ), {"tenant": tenant_id}).scalar_one()
            connection.execute(text("SELECT set_config('eidos.tenant_id',:tenant,true)"),
                               {"tenant": tenant_b})
            count_b = connection.execute(text(
                "SELECT count(*) FROM eidos_directional_sparse_cache WHERE tenant_id=:tenant"
            ), {"tenant": tenant_b}).scalar_one()
        assert count_a == 0 and count_b == 2
    finally:
        allow_compute_to_finish.set()


def test_same_key_concurrent_writes_reuse_identical_persisted_payload(
    engine, tmp_path, monkeypatch,
) -> None:
    tenant_id = f"e106-directional-same-key-race-{uuid4()}"
    request_id = f"e106-directional-same-key-race-request-{uuid4()}"
    _TENANTS.add(tenant_id)
    ledger_path = tmp_path / "deletion-ledger.json"
    monkeypatch.setenv("EIDOS_DELETION_LEDGER_PATH", str(ledger_path))
    ExternalDeletionLedger(ledger_path).initialize()
    repository = PostgresRepository(engine)
    _source_path, source_bytes, batch, selection = _selected_synthetic_import(
        repository, tenant_id, request_id,
    )
    key = DirectionalCacheKey(
        selection_generation=selection.generation,
        source_sha256=hashlib.sha256(source_bytes).hexdigest(),
        evidence_ids=tuple(sorted({
            span.evidence_id for span in batch.conversations[0].evidence_spans
        })),
        map_version=APPROVED_MAP_VERSION,
        model_revision=MODEL_REVISION,
        embedding_version=EMBEDDING_VERSION,
        address_version=ADDRESS_VERSION,
        layout_version=LAYOUT_VERSION,
        formula_version=FORMULA_VERSION,
        period_start_utc=datetime(2026, 1, 1, tzinfo=timezone.utc),
        period_end_utc=datetime(2027, 1, 1, tzinfo=timezone.utc),
    )
    expected = {
        "core_statistics": [_core_row(batch, [0.37] * 12)],
        "sparse_lights": [{
            "address_id": _address_id(_CENTER_ID, EXPECTED_AXES[1], 5),
            "display_brightness": 37,
        }],
    }
    both_computations_started = Barrier(2)

    def compute_same_payload():
        both_computations_started.wait(timeout=10)
        return expected

    cache = DirectionalSparseCache(engine)
    with ThreadPoolExecutor(max_workers=2) as executor:
        futures = [executor.submit(
            cache.get_or_compute, tenant_id, request_id, 0, key, compute_same_payload,
        ) for _ in range(2)]
        results = [future.result(timeout=15) for future in futures]

    assert results == [expected, expected]
    assert cache.read(tenant_id, request_id, 0, key) == expected


def test_same_key_concurrent_different_outputs_raise_conflict(
    engine, tmp_path, monkeypatch,
) -> None:
    tenant_id = f"e106-directional-conflict-race-{uuid4()}"
    request_id = f"e106-directional-conflict-race-request-{uuid4()}"
    _TENANTS.add(tenant_id)
    ledger_path = tmp_path / "deletion-ledger.json"
    monkeypatch.setenv("EIDOS_DELETION_LEDGER_PATH", str(ledger_path))
    ExternalDeletionLedger(ledger_path).initialize()
    repository = PostgresRepository(engine)
    _source_path, source_bytes, batch, selection = _selected_synthetic_import(
        repository, tenant_id, request_id,
    )
    key = DirectionalCacheKey(
        selection_generation=selection.generation,
        source_sha256=hashlib.sha256(source_bytes).hexdigest(),
        evidence_ids=tuple(sorted({
            span.evidence_id for span in batch.conversations[0].evidence_spans
        })),
        map_version=APPROVED_MAP_VERSION,
        model_revision=MODEL_REVISION,
        embedding_version=EMBEDDING_VERSION,
        address_version=ADDRESS_VERSION,
        layout_version=LAYOUT_VERSION,
        formula_version=FORMULA_VERSION,
        period_start_utc=datetime(2026, 1, 1, tzinfo=timezone.utc),
        period_end_utc=datetime(2027, 1, 1, tzinfo=timezone.utc),
    )
    first_value = {
        "core_statistics": [_core_row(batch, [0.25] * 12)],
        "sparse_lights": [{
            "address_id": _address_id(_CENTER_ID, EXPECTED_AXES[1], 3),
            "display_brightness": 25,
        }],
    }
    second_value = {
        "core_statistics": [_core_row(batch, [0.75] * 12)],
        "sparse_lights": [{
            "address_id": _address_id(_CENTER_ID, EXPECTED_AXES[1], 7),
            "display_brightness": 75,
        }],
    }
    both_computations_started = Barrier(2)
    allow_second_compute_to_finish = Event()

    def compute_first_value():
        both_computations_started.wait(timeout=10)
        return first_value

    def compute_different_second_value():
        both_computations_started.wait(timeout=10)
        assert allow_second_compute_to_finish.wait(timeout=10), "second computation release timed out"
        return second_value

    cache = DirectionalSparseCache(engine)
    with ThreadPoolExecutor(max_workers=2) as executor:
        first = executor.submit(
            cache.get_or_compute, tenant_id, request_id, 0, key, compute_first_value,
        )
        second = executor.submit(
            cache.get_or_compute, tenant_id, request_id, 0, key, compute_different_second_value,
        )
        persisted = first.result(timeout=15)
        allow_second_compute_to_finish.set()
        with pytest.raises(DirectionalCacheConflict, match="same directional key"):
            second.result(timeout=15)

    assert persisted == first_value
    assert cache.read(tenant_id, request_id, 0, key) == first_value


def test_selection_generation_change_blocks_existing_directional_cache(
    engine, tmp_path, monkeypatch,
) -> None:
    tenant_id = f"e106-directional-selection-{uuid4()}"
    request_id = f"e106-directional-selection-request-{uuid4()}"
    _TENANTS.add(tenant_id)
    ledger_path = tmp_path / "deletion-ledger.json"
    monkeypatch.setenv("EIDOS_DELETION_LEDGER_PATH", str(ledger_path))
    ExternalDeletionLedger(ledger_path).initialize()
    repository = PostgresRepository(engine)
    _path, source_bytes, batch, selection = _selected_synthetic_import(
        repository, tenant_id, request_id,
    )
    key = DirectionalCacheKey(
        selection_generation=selection.generation,
        source_sha256=hashlib.sha256(source_bytes).hexdigest(),
        evidence_ids=tuple(sorted({
            span.evidence_id for span in batch.conversations[0].evidence_spans
        })),
        map_version=APPROVED_MAP_VERSION,
        model_revision=MODEL_REVISION,
        embedding_version=EMBEDDING_VERSION,
        address_version=ADDRESS_VERSION,
        layout_version=LAYOUT_VERSION,
        formula_version=FORMULA_VERSION,
        period_start_utc=datetime(2026, 1, 1, tzinfo=timezone.utc),
        period_end_utc=datetime(2027, 1, 1, tzinfo=timezone.utc),
    )
    cache = DirectionalSparseCache(engine)
    value = {
        "core_statistics": [_core_row(batch, [0.4] * 12)],
        "sparse_lights": [],
    }
    assert cache.get_or_compute(tenant_id, request_id, 0, key, lambda: value) == value
    changed = repository.set_active_import_selection(tenant_id, [])
    assert changed.generation > selection.generation
    assert cache.read(tenant_id, request_id, 0, key) is None
    with engine.connect() as connection:
        connection.execute(text("SELECT set_config('eidos.tenant_id',:tenant,true)"),
                           {"tenant": tenant_id})
        assert connection.execute(text(
            "SELECT count(*) FROM eidos_directional_sparse_cache WHERE tenant_id=:tenant"
        ), {"tenant": tenant_id}).scalar_one() == 0
    calls = []
    with pytest.raises(StaleDirectionalCacheWrite):
        cache.get_or_compute(
            tenant_id, request_id, 0, key,
            lambda: calls.append("must-not-compute") or value,
        )
    assert calls == []


def test_rights_withdrawal_purges_existing_directional_cache(engine, tmp_path, monkeypatch) -> None:
    tenant_id = f"e106-directional-rights-{uuid4()}"
    request_id = f"e106-directional-rights-request-{uuid4()}"
    _TENANTS.add(tenant_id)
    ledger_path = tmp_path / "deletion-ledger.json"
    monkeypatch.setenv("EIDOS_DELETION_LEDGER_PATH", str(ledger_path))
    ExternalDeletionLedger(ledger_path).initialize()
    repository = PostgresRepository(engine)
    _source_path, source_bytes, batch, selection = _selected_synthetic_import(
        repository, tenant_id, request_id,
    )
    source_sha256 = hashlib.sha256(source_bytes).hexdigest()
    rights_bytes = RIGHTS_PATH.read_bytes()
    assert hashlib.sha256(rights_bytes).hexdigest() == RIGHTS_SHA256
    key = DirectionalCacheKey(
        selection_generation=selection.generation,
        source_sha256=source_sha256,
        evidence_ids=tuple(sorted({
            span.evidence_id for span in batch.conversations[0].evidence_spans
        })),
        map_version=APPROVED_MAP_VERSION,
        model_revision=MODEL_REVISION,
        embedding_version=EMBEDDING_VERSION,
        address_version=ADDRESS_VERSION,
        layout_version=LAYOUT_VERSION,
        formula_version=FORMULA_VERSION,
        period_start_utc=datetime(2026, 1, 1, tzinfo=timezone.utc),
        period_end_utc=datetime(2027, 1, 1, tzinfo=timezone.utc),
    )
    cache = DirectionalSparseCache(engine)
    value = {
        "core_statistics": [_core_row(batch, [0.4] * 12)],
        "sparse_lights": [],
    }
    assert cache.get_or_compute(tenant_id, request_id, 0, key, lambda: value) == value
    assert repository.withdraw_native_span_rights(
        tenant_id, source_sha256, rights_manifest_bytes=rights_bytes,
    ).withdrawn
    assert cache.read(tenant_id, request_id, 0, key) is None
    with engine.connect() as connection:
        connection.execute(text("SELECT set_config('eidos.tenant_id',:tenant,true)"),
                           {"tenant": tenant_id})
        assert connection.execute(text(
            "SELECT count(*) FROM eidos_directional_sparse_cache WHERE tenant_id=:tenant"
        ), {"tenant": tenant_id}).scalar_one() == 0
