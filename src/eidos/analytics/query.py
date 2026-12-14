"""Authenticated read-only access to the current approved synthetic M2 aggregate."""

from __future__ import annotations

from hashlib import sha256
import json
from pathlib import Path
import re
from typing import Any

from .aggregation import (
    DUCKDB_REQUIRED_VERSION,
    AnalyticsGateError, M2_PROFILE_ID, M2_PROFILE_V2_ID,
    M2_PROFILE_SHA256, M2_PROFILE_V2_SHA256,
    _APPROVED_INPUTS, _assert_regular_fixture_file, _lexical_absolute,
    _load_profile, _source_from_binding, _strict_json_object,
)
from .iceberg import ICEBERG_IDENTIFIER, _catalog
from .rights import evaluate_rights

_SHA256 = re.compile(r"^[0-9a-f]{64}$")
_METRIC_IDS = {"N", "K", "known_coverage_percent", "category_count",
               "category_share_percent", "category_status_count", "undated_units"}
_VALUE_STATES = {"observed", "observed_zero", "suppressed", "no_data"}
_STATUS_DIMENSIONS = {"known", "unknown", "not_applicable", "missing_field", "empty_value"}


class AnalyticsFilterError(ValueError):
    """The requested metric or dimension is outside the pinned M2 profile."""


