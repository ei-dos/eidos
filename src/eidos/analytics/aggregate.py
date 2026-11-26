"""Deterministic content-free aggregates for the v0.4 synthetic release."""

from __future__ import annotations

from collections import Counter
from typing import TYPE_CHECKING, Protocol
import re

from eidos.analytics.quality import SCHEMA_VERSION

if TYPE_CHECKING:
    from eidos.analytics.release import AnalyticsRelease


TRANSFORM_VERSION = "v04-aggregate-1"
_SHA256 = re.compile(r"[0-9a-f]{64}\Z")
_DIMENSIONS = ("role", "locale", "time_status")
_ROLE_BUCKETS = frozenset({"user", "assistant", "system", "developer", "tool", "unknown"})
_TIME_BUCKETS = frozenset({"known", "unknown"})


class _Record(Protocol):
    role: str
    locale: str | None
    time_status: str


class _Release(Protocol):
    release_id: str
    source_sha256: str
    record_count: int
    records: tuple[_Record, ...]


def aggregate_release(
    release: AnalyticsRelease | _Release, *, run_key: str
) -> list[dict[str, object]]:
    """Aggregate allowlisted record metadata without retaining source rows."""
    if not isinstance(release.release_id, str) or not release.release_id:
        raise ValueError("INVALID_RELEASE_ID")
    if not isinstance(release.source_sha256, str) or not _SHA256.fullmatch(release.source_sha256):
        raise ValueError("INVALID_SOURCE_CHECKSUM")
    if not isinstance(run_key, str) or not _SHA256.fullmatch(run_key):
        raise ValueError("INVALID_RUN_KEY")
    records = release.records
    if not isinstance(records, tuple) or len(records) != release.record_count or release.record_count < 0:
        raise ValueError("INVALID_RELEASE_RECORDS")

    counts: dict[str, Counter[str]] = {dimension: Counter() for dimension in _DIMENSIONS}
    for record in records:
        role = record.role
        locale = record.locale
        time_status = record.time_status
        if role not in _ROLE_BUCKETS:
            raise ValueError("INVALID_ROLE_BUCKET")
        if locale is not None and locale != "unknown":
            raise ValueError("LOCALE_BUCKET_NOT_APPROVED")
        if time_status not in _TIME_BUCKETS:
            raise ValueError("INVALID_TIME_STATUS")
        counts["role"][role] += 1
        counts["locale"][locale or "unknown"] += 1
        counts["time_status"][time_status] += 1

    rows: list[dict[str, object]] = []
    for dimension in _DIMENSIONS:
        for bucket, count in sorted(counts[dimension].items()):
            rows.append({
                "source_release_id": release.release_id,
                "source_sha256": release.source_sha256,
                "run_key": run_key,
                "transform_version": TRANSFORM_VERSION,
                "schema_version": SCHEMA_VERSION,
                "dimension": dimension,
                "bucket": bucket,
                "record_count": count,
                "denominator": release.record_count,
            })
    rows.sort(key=lambda row: (str(row["source_release_id"]), str(row["dimension"]), str(row["bucket"])))
    return rows
