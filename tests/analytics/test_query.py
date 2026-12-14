from __future__ import annotations

from datetime import datetime, timezone
import json
from pathlib import Path

import pytest

pytest.importorskip("pyiceberg")
pytest.importorskip("pyarrow")

from eidos.analytics.aggregation import AnalyticsGateError
from eidos.analytics.iceberg import run_iceberg_aggregation
from eidos.analytics.query import read_current_aggregate


ROOT = Path(__file__).parent
FIXTURES = ROOT / "fixtures"
NOW = datetime(2026, 12, 14, 8, tzinfo=timezone.utc)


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


def _read(root: Path, v2: bool = False):
    suffix = "_v2" if v2 else ""
    return read_current_aggregate(
        catalog_path=root / "catalog.sqlite", warehouse_path=root / "warehouse",
        current_path=root / "current.json", lineage_dir=root / "lineage",
        rights_manifest_path=FIXTURES / f"synthetic_observation_rights{suffix}.json",
        profile_path=FIXTURES / f"synthetic_observation_profile{suffix}.json",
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
    import pyarrow as pa
    from types import SimpleNamespace
    import eidos.analytics.query as query
    result = _publish(tmp_path)
    catalog = query._catalog(result.catalog_path, result.warehouse_path)
    table = catalog.load_table("eidos_analytics.synthetic_observation_metrics")
    snapshot = table.snapshot_by_id(result.snapshot_id)
    rows = table.scan(snapshot_id=result.snapshot_id).to_arrow().to_pylist()
    for row in rows:
        if row["metric_id"] == "K":
            row["value"] = 0
            row["value_state"] = "observed_zero"
        elif row["metric_id"] == "category_count":
            row["value"] = 0
            row["value_state"] = "observed_zero"
        elif row["metric_id"] == "category_share_percent":
            row["value"] = None
            row["value_state"] = "no_data"
    arrow = pa.Table.from_pylist(rows)
    fake_table = SimpleNamespace(snapshot_by_id=lambda _sid: snapshot,
        scan=lambda **_kwargs: SimpleNamespace(to_arrow=lambda: arrow))
    monkeypatch.setattr(query, "_catalog", lambda *_args: SimpleNamespace(
        table_exists=lambda _identifier: True, load_table=lambda _identifier: fake_table))
    result = _read(tmp_path)
    assert next(row for row in result["metrics"] if row["metric_id"] == "N")["value"] > 0
    assert next(row for row in result["metrics"] if row["metric_id"] == "K")["value"] == 0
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
    with pytest.raises(AnalyticsGateError, match="existing Iceberg"):
        read_current_aggregate(catalog_path=tmp_path/"missing.sqlite",warehouse_path=tmp_path/"warehouse",
            current_path=tmp_path/"current.json",lineage_dir=tmp_path/"lineage",
            rights_manifest_path=FIXTURES/"synthetic_observation_rights.json",
            profile_path=FIXTURES/"synthetic_observation_profile.json")
    assert not (tmp_path/"missing.sqlite").exists()
    assert not (tmp_path/"warehouse").exists()


def test_unapproved_aggregate_row_is_rejected(tmp_path: Path, monkeypatch):
    import pyarrow as pa
    from types import SimpleNamespace
    import eidos.analytics.query as query
    result=_publish(tmp_path)
    real_catalog=query._catalog(result.catalog_path,result.warehouse_path)
    real_table=real_catalog.load_table("eidos_analytics.synthetic_observation_metrics")
    snapshot=real_table.snapshot_by_id(result.snapshot_id)
    rows=real_table.scan(snapshot_id=result.snapshot_id).to_arrow().to_pylist()
    rows.append({**rows[0],"metric_id":"unexpected_raw_id"})
    arrow=pa.Table.from_pylist(rows)
    fake_table=SimpleNamespace(snapshot_by_id=lambda _sid:snapshot,
        scan=lambda **_kwargs:SimpleNamespace(to_arrow=lambda:arrow))
    monkeypatch.setattr(query,"_catalog",lambda *_args:SimpleNamespace(
        table_exists=lambda _identifier:True,load_table=lambda _identifier:fake_table))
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
