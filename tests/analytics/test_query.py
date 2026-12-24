from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

import pytest

pytest.importorskip("pyiceberg")
pytest.importorskip("pyarrow")

from eidos.analytics import source_profile
from eidos.analytics.aggregation import AnalyticsGateError, _aggregate_rows
from eidos.analytics.iceberg import _aggregate_sha256, run_iceberg_aggregation
from eidos.analytics.query import read_current_aggregate

ROOT = Path(__file__).parent
FIXTURES = ROOT / "fixtures"
NOW = datetime(2026, 12, 14, 8, tzinfo=timezone.utc)


@pytest.fixture(autouse=True)
def approved_fixture_paths_for_worktree(monkeypatch):
    """Keep the canonical fixture bytes while binding this isolated checkout's paths."""
    import eidos.analytics.aggregation as aggregation
    import eidos.analytics.query as query

    approved = {
        "synthetic-observation-profile-v1": {
            "payload": FIXTURES / "synthetic_observation_release.json",
            "rights": FIXTURES / "synthetic_observation_rights.json",
            "profile": FIXTURES / "synthetic_observation_profile.json",
            "profile_sha256": aggregation.M2_PROFILE_SHA256,
            "profile_version": aggregation.M2_PROFILE_VERSION,
        },
        "synthetic-observation-profile-v2": {
            "payload": FIXTURES / "synthetic_observation_release_v2.json",
            "rights": FIXTURES / "synthetic_observation_rights_v2.json",
            "profile": FIXTURES / "synthetic_observation_profile_v2.json",
            "profile_sha256": aggregation.M2_PROFILE_V2_SHA256,
            "profile_version": aggregation.M2_PROFILE_V2_VERSION,
        },
    }
    monkeypatch.setattr(source_profile, "_APPROVED_INPUTS", approved)
    monkeypatch.setattr(query, "_APPROVED_INPUTS", approved)


def _publish(tmp_path: Path, v2: bool = False):
    suffix = "_v2" if v2 else ""
    return run_iceberg_aggregation(
        payload_path=FIXTURES / f"synthetic_observation_release{suffix}.json",
        rights_manifest_path=FIXTURES / f"synthetic_observation_rights{suffix}.json",
        profile_path=FIXTURES / f"synthetic_observation_profile{suffix}.json",
        catalog_path=tmp_path / "catalog.sqlite", warehouse_path=tmp_path / "warehouse",
        current_path=tmp_path / "current.json", lineage_dir=tmp_path / "lineage",
        evaluated_at=NOW, data_interval_end=datetime(2026, 12, 14, 9, tzinfo=timezone.utc),
        code_version="e63-test", config_sha256=("b" if v2 else "a") * 64,
    )


def _read(root: Path, v2: bool = False, **filters):
    suffix = "_v2" if v2 else ""
    return read_current_aggregate(
        catalog_path=root / "catalog.sqlite", warehouse_path=root / "warehouse",
        current_path=root / "current.json", lineage_dir=root / "lineage",
        rights_manifest_path=FIXTURES / f"synthetic_observation_rights{suffix}.json",
        profile_path=FIXTURES / f"synthetic_observation_profile{suffix}.json",
        **filters,
    )


def test_current_v1_then_v2_filters_append_history_and_checks_lineage(tmp_path: Path):
    first = _publish(tmp_path)
    one = _read(tmp_path)
    assert json.loads((tmp_path / "current.json").read_text())["intent_sha256"] == first.intent_sha256
    assert all("analysis_unit_id" not in row and "source_id" not in row for row in one["metrics"])
    assert any(row["value_state"] == "suppressed" for row in one["metrics"])
    second = _publish(tmp_path, v2=True)
    two = _read(tmp_path, v2=True)
    assert json.loads((tmp_path / "current.json").read_text())["intent_sha256"] == second.intent_sha256
    assert two["profile"] == "synthetic-observation-profile-v2"
    assert all("analysis_unit_id" not in row for row in two["metrics"])
    assert one["metrics"] != two["metrics"]


