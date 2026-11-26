"""Deterministic, content-free aggregates for a validated synthetic release."""

from __future__ import annotations

from collections import Counter
from collections.abc import Mapping, Sequence
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from eidos.batch.release import ValidatedRelease


ARTIFACT_SCHEMA_VERSION = "v03-batch-aggregate-v1"
_EVENT_TIME_KINDS = frozenset({"instant", "interval", "date", "period", "unknown"})


def aggregate_release(release: ValidatedRelease) -> dict[str, object]:
    """Return counts and release provenance without copying source IDs or text."""
    release_id = _required_string(_field(release, "release_id"), "INVALID_RELEASE_ID")
    source_sha256 = _required_string(_field(release, "source_sha256"), "INVALID_SOURCE_SHA256")
    records = _field(release, "records")
    if not isinstance(records, Sequence) or isinstance(records, (str, bytes)):
        raise ValueError("INVALID_RELEASE_RECORDS")

    roles: Counter[str] = Counter()
    locales: Counter[str] = Counter()
    time_statuses: Counter[str] = Counter({"known": 0, "unknown": 0})

    for record in records:
        role = _required_string(_field(record, "role"), "INVALID_RECORD_ROLE")
        locale = _field(record, "locale", default=None)
        if locale is None or locale == "":
            locale = "unknown"
        elif not isinstance(locale, str):
            raise ValueError("INVALID_RECORD_LOCALE")

        event_time = _field(record, "event_time", default=None)
        if event_time is None:
            time_status = "unknown"
        elif isinstance(event_time, Mapping):
            kind = event_time.get("kind")
            if kind not in _EVENT_TIME_KINDS:
                raise ValueError("INVALID_EVENT_TIME_KIND")
            time_status = "unknown" if kind == "unknown" else "known"
        else:
            raise ValueError("INVALID_EVENT_TIME")

        roles[role] += 1
        locales[locale] += 1
        time_statuses[time_status] += 1

    return {
        "artifact_schema_version": ARTIFACT_SCHEMA_VERSION,
        "release_id": release_id,
        "source_sha256": source_sha256,
        "record_count": len(records),
        "messages_by_role": dict(sorted(roles.items())),
        "messages_by_locale": dict(sorted(locales.items())),
        "messages_by_time_status": dict(sorted(time_statuses.items())),
    }


def _field(value: Any, name: str, *, default: Any = ...) -> Any:
    if isinstance(value, Mapping):
        if name in value:
            return value[name]
    elif hasattr(value, name):
        return getattr(value, name)
    if default is not ...:
        return default
    raise ValueError("INVALID_VALIDATED_RELEASE")


def _required_string(value: Any, error: str) -> str:
    if not isinstance(value, str) or not value:
        raise ValueError(error)
    return value
