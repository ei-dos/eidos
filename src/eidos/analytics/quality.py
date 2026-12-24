"""Freshness and aggregate quality decisions without publication side effects."""
from __future__ import annotations

import math
from datetime import datetime, timezone
from typing import Any

from .calculation import (
    _aggregate_rows,
)
from .contracts import (
    _OUTPUT_COLUMNS,
    M6_FRESHNESS_SIDECAR_SHA256,
    QUALITY_CONTRACT_VERSION,
    AnalyticsInputError,
    AnalyticsQualityFailure,
    _PreparedAggregate,
)


def _resolve_freshness_reference(
    *,
    data_interval_end: datetime | None,
    logical_date: datetime | None,
) -> tuple[datetime, str]:
    """Use the immutable Airflow interval end or schedule=None logical date."""
    value = data_interval_end if data_interval_end is not None else logical_date
    kind = "data_interval_end" if data_interval_end is not None else "logical_date"
    if value is None:
        raise AnalyticsQualityFailure("freshness_reference_missing", {
            "quality_contract_version": QUALITY_CONTRACT_VERSION,
            "passed": False,
            "reason_code": "freshness_reference_missing",
        })
    try:
        parsed = value if isinstance(value, datetime) else datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError as exc:
        raise AnalyticsQualityFailure("freshness_reference_invalid", {
            "quality_contract_version": QUALITY_CONTRACT_VERSION,
            "passed": False,
            "reason_code": "freshness_reference_invalid",
        }) from exc
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise AnalyticsQualityFailure("freshness_reference_invalid", {
            "quality_contract_version": QUALITY_CONTRACT_VERSION,
            "passed": False,
            "reason_code": "freshness_reference_invalid",
        })
    return parsed.astimezone(timezone.utc), kind