@pytest.mark.parametrize("v2", [False, True])
def test_v1_v2_same_intent_replay_preserves_snapshot_and_read_hash(tmp_path: Path, v2: bool):
    root = tmp_path / ("v2" if v2 else "v1")
    first = _publish(root, v2=v2)
    replay = _publish(root, v2=v2)
    result = _read(root, v2=v2)
    assert first.snapshot_created is True
    assert replay.snapshot_created is False
    assert replay.snapshot_id == first.snapshot_id
    assert replay.intent_sha256 == first.intent_sha256
    assert result["aggregate_sha256"] == first.aggregate_sha256


@pytest.mark.parametrize("v2", [False, True])
def test_metric_and_dimension_filters_preserve_manifest_hashes(tmp_path: Path, v2: bool):
    _publish(tmp_path, v2=v2)
    complete = _read(tmp_path, v2=v2)
    suffix = "_v2" if v2 else ""
    selected = read_current_aggregate(
        catalog_path=tmp_path / "catalog.sqlite", warehouse_path=tmp_path / "warehouse",
        current_path=tmp_path / "current.json", lineage_dir=tmp_path / "lineage",
        rights_manifest_path=FIXTURES / f"synthetic_observation_rights{suffix}.json",
        profile_path=FIXTURES / f"synthetic_observation_profile{suffix}.json",
        metric_id="category_count", dimension_id="fixture-category-a")
    assert selected["metrics"] == [row for row in complete["metrics"]
                                   if row["metric_id"] == "category_count"
                                   and row["dimension_id"] == "fixture-category-a"]
    assert selected["filters"] == {"metric_id": "category_count", "dimension_id": "fixture-category-a"}
    assert selected["m4_manifest_sha256"] == complete["m4_manifest_sha256"]
    assert selected["aggregate_sha256"] == complete["aggregate_sha256"]


def test_nonzero_n_with_zero_known_category_keeps_required_keys(tmp_path: Path, monkeypatch):
    from types import SimpleNamespace

    import pyarrow as pa

    import eidos.analytics.query as query
    result = _publish(tmp_path)
    catalog = query._readonly_catalog(result.catalog_path, result.warehouse_path)
    table = catalog.load_table("eidos_analytics.synthetic_observation_metrics")
    original_snapshot = table.snapshot_by_id(result.snapshot_id)
    catalog.engine.dispose()
    domain = [item["id"] for item in json.loads((FIXTURES / "synthetic_observation_profile.json").read_text())
              ["dimension"]["value_domain"]]
    stats = {"N": 30, "K": 0, "undated": 0,
             "category_counts": {item: 0 for item in domain},
             "status_counts": {"known": 0, "unknown": 30, "not_applicable": 0,
                               "missing_field": 0, "empty_value": 0}}
    producer_rows = _aggregate_rows(stats, json.loads(
        (FIXTURES / "synthetic_observation_profile.json").read_text()))
    rows = [dict(row, intent_sha256=result.intent_sha256) for row in producer_rows]
    from eidos.analytics.query import _producer_order
    ordered = _producer_order([{key: row[key] for key in (
        "metric_id", "period_start_utc", "period_end_utc", "dimension_id", "value",
        "value_state", "numerator", "denominator")} for row in rows], domain)
    zero_k_sha = _aggregate_sha256(ordered)
    assert zero_k_sha == "e6482159fc94677fa258e731885c24e05541954d788ce961302c3c99ff45c00c"
    pointer = json.loads(result.current_path.read_text())
    pointer["aggregate_sha256"] = zero_k_sha
    result.current_path.write_text(json.dumps(pointer))
    lineage = json.loads(result.lineage_path.read_text())
    lineage["aggregate_sha256"] = zero_k_sha
    result.lineage_path.write_text(json.dumps(lineage))
    summary = dict(original_snapshot.summary.additional_properties)
    summary["eidos.aggregate_sha256"] = zero_k_sha
    snapshot = SimpleNamespace(snapshot_id=original_snapshot.snapshot_id, summary=summary)
    arrow = pa.Table.from_pylist(rows)
    fake_table = SimpleNamespace(snapshot_by_id=lambda _sid: snapshot,
        scan=lambda **_kwargs: SimpleNamespace(to_arrow=lambda: arrow))
    monkeypatch.setattr(query, "_readonly_catalog", lambda *_args: SimpleNamespace(
        table_exists=lambda _identifier: True, load_table=lambda _identifier: fake_table))
    result = _read(tmp_path)
    assert next(row for row in result["metrics"] if row["metric_id"] == "N")["value"] > 0
    assert next(row for row in result["metrics"] if row["metric_id"] == "K")["value"] == 0
    coverage = next(row for row in result["metrics"] if row["metric_id"] == "known_coverage_percent")
    assert coverage["numerator"] == 0 and coverage["denominator"] == 30 and coverage["value"] == 0
    assert all(row["value"] == 0 for row in result["metrics"] if row["metric_id"] == "category_count")
    assert all(row["value_state"] == "no_data" for row in result["metrics"]
               if row["metric_id"] == "category_share_percent")


