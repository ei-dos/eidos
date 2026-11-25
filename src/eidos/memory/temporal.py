"""Time-context projection that preserves canonical v1 time fields verbatim."""

from collections.abc import Mapping
from copy import deepcopy
from typing import Any

TimeContext = dict[str, dict[str, Any]]


def project_time_context(
    candidate: Mapping[str, Any],
    message: Mapping[str, Any],
    source_import: Mapping[str, Any],
) -> TimeContext:
    """Project each record's time fields without parsing or conflating clocks.

    The returned structure is a view, not a canonical entity or persisted memory
    assertion. Event-time objects are copied unchanged, including precision,
    bounds, source expression, and unknown values. No valid-time inference or
    ordering is performed.
    """
    return {
        "candidate": _copy_fields(candidate, "candidate", ("event_time", "created_at")),
        "message": _copy_fields(
            message, "message", ("event_time", "observed_at", "recorded_at")
        ),
        "source_import": _copy_fields(
            source_import, "source_import", ("observed_at", "recorded_at")
        ),
    }


def _copy_fields(
    record: Mapping[str, Any], entity: str, field_names: tuple[str, ...]
) -> dict[str, Any]:
    if not isinstance(record, Mapping):
        raise ValueError(f"INVALID_{entity.upper()}_RECORD")
    missing = [field_name for field_name in field_names if field_name not in record]
    if missing:
        raise ValueError(f"MISSING_{entity.upper()}_TIME_FIELDS")
    return {field_name: deepcopy(record[field_name]) for field_name in field_names}
