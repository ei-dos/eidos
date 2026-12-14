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
        evaluated_at=NOW, code_version="e63-test", config_sha256=("b" if v2 else "a") * 64,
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
    assert one["intent_sha256"] == first.intent_sha256
    assert all("analysis_unit_id" not in row and "source_id" not in row for row in one["metrics"])
    assert any(row["value_state"] == "suppressed" for row in one["metrics"])
    second = _publish(tmp_path, v2=True)
    two = _read(tmp_path, v2=True)
    assert two["intent_sha256"] == second.intent_sha256
    assert two["profile"] == "synthetic-observation-profile-v2"
    assert all("analysis_unit_id" not in row for row in two["metrics"])
    assert one["intent_sha256"] != two["intent_sha256"]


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