def test_pointer_or_lineage_tamper_fails_closed(tmp_path: Path):
    result = _publish(tmp_path)
    pointer = json.loads(result.current_path.read_text())
    pointer["snapshot_id"] += 1
    result.current_path.write_text(json.dumps(pointer))
    with pytest.raises(AnalyticsGateError):
        _read(tmp_path)


def test_tampered_lineage_and_rights_binding_fail_closed(tmp_path: Path):
    result = _publish(tmp_path)
    lineage = json.loads(result.lineage_path.read_text())
    lineage["source_revision"] = "tampered"
    result.lineage_path.write_text(json.dumps(lineage))
    with pytest.raises(AnalyticsGateError):
        _read(tmp_path)

    result = _publish(tmp_path / "fresh")
    rights_copy = tmp_path / "rights.json"
    rights = json.loads((FIXTURES / "synthetic_observation_rights.json").read_text())
    rights["purpose"] = "changed"
    rights_copy.write_text(json.dumps(rights))
    with pytest.raises(AnalyticsGateError):
        read_current_aggregate(catalog_path=result.catalog_path, warehouse_path=result.warehouse_path,
            current_path=result.current_path, lineage_dir=result.lineage_path.parent,
            rights_manifest_path=rights_copy, profile_path=FIXTURES / "synthetic_observation_profile.json")


def test_invalid_pointer_hash_is_rejected_before_lineage_path_read(tmp_path: Path, monkeypatch):
    root=tmp_path/"root"
    result=_publish(root)
    outside=root/"outside.json"
    outside.write_text("{}")
    pointer=json.loads(result.current_path.read_text())
    pointer["intent_sha256"]="../outside"
    result.current_path.write_text(json.dumps(pointer))
    original=Path.read_bytes
    touched=False
    def guarded_read(path):
        nonlocal touched
        if path == outside:
            touched=True
            raise AssertionError("outside lineage path was read")
        return original(path)
    monkeypatch.setattr(Path,"read_bytes",guarded_read)
    with pytest.raises(AnalyticsGateError):
        _read(root)
    assert touched is False


@pytest.mark.parametrize("field,value", [
    ("intent_sha256", "../escape"), ("aggregate_sha256", "A"*64),
    ("source_sha256", "f"*63), ("config_sha256", "g"*64), ("snapshot_id", -1),
])
def test_pointer_hash_and_snapshot_fields_are_strict(tmp_path: Path, field: str, value):
    result=_publish(tmp_path)
    pointer=json.loads(result.current_path.read_text())
    pointer[field]=value
    result.current_path.write_text(json.dumps(pointer))
    with pytest.raises(AnalyticsGateError):
        _read(tmp_path)


