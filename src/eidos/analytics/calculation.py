"""Normalized units, independent statistics, suppression and aggregate rows."""
from __future__ import annotations

import json
from collections import Counter
from datetime import datetime, timezone
from typing import Any

from .contracts import (
    _SOURCE_ID,
    _STATUSES,
    DUCKDB_REQUIRED_VERSION,
    K_MIN,
    AnalyticsGateError,
    AnalyticsInputError,
    _Unit,
)
from .source_profile import (
    _period,
)


def _category_status(record: dict[str, Any], profile: dict[str, Any]) -> tuple[str, str | None]:
    field = profile["dimension"]["field"]
    domain = {entry["value"]: entry["id"] for entry in profile["dimension"]["value_domain"]}
    if field not in record:
        return "missing_field", None
    value = record[field]
    if value is None or value == profile["dimension"]["not_applicable_value"]:
        return "not_applicable", None
    if isinstance(value, str) and not value.strip():
        return "empty_value", None
    if value == profile["dimension"]["unknown_value"]:
        return "unknown", None
    if isinstance(value, str) and value in domain:
        return "known", domain[value]
    return "unknown", None

def _normalize_units(records: Any, profile: dict[str, Any]) -> list[_Unit]:
    if not isinstance(records, list):
        raise AnalyticsInputError("synthetic release records must be an array")
    start, end = _period(profile)
    id_field = profile["analysis_unit_id_field"]
    eligible_field = profile["eligibility_field"]
    time_field = profile["event_time_field"]
    allowed_fields = {id_field, eligible_field, time_field, profile["dimension"]["field"]}
    seen: dict[str, str] = {}
    units: list[_Unit] = []

    for record in records:
        if not isinstance(record, dict) or set(record) - allowed_fields:
            raise AnalyticsInputError("synthetic unit fields do not match the M2 profile")
        unit_id = record.get(id_field)
        if not isinstance(unit_id, str) or not _SOURCE_ID.fullmatch(unit_id):
            raise AnalyticsInputError("analysis unit ID is not an invented fixture ID")
        if type(record.get(eligible_field)) is not bool:
            raise AnalyticsInputError("eligibility must be an explicit boolean")
        fingerprint = json.dumps(record, sort_keys=True, separators=(",", ":"))
        previous = seen.get(unit_id)
        if previous is not None:
            if previous != fingerprint:
                raise AnalyticsInputError("duplicate analysis unit has conflicting values")
            continue
        seen[unit_id] = fingerprint
        if not record[eligible_field]:
            continue

        raw_time = record.get(time_field)
        try:
            event_time = datetime.fromisoformat(raw_time.replace("Z", "+00:00"))
            if event_time.tzinfo is None or event_time.utcoffset() is None:
                raise ValueError("timezone is required")
            event_time = event_time.astimezone(timezone.utc)
        except (AttributeError, TypeError, ValueError):
            units.append(_Unit(unit_id, "undated", None, "undated"))
            continue
        if not start <= event_time < end:
            continue
        category_status, dimension_id = _category_status(record, profile)
        units.append(_Unit(unit_id, category_status, dimension_id, "timed"))
    return units

def _statistics(units: list[_Unit], profile: dict[str, Any]) -> dict[str, Any]:
    timed = [unit for unit in units if unit.disposition == "timed"]
    undated = [unit for unit in units if unit.disposition == "undated"]
    status_counts = Counter(unit.category_status for unit in timed)
    observed_category_counts = Counter(
        unit.dimension_id for unit in timed if unit.category_status == "known"
    )
    category_counts = {
        entry["id"]: observed_category_counts.get(entry["id"], 0)
        for entry in profile["dimension"]["value_domain"]
    }
    return {
        "N": len(timed),
        "K": status_counts.get("known", 0),
        "status_counts": {status: status_counts.get(status, 0) for status in _STATUSES},
        "category_counts": dict(category_counts),
        "undated": len(undated),
    }

def _duckdb_statistics(units: list[_Unit], profile: dict[str, Any]) -> tuple[dict[str, Any], str]:
    import duckdb

    if duckdb.__version__ != DUCKDB_REQUIRED_VERSION:
        raise AnalyticsGateError(f"DuckDB {DUCKDB_REQUIRED_VERSION} is required for this profile")
    with duckdb.connect(":memory:") as connection:
        connection.execute(
            "CREATE TABLE units (analysis_unit_id VARCHAR, disposition VARCHAR, "
            "category_status VARCHAR, dimension_id VARCHAR)"
        )
        connection.executemany(
            "INSERT INTO units VALUES (?, ?, ?, ?)",
            [(u.unit_id, u.disposition, u.category_status, u.dimension_id) for u in units],
        )
        n, k, undated = connection.execute(
            "SELECT count(DISTINCT analysis_unit_id) FILTER (WHERE disposition='timed'), "
            "count(DISTINCT analysis_unit_id) FILTER (WHERE disposition='timed' AND category_status='known'), "
            "count(DISTINCT analysis_unit_id) FILTER (WHERE disposition='undated') FROM units"
        ).fetchone()
        state_counts = dict(connection.execute(
            "SELECT category_status, count(DISTINCT analysis_unit_id) "
            "FROM units WHERE disposition='timed' GROUP BY category_status"
        ).fetchall())
        domain = profile["dimension"]["value_domain"]
        connection.execute("CREATE TEMP TABLE domain (dimension_id VARCHAR)")
        connection.executemany("INSERT INTO domain VALUES (?)", [(item["id"],) for item in domain])
        category_counts = dict(connection.execute(
            "SELECT domain.dimension_id, count(DISTINCT units.analysis_unit_id) "
            "FROM domain LEFT JOIN units ON units.dimension_id=domain.dimension_id "
            "AND units.disposition='timed' GROUP BY domain.dimension_id"
        ).fetchall())
    return ({
        "N": n,
        "K": k,
        "status_counts": {status: state_counts.get(status, 0) for status in _STATUSES},
        "category_counts": category_counts,
        "undated": undated,
    }, duckdb.__version__)