def _quality_report(
    prepared: _PreparedAggregate,
    *,
    freshness_reference: datetime,
    freshness_reference_kind: str,
) -> dict[str, Any]:
    """Run deterministic schema, relationship, M2, and freshness checks."""
    frozen_at = prepared.freshness_record["frozen_at_utc"]
    reference = freshness_reference.astimezone(timezone.utc)
    max_age = prepared.freshness_record["max_age_seconds"]
    if reference < frozen_at:
        reason = "release_frozen_after_run_reference"
    elif (reference - frozen_at).total_seconds() > max_age:
        reason = "release_stale_at_run_reference"
    else:
        reason = None
    if reason:
        raise AnalyticsQualityFailure(reason, {
            "quality_contract_version": QUALITY_CONTRACT_VERSION,
            "passed": False,
            "reason_code": reason,
            "source_sha256": prepared.freshness_record["source_sha256"],
            "rights_manifest_sha256": prepared.freshness_record["rights_manifest_sha256"],
            "m2_profile_sha256": prepared.freshness_record["m2_profile_sha256"],
            "freshness_sidecar_sha256": M6_FRESHNESS_SIDECAR_SHA256,
            "frozen_at": frozen_at.isoformat().replace("+00:00", "Z"),
            "freshness_reference": reference.isoformat().replace("+00:00", "Z"),
            "freshness_reference_kind": freshness_reference_kind,
            "max_age_seconds": max_age,
        })

    # Regenerate expected M2 rows from the independent Python and DuckDB
    # statistics. Exact equality covers schema, null states, keys, N/K
    # denominators, suppression, and deterministic aggregate reproduction.
    expected_rows = _aggregate_rows(prepared.statistics, prepared.profile)
    if prepared.rows != expected_rows:
        raise AnalyticsQualityFailure("aggregate_regeneration_mismatch", {
            "quality_contract_version": QUALITY_CONTRACT_VERSION,
            "passed": False,
            "reason_code": "aggregate_regeneration_mismatch",
        })
    stats = prepared.statistics
    if (type(stats.get("N")) is not int or type(stats.get("K")) is not int
            or stats["N"] < stats["K"] or stats["K"] != stats["status_counts"].get("known")
            or prepared.source_row_count < stats["N"] + stats["undated"]):
        raise AnalyticsQualityFailure("source_aggregate_relationship_invalid", {
            "quality_contract_version": QUALITY_CONTRACT_VERSION,
            "passed": False,
            "reason_code": "source_aggregate_relationship_invalid",
        })
    row_by_key = {(row["metric_id"], row["dimension_id"]): row for row in prepared.rows}
    coverage = row_by_key.get(("known_coverage_percent", "all"))
    if (coverage is None or (coverage["value"] is not None
            and (coverage["numerator"] != stats["K"] or coverage["denominator"] != stats["N"]))):
        raise AnalyticsQualityFailure("m2_denominator_relationship_invalid", {
            "quality_contract_version": QUALITY_CONTRACT_VERSION,
            "passed": False,
            "reason_code": "m2_denominator_relationship_invalid",
        })
    for row in prepared.rows:
        if row["metric_id"] == "category_share_percent" and row["value"] is not None:
            if row["denominator"] != stats["K"]:
                raise AnalyticsQualityFailure("m2_denominator_relationship_invalid", {
                    "quality_contract_version": QUALITY_CONTRACT_VERSION,
                    "passed": False,
                    "reason_code": "m2_denominator_relationship_invalid",
                })
    keys: set[tuple[str, str, str, str]] = set()
    for row in prepared.rows:
        if set(row) != set(_OUTPUT_COLUMNS):
            reason = "aggregate_schema_invalid"
            break
        if any(not isinstance(row[field], str) or not row[field].strip()
               for field in ("metric_id", "period_start_utc", "period_end_utc", "dimension_id")):
            reason = "aggregate_required_value_null"
            break
        key = (row["metric_id"], row["period_start_utc"], row["period_end_utc"], row["dimension_id"])
        if key in keys:
            reason = "aggregate_key_not_unique"
            break
        keys.add(key)
        if row["value_state"] not in {"observed", "observed_zero", "suppressed", "no_data"}:
            reason = "aggregate_value_state_invalid"
            break
        for column in ("value", "numerator", "denominator"):
            value = row[column]
            if value is not None and (type(value) not in (int, float) or not math.isfinite(value)):
                reason = "aggregate_numeric_type_invalid"
                break
        else:
            continue
        break
    else:
        reason = None
    if reason:
        raise AnalyticsQualityFailure(reason, {
            "quality_contract_version": QUALITY_CONTRACT_VERSION,
            "passed": False,
            "reason_code": reason,
        })
    return {
        "quality_contract_version": QUALITY_CONTRACT_VERSION,
        "passed": True,
        "source_row_count": prepared.source_row_count,
        "counted_unit_count": prepared.statistics["N"] + prepared.statistics["undated"],
        "aggregate_row_count": len(prepared.rows),
        "N": prepared.statistics["N"],
        "K": prepared.statistics["K"],
        "denominator_contract": "N=eligible_units;K=known_category_units",
        "freshness_reference": reference.isoformat().replace("+00:00", "Z"),
        "freshness_reference_kind": freshness_reference_kind,
        "frozen_at": frozen_at.isoformat().replace("+00:00", "Z"),
        "source_sha256": prepared.freshness_record["source_sha256"],
        "rights_manifest_sha256": prepared.freshness_record["rights_manifest_sha256"],
        "m2_profile_sha256": prepared.freshness_record["m2_profile_sha256"],
        "freshness_sidecar_sha256": M6_FRESHNESS_SIDECAR_SHA256,
        "max_age_seconds": max_age,
    }

def _input_quality_reason(error: AnalyticsInputError) -> str:
    """Map validation failures to bounded reason codes without storing messages."""
    message = str(error)
    if "duplicate analysis unit has conflicting values" in message:
        return "duplicate_analysis_unit_conflict"
    if "analysis unit ID" in message:
        return "analysis_unit_key_invalid"
    if "eligibility must" in message:
        return "eligibility_type_invalid"
    if "synthetic unit fields" in message or "records must be an array" in message:
        return "source_schema_invalid"
    if "source release does not match" in message:
        return "source_release_schema_invalid"
    return "source_schema_or_relationship_invalid"