def test_missing_catalog_does_not_create_catalog_or_warehouse(tmp_path: Path):
    before = sorted(path.relative_to(tmp_path).as_posix() for path in tmp_path.rglob("*"))
    with pytest.raises(AnalyticsGateError, match="existing Iceberg"):
        read_current_aggregate(catalog_path=tmp_path/"missing.sqlite",warehouse_path=tmp_path/"warehouse",
            current_path=tmp_path/"current.json",lineage_dir=tmp_path/"lineage",
            rights_manifest_path=FIXTURES/"synthetic_observation_rights.json",
            profile_path=FIXTURES/"synthetic_observation_profile.json")
    assert not (tmp_path/"missing.sqlite").exists()
    assert not (tmp_path/"warehouse").exists()
    assert sorted(path.relative_to(tmp_path).as_posix() for path in tmp_path.rglob("*")) == before


def test_existing_empty_catalog_is_not_initialized_or_changed(tmp_path: Path):
    result = _publish(tmp_path / "published")
    empty_catalog = tmp_path / "empty.sqlite"
    empty_catalog.write_bytes(b"")
    before = empty_catalog.read_bytes()
    with pytest.raises(AnalyticsGateError):
        read_current_aggregate(catalog_path=empty_catalog, warehouse_path=result.warehouse_path,
            current_path=result.current_path, lineage_dir=result.lineage_path.parent,
            rights_manifest_path=FIXTURES / "synthetic_observation_rights.json",
            profile_path=FIXTURES / "synthetic_observation_profile.json")
    assert empty_catalog.read_bytes() == before == b""


@pytest.mark.parametrize("empty", [False, True])
def test_sqlite_preflight_connection_is_explicitly_closed(tmp_path: Path, monkeypatch, empty: bool):
    import eidos.analytics.query as query

    result = _publish(tmp_path)
    catalog_path = tmp_path / "empty.sqlite" if empty else result.catalog_path
    if empty:
        catalog_path.write_bytes(b"")
    opened = []
    real_connect = sqlite3.connect

    def tracking_connect(*args, **kwargs):
        connection = real_connect(*args, **kwargs)
        opened.append(connection)
        return connection

    monkeypatch.setattr(query.sqlite3, "connect", tracking_connect)
    if empty:
        with pytest.raises(AnalyticsGateError):
            query._readonly_catalog(catalog_path, result.warehouse_path)
    else:
        catalog = query._readonly_catalog(catalog_path, result.warehouse_path)
        catalog.engine.dispose()
    assert opened
    with pytest.raises(sqlite3.ProgrammingError, match="closed"):
        opened[0].execute("SELECT 1")


def test_catalog_engine_disposed_when_initialization_fails(tmp_path: Path, monkeypatch):
    import sqlalchemy
    from pyiceberg.catalog.sql import SqlCatalog

    import eidos.analytics.query as query

    result = _publish(tmp_path)

    class Engine:
        disposed = 0

        def dispose(self):
            self.disposed += 1

    engine = Engine()

    def fail_initialization(_self):
        raise RuntimeError("synthetic catalog initialization failure")

    monkeypatch.setattr(sqlalchemy, "create_engine", lambda *_args, **_kwargs: engine)
    monkeypatch.setattr(SqlCatalog, "_init_catalog", fail_initialization)
    with pytest.raises(AnalyticsGateError, match="catalog is unavailable"):
        query._readonly_catalog(result.catalog_path, result.warehouse_path)
    assert engine.disposed == 1