def read_current_aggregate(*, catalog_path: Path, warehouse_path: Path,
                           current_path: Path, lineage_dir: Path,
                           rights_manifest_path: Path, profile_path: Path,
                           metric_id: str | None = None,
                           dimension_id: str | None = None) -> dict[str, Any]:
    """Verify the pointer/snapshot/rights lineage and return aggregate rows only."""
    try:
        approved_pair = next((item for item in _APPROVED_INPUTS.values()
            if _lexical_absolute(rights_manifest_path) == _lexical_absolute(item["rights"])
            and _lexical_absolute(profile_path) == _lexical_absolute(item["profile"])), None)
        if approved_pair is None:
            raise AnalyticsGateError("configured rights/profile pair is not approved")
        _assert_regular_fixture_file(rights_manifest_path, approved_pair["rights"], "rights manifest")
        _assert_regular_fixture_file(profile_path, approved_pair["profile"], "M2 profile")
        if (not catalog_path.is_file() or catalog_path.is_symlink()
                or not warehouse_path.is_dir() or warehouse_path.is_symlink()):
            raise AnalyticsGateError("existing Iceberg catalog and warehouse are required")
        current = _strict_json_object(current_path.read_bytes(), "current pointer")
        if set(current) != {"pointer_version", "table_identifier", "snapshot_id", "intent_sha256",
                            "aggregate_sha256", "source_sha256", "config_sha256"}:
            raise AnalyticsGateError("current pointer fields are invalid")
        if (current["pointer_version"] != "eidos-iceberg-current-v1"
                or current["table_identifier"] != ICEBERG_IDENTIFIER
                or type(current["snapshot_id"]) is not int or current["snapshot_id"] <= 0
                or any(not isinstance(current.get(key), str) or not _SHA256.fullmatch(current[key])
                       for key in ("intent_sha256", "aggregate_sha256", "source_sha256", "config_sha256"))):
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
                or lineage.get("m2_profile_version") != profile.get("profile_version")
                or lineage.get("m2_contract_version") != profile.get("contract_version")
                or lineage.get("duckdb_version") != DUCKDB_REQUIRED_VERSION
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
        arrow_rows = table.scan(snapshot_id=current["snapshot_id"]).to_arrow()
        expected_fields = {"metric_id", "period_start_utc", "period_end_utc", "dimension_id",
                           "value", "value_state", "numerator", "denominator", "intent_sha256"}
        if set(arrow_rows.column_names) != expected_fields:
            raise AnalyticsGateError("Iceberg aggregate schema is unsupported")
        rows = arrow_rows.to_pylist()
        selected = [row for row in rows if row.get("intent_sha256") == current["intent_sha256"]]
        if not selected or any(current["intent_sha256"] != row.get("intent_sha256") for row in selected):
            raise AnalyticsGateError("current intent has no aggregate rows")
        aggregate_rows = [{key: row[key] for key in (
            "metric_id", "period_start_utc", "period_end_utc", "dimension_id", "value",
            "value_state", "numerator", "denominator")} for row in selected]
        domains = {item["id"] for item in profile["dimension"]["value_domain"]}
        valid_dimensions = domains | {"all", "undated", "known", "unknown", "not_applicable",
                                      "missing_field", "empty_value"}
        profile_period = profile["period"]
        if metric_id is not None and metric_id not in _METRIC_IDS:
            raise AnalyticsFilterError("metric_id is outside the frozen M2 profile")
        if dimension_id is not None and dimension_id not in valid_dimensions:
            raise AnalyticsFilterError("dimension_id is outside the frozen M2 profile")
        valid_keys: set[tuple[str, str]] = set()
        for row in aggregate_rows:
            metric, dimension = row["metric_id"], row["dimension_id"]
            if metric not in _METRIC_IDS or dimension not in valid_dimensions or row["value_state"] not in _VALUE_STATES:
                raise AnalyticsGateError("aggregate row is outside the frozen M2 domain")
            valid_metric_dimension = (
                (metric in {"N", "K", "known_coverage_percent"} and dimension == "all")
                or (metric in {"category_count", "category_share_percent"} and dimension in domains)
                or (metric == "category_status_count" and dimension in _STATUS_DIMENSIONS)
                or (metric == "undated_units" and dimension == "undated")
            )
            if not valid_metric_dimension:
                raise AnalyticsGateError("aggregate metric/dimension pair is invalid")
            if (row["period_start_utc"] != profile_period["start"]
                    or row["period_end_utc"] != profile_period["end"]):
                raise AnalyticsGateError("aggregate period differs from the frozen M2 profile")
            key = (metric, dimension)
            if key in valid_keys:
                raise AnalyticsGateError("duplicate current aggregate row")
            valid_keys.add(key)
            if row["value_state"] in {"suppressed", "no_data"} and row["value"] is not None:
                raise AnalyticsGateError("suppressed or no_data metric exposes a value")
            if any(row[field] is not None and (isinstance(row[field], bool)
                    or not isinstance(row[field], (int, float)))
                   for field in ("value", "numerator", "denominator")):
                raise AnalyticsGateError("aggregate metric contains a nonnumeric value")
        expected_keys = {("N", "all"), ("K", "all"), ("known_coverage_percent", "all")}
        n_row = next((row for row in aggregate_rows if row["metric_id"] == "N" and row["dimension_id"] == "all"), None)
        if n_row is None:
            raise AnalyticsGateError("aggregate N metric is missing")
        if n_row["value_state"] != "no_data":
            expected_keys.update((metric, dimension) for metric in ("category_count", "category_share_percent")
                                 for dimension in domains)
            expected_keys.update(("category_status_count", dimension) for dimension in _STATUS_DIMENSIONS)
        if any(row["metric_id"] == "undated_units" for row in aggregate_rows):
            expected_keys.add(("undated_units", "undated"))
        if valid_keys != expected_keys:
            raise AnalyticsGateError("aggregate rows are incomplete for the frozen M2 profile")
        filtered_rows = [row for row in aggregate_rows
                         if (metric_id is None or row["metric_id"] == metric_id)
                         and (dimension_id is None or row["dimension_id"] == dimension_id)]
        return {"status": "available", "profile": profile_id,
                "profile_version": lineage["m2_profile_version"],
                "source_id": lineage["source_id"], "source_revision": lineage["source_revision"],
                "rights_manifest_version": lineage["rights_manifest_version"],
                "contract_version": lineage["m2_contract_version"],
                "m4_manifest_sha256": lineage["rights_manifest_sha256"],
                "aggregate_sha256": current["aggregate_sha256"],
                "filters": {"metric_id": metric_id, "dimension_id": dimension_id},
                "code_version": lineage["code_version"], "duckdb_version": lineage["duckdb_version"],
                "metrics": filtered_rows}
    except AnalyticsGateError:
        raise
    except AnalyticsFilterError:
        raise
    except (OSError, KeyError, TypeError, ValueError, json.JSONDecodeError) as exc:
        raise AnalyticsGateError("current analytics aggregate is unavailable or invalid") from exc
