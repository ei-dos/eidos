"""Authenticated read-only access to the current approved synthetic M2 aggregate."""

from __future__ import annotations

from hashlib import sha256
import json
from pathlib import Path
from typing import Any

from .aggregation import (
    AnalyticsGateError, M2_PROFILE_ID, M2_PROFILE_V2_ID,
    M2_PROFILE_SHA256, M2_PROFILE_V2_SHA256,
    _load_profile, _source_from_binding, _strict_json_object,
)
from .iceberg import ICEBERG_IDENTIFIER, _catalog
from .rights import evaluate_rights


def read_current_aggregate(*, catalog_path: Path, warehouse_path: Path,
                           current_path: Path, lineage_dir: Path,
                           rights_manifest_path: Path, profile_path: Path) -> dict[str, Any]:
    """Verify the pointer/snapshot/rights lineage and return aggregate rows only."""
    try:
        current = _strict_json_object(current_path.read_bytes(), "current pointer")
        if set(current) != {"pointer_version", "table_identifier", "snapshot_id", "intent_sha256",
                            "aggregate_sha256", "source_sha256", "config_sha256"}:
            raise AnalyticsGateError("current pointer fields are invalid")
        if (current["pointer_version"] != "eidos-iceberg-current-v1"
                or current["table_identifier"] != ICEBERG_IDENTIFIER
                or type(current["snapshot_id"]) is not int):
            raise AnalyticsGateError("current pointer identity is invalid")
        lineage_path = lineage_dir / f"{current['intent_sha256']}.json"
        lineage_bytes = lineage_path.read_bytes()
        lineage = _strict_json_object(lineage_bytes, "Iceberg lineage")
        if (lineage.get("lineage_version") != "eidos-iceberg-lineage-v1"
                or lineage.get("iceberg_identifier") != ICEBERG_IDENTIFIER
                or lineage.get("iceberg_snapshot_id") != current["snapshot_id"]
                or lineage.get("intent_sha256") != current["intent_sha256"]
                or lineage.get("aggregate_sha256") != current["aggregate_sha256"]
                or lineage.get("source_sha256") != current["source_sha256"]
                or lineage.get("config_sha256") != current["config_sha256"]):
            raise AnalyticsGateError("current pointer and lineage disagree")
        profile_bytes = profile_path.read_bytes()
        profile = _load_profile(profile_bytes)
        profile_id = profile["profile_id"]
        approved_profile_sha = {M2_PROFILE_ID: M2_PROFILE_SHA256,
                                M2_PROFILE_V2_ID: M2_PROFILE_V2_SHA256}.get(profile_id)
        if (approved_profile_sha is None
                or lineage.get("m2_profile_id") != profile_id
                or lineage.get("m2_profile_sha256") != approved_profile_sha
                or sha256(profile_bytes).hexdigest() != approved_profile_sha):
            raise AnalyticsGateError("M2 profile lineage is unavailable")
        binding = profile["rights_binding"]
        if any(lineage.get(key) != binding.get(key) for key in (
            "source_id", "source_revision", "source_sha256", "rights_manifest_version",
            "rights_manifest_sha256", "terms_id", "terms_version")):
            raise AnalyticsGateError("M4 rights/source binding differs from lineage")
        rights_bytes = rights_manifest_path.read_bytes()
        if sha256(rights_bytes).hexdigest() != binding["rights_manifest_sha256"]:
            raise AnalyticsGateError("M4 rights manifest checksum differs from profile")
        decision = evaluate_rights(rights_bytes, expected_source=_source_from_binding(binding),
                                   evaluated_at=__import__("datetime").datetime.now(
                                       __import__("datetime").timezone.utc),
                                   expected_manifest_sha256=binding["rights_manifest_sha256"])
        if not decision.read_transform.allowed or not decision.local_publication.allowed:
            raise AnalyticsGateError("M4 rights no longer authorize aggregate access")

        catalog = _catalog(catalog_path, warehouse_path)
        if not catalog.table_exists(ICEBERG_IDENTIFIER):
            raise AnalyticsGateError("Iceberg aggregate table is unavailable")
        table = catalog.load_table(ICEBERG_IDENTIFIER)
        snapshot = table.snapshot_by_id(current["snapshot_id"])
        if snapshot is None:
            raise AnalyticsGateError("current snapshot is absent")
        summary = snapshot.summary or {}
        expected_summary = {
            "eidos.intent_sha256": current["intent_sha256"],
            "eidos.aggregate_sha256": current["aggregate_sha256"],
            "eidos.source_sha256": current["source_sha256"],
            "eidos.m2_profile_sha256": approved_profile_sha,
            "eidos.config_sha256": current["config_sha256"],
            "eidos.code_version": lineage.get("code_version"),
        }
        if any(summary.get(key) != value for key, value in expected_summary.items()):
            raise AnalyticsGateError("Iceberg snapshot metadata conflicts with pointer")
        rows = table.scan(snapshot_id=current["snapshot_id"]).to_arrow().to_pylist()
        selected = [row for row in rows if row.get("intent_sha256") == current["intent_sha256"]]
        if not selected or any(current["intent_sha256"] != row.get("intent_sha256") for row in selected):
            raise AnalyticsGateError("current intent has no aggregate rows")
        aggregate_rows = [{key: row[key] for key in (
            "metric_id", "period_start_utc", "period_end_utc", "dimension_id", "value",
            "value_state", "numerator", "denominator")} for row in selected]
        if set(aggregate_rows[0]) != {"metric_id", "period_start_utc", "period_end_utc", "dimension_id",
                                      "value", "value_state", "numerator", "denominator"}:
            raise AnalyticsGateError("aggregate schema is unsupported")
        return {"status": "available", "profile": profile_id,
                "profile_version": lineage["m2_profile_version"],
                "source_id": lineage["source_id"], "source_revision": lineage["source_revision"],
                "rights_manifest_version": lineage["rights_manifest_version"],
                "contract_version": lineage["m2_contract_version"],
                "intent_sha256": current["intent_sha256"], "snapshot_id": current["snapshot_id"],
                "aggregate_sha256": current["aggregate_sha256"], "code_version": lineage["code_version"],
                "config_sha256": lineage["config_sha256"], "duckdb_version": lineage["duckdb_version"],
                "metrics": aggregate_rows}
    except AnalyticsGateError:
        raise
    except (OSError, KeyError, TypeError, ValueError, json.JSONDecodeError) as exc:
        raise AnalyticsGateError("current analytics aggregate is unavailable or invalid") from exc