@pytest.mark.parametrize("stage", ["load", "snapshot", "summary", "scan", "schema", "success"])
def test_catalog_engine_disposed_for_every_read_stage(tmp_path: Path, monkeypatch, stage: str):
    from types import SimpleNamespace

    import pyarrow as pa

    import eidos.analytics.query as query

    result = _publish(tmp_path)
    real_catalog = query._readonly_catalog(result.catalog_path, result.warehouse_path)
    real_table = real_catalog.load_table("eidos_analytics.synthetic_observation_metrics")
    real_snapshot = real_table.snapshot_by_id(result.snapshot_id)
    valid_arrow = real_table.scan(snapshot_id=result.snapshot_id).to_arrow()
    real_catalog.engine.dispose()

    class Engine:
        disposed = 0

        def dispose(self):
            self.disposed += 1

    engine = Engine()

    class Table:
        def snapshot_by_id(self, _snapshot_id):
            if stage == "snapshot":
                return None
            if stage == "summary":
                return SimpleNamespace(summary={})
            return real_snapshot

        def scan(self, **_kwargs):
            if stage == "scan":
                raise RuntimeError("synthetic scan failure")
            arrow = pa.table({"unexpected": [1]}) if stage == "schema" else valid_arrow
            return SimpleNamespace(to_arrow=lambda: arrow)

    def load_table(_identifier):
        if stage == "load":
            raise RuntimeError("synthetic load failure")
        return Table()

    catalog = SimpleNamespace(engine=engine, load_table=load_table)
    monkeypatch.setattr(query, "_readonly_catalog", lambda *_args: catalog)
    if stage == "success":
        assert _read(tmp_path)["status"] == "available"
    else:
        with pytest.raises(AnalyticsGateError):
            _read(tmp_path)
    assert engine.disposed == 1


@pytest.mark.parametrize("kind,n,k,unknown", [
    ("no_data", 0, 0, 0),
    ("suppressed", 4, 0, 4),
    ("zero_k", 30, 0, 30),
])
def test_producer_digest_survives_arrow_roundtrip(kind: str, n: int, k: int, unknown: int):
    import pyarrow as pa

    import eidos.analytics.aggregation as aggregation
    from eidos.analytics.query import _producer_order

    profile = json.loads((FIXTURES / "synthetic_observation_profile.json").read_text())
    domain = [entry["id"] for entry in profile["dimension"]["value_domain"]]
    stats = {"N": n, "K": k, "undated": 0,
             "category_counts": {item: 0 for item in domain},
             "status_counts": {"known": 0, "unknown": unknown, "not_applicable": 0,
                               "missing_field": 0, "empty_value": 0}}
    producer_rows = aggregation._aggregate_rows(stats, profile)
    arrow_rows = pa.Table.from_pylist(producer_rows).to_pylist()
    canonical_rows = [{key: row[key] for key in (
        "metric_id", "period_start_utc", "period_end_utc", "dimension_id", "value",
        "value_state", "numerator", "denominator")} for row in arrow_rows]
    actual_hash = _aggregate_sha256(_producer_order(canonical_rows, domain))
    assert actual_hash == _aggregate_sha256(producer_rows)
    if kind == "zero_k":
        assert actual_hash == "e6482159fc94677fa258e731885c24e05541954d788ce961302c3c99ff45c00c"


def test_missing_iceberg_namespace_is_read_only(tmp_path: Path):
    result = _publish(tmp_path)
    with sqlite3.connect(result.catalog_path) as connection:
        connection.execute("DELETE FROM iceberg_namespace_properties WHERE namespace=?",
                           ("eidos_analytics",))
        connection.commit()
    before = result.catalog_path.read_bytes()
    warehouse_before = sorted(path.relative_to(tmp_path / "warehouse").as_posix()
                              for path in (tmp_path / "warehouse").rglob("*"))
    with pytest.raises(AnalyticsGateError):
        _read(tmp_path)
    assert result.catalog_path.read_bytes() == before
    assert sorted(path.relative_to(tmp_path / "warehouse").as_posix()
                  for path in (tmp_path / "warehouse").rglob("*")) == warehouse_before