def _metric_row(
    metric_id: str,
    period: dict[str, Any],
    dimension_id: str,
    value: int | float | None,
    state: str,
    numerator: int | float | None = None,
    denominator: int | float | None = None,
) -> dict[str, Any]:
    return {
        "metric_id": metric_id,
        "period_start_utc": period["start"],
        "period_end_utc": period["end"],
        "dimension_id": dimension_id,
        "value": value,
        "value_state": state,
        "numerator": numerator,
        "denominator": denominator,
    }

def _suppress_small_children(counts: dict[str, int]) -> set[str]:
    suppressed = {key for key, value in counts.items() if 0 < value < K_MIN}
    if len(suppressed) == 1:
        candidates = [key for key in counts if key not in suppressed]
        if candidates:
            suppressed.add(min(candidates, key=lambda key: (counts[key], key)))
    return suppressed

def _aggregate_rows(stats: dict[str, Any], profile: dict[str, Any]) -> list[dict[str, Any]]:
    period = profile["period"]
    n, k = stats["N"], stats["K"]
    undated_row = None
    if stats["undated"]:
        undated_value = stats["undated"]
        undated_row = _metric_row(
            "undated_units", period, "undated",
            None if undated_value < K_MIN else undated_value,
            "suppressed" if undated_value < K_MIN else "observed",
        )
    if n == 0:
        rows = [
            _metric_row("N", period, "all", None, "no_data"),
            _metric_row("K", period, "all", None, "no_data"),
            _metric_row("known_coverage_percent", period, "all", None, "no_data"),
        ]
        if undated_row is not None:
            rows.append(undated_row)
        return rows

    domain = profile["dimension"]["value_domain"]
    category_ids = [item["id"] for item in domain]
    category_counts = {key: stats["category_counts"].get(key, 0) for key in category_ids}
    status_counts = stats["status_counts"]
    if n < K_MIN:
        rows = [
            _metric_row("N", period, "all", None, "suppressed"),
            _metric_row("K", period, "all", None, "suppressed"),
            _metric_row("known_coverage_percent", period, "all", None, "suppressed"),
        ]
        rows.extend(_metric_row("category_count", period, key, None, "suppressed") for key in category_ids)
        rows.extend(_metric_row("category_share_percent", period, key, None, "suppressed") for key in category_ids)
        rows.extend(_metric_row("category_status_count", period, key, None, "suppressed") for key in _STATUSES)
        if undated_row is not None:
            rows.append(undated_row)
        return rows

    hidden_statuses = _suppress_small_children(status_counts)
    n_hidden = len(hidden_statuses) == len(status_counts)
    hidden_categories = _suppress_small_children(category_counts)
    k_hidden = len(hidden_categories) == len(category_counts)

    rows = [_metric_row("N", period, "all", None if n_hidden else n,
                        "suppressed" if n_hidden else "observed")]
    rows.append(_metric_row("K", period, "all", None if k_hidden else k,
                            "suppressed" if k_hidden else "observed_zero" if k == 0 else "observed"))
    if n_hidden or k_hidden:
        rows.append(_metric_row("known_coverage_percent", period, "all", None, "suppressed"))
    else:
        rows.append(_metric_row("known_coverage_percent", period, "all",
                                round(100 * k / n, 2), "observed_zero" if k == 0 else "observed", k, n))

    for entry in domain:
        key = entry["id"]
        value = category_counts[key]
        is_hidden = key in hidden_categories
        value_state = "suppressed" if is_hidden else "observed_zero" if value == 0 else "observed"
        rows.append(_metric_row("category_count", period, key,
                                None if is_hidden else value, value_state))
        if is_hidden or k_hidden:
            rows.append(_metric_row("category_share_percent", period, key, None, "suppressed"))
        elif k == 0:
            rows.append(_metric_row("category_share_percent", period, key, None, "no_data"))
        else:
            share = round(100 * value / k, 2)
            rows.append(_metric_row("category_share_percent", period, key,
                                    share, "observed_zero" if share == 0 else "observed", value, k))

    for status in _STATUSES:
        value = status_counts[status]
        is_hidden = status in hidden_statuses
        rows.append(_metric_row("category_status_count", period, status,
                                None if is_hidden else value,
                                "suppressed" if is_hidden else "observed_zero" if value == 0 else "observed"))
    if undated_row is not None:
        rows.append(undated_row)
    return rows