def test_healthy_query_does_not_change_sqlite_catalog_or_warehouse(tmp_path: Path):
    result = _publish(tmp_path)
    catalog_before = result.catalog_path.read_bytes()
    warehouse_before = {
        path.relative_to(result.warehouse_path).as_posix(): path.read_bytes()
        for path in result.warehouse_path.rglob("*") if path.is_file()
    }
    _read(tmp_path)
    _read(tmp_path, metric_id="K")
    assert result.catalog_path.read_bytes() == catalog_before
    assert {
        path.relative_to(result.warehouse_path).as_posix(): path.read_bytes()
        for path in result.warehouse_path.rglob("*") if path.is_file()
    } == warehouse_before


@pytest.mark.parametrize("metric_id,field", [
    ("N", "value"), ("K", "value"), ("known_coverage_percent", "denominator"),
])
def test_complete_intent_checksum_rejects_numeric_tampering_before_filter(
    tmp_path: Path, monkeypatch, metric_id: str, field: str,
):
    from types import SimpleNamespace

    import pyarrow as pa

    import eidos.analytics.query as query

    result = _publish(tmp_path)
    catalog = query._readonly_catalog(result.catalog_path, result.warehouse_path)
    table = catalog.load_table("eidos_analytics.synthetic_observation_metrics")
    snapshot = table.snapshot_by_id(result.snapshot_id)
    rows = table.scan(snapshot_id=result.snapshot_id).to_arrow().to_pylist()
    row = next(row for row in rows if row["metric_id"] == metric_id)
    row[field] = (row[field] or 0) + 1
    arrow = pa.Table.from_pylist(rows)
    fake_table = SimpleNamespace(snapshot_by_id=lambda _sid: snapshot,
        scan=lambda **_kwargs: SimpleNamespace(to_arrow=lambda: arrow))
    monkeypatch.setattr(query, "_readonly_catalog", lambda *_args: SimpleNamespace(
        load_table=lambda _identifier: fake_table))
    with pytest.raises(AnalyticsGateError, match="checksum"):
        read_current_aggregate(catalog_path=result.catalog_path, warehouse_path=result.warehouse_path,
            current_path=result.current_path, lineage_dir=result.lineage_path.parent,
            rights_manifest_path=FIXTURES / "synthetic_observation_rights.json",
            profile_path=FIXTURES / "synthetic_observation_profile.json", metric_id="K")


def test_unapproved_aggregate_row_is_rejected(tmp_path: Path, monkeypatch):
    from types import SimpleNamespace

    import pyarrow as pa

    import eidos.analytics.query as query
    result=_publish(tmp_path)
    real_catalog=query._readonly_catalog(result.catalog_path,result.warehouse_path)
    real_table=real_catalog.load_table("eidos_analytics.synthetic_observation_metrics")
    snapshot=real_table.snapshot_by_id(result.snapshot_id)
    rows=real_table.scan(snapshot_id=result.snapshot_id).to_arrow().to_pylist()
    rows.append({**rows[0],"metric_id":"unexpected_raw_id"})
    arrow=pa.Table.from_pylist(rows)
    fake_table=SimpleNamespace(snapshot_by_id=lambda _sid:snapshot,
        scan=lambda **_kwargs:SimpleNamespace(to_arrow=lambda:arrow))
    monkeypatch.setattr(query,"_readonly_catalog",lambda *_args:SimpleNamespace(
        load_table=lambda _identifier:fake_table))
    with pytest.raises(AnalyticsGateError,match="frozen M2 domain"):
        _read(tmp_path)


def test_approved_metadata_symlink_is_rejected_before_read(tmp_path: Path):
    rights_link=tmp_path/"rights-link.json"
    rights_link.symlink_to(FIXTURES/"synthetic_observation_rights.json")
    result=_publish(tmp_path/"publish")
    with pytest.raises(AnalyticsGateError,match="approved"):
        read_current_aggregate(catalog_path=result.catalog_path,warehouse_path=result.warehouse_path,
            current_path=result.current_path,lineage_dir=result.lineage_path.parent,
            rights_manifest_path=rights_link,profile_path=FIXTURES/"synthetic_observation_profile.json")
