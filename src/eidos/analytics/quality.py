"""Fail-closed validation for v0.4 aggregate rows."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Mapping, Sequence
import re
from typing import Any


SCHEMA_VERSION = "v04-aggregate-v1"
_FIELDS = frozenset({
    "source_release_id",
    "source_sha256",
    "run_key",
    "transform_version",
    "schema_version",
    "dimension",
    "bucket",
    "record_count",
    "denominator",
})
_SHA256 = re.compile(r"[0-9a-f]{64}\Z")
_BUCKETS_BY_DIMENSION = {
    "role": frozenset({"assistant", "developer", "system", "tool", "user"}),
    "locale": frozenset({"unknown"}),
    "time_status": frozenset({"known", "unknown"}),
}


def validate_aggregate_rows(rows: Sequence[Mapping[str, Any]], release_count: int) -> None:
    """Validate frozen aggregate shape, provenance, uniqueness, and totals.

    Raises ``ValueError`` with a stable, content-free rule code on failure.
    The function accepts only aggregate rows and the validated source release
    count; it never inspects or retains source records.
    """
    if not _is_count(release_count):
        raise ValueError("INVALID_RELEASE_COUNT")
    if not isinstance(rows, Sequence) or isinstance(rows, (str, bytes)):
        raise ValueError("INVALID_AGGREGATE_ROWS")

    identities: set[tuple[str, str, str]] = set()
    lineage: tuple[str, str, str, str] | None = None
    dimension_counts: dict[str, int] = defaultdict(int)
    dimension_denominators: dict[str, int] = {}

    for row in rows:
        if not isinstance(row, Mapping):
            raise ValueError("INVALID_AGGREGATE_ROW")
        if set(row) != _FIELDS:
            raise ValueError("INVALID_AGGREGATE_FIELDS")

        provenance = (
            row["source_release_id"],
            row["source_sha256"],
            row["run_key"],
            row["transform_version"],
        )
        if any(not isinstance(value, str) or not value for value in provenance):
            raise ValueError("INVALID_AGGREGATE_PROVENANCE")
        if not _SHA256.fullmatch(row["source_sha256"]) or not _SHA256.fullmatch(row["run_key"]):
            raise ValueError("INVALID_AGGREGATE_PROVENANCE")
        if lineage is None:
            lineage = provenance
        elif provenance != lineage:
            raise ValueError("INCONSISTENT_AGGREGATE_LINEAGE")

        if row["schema_version"] != SCHEMA_VERSION:
            raise ValueError("INVALID_AGGREGATE_SCHEMA_VERSION")
        dimension = row["dimension"]
        bucket = row["bucket"]
        if not isinstance(dimension, str) or dimension not in _BUCKETS_BY_DIMENSION:
            raise ValueError("INVALID_AGGREGATE_KEY")
        if not isinstance(bucket, str) or bucket not in _BUCKETS_BY_DIMENSION[dimension]:
            raise ValueError("INVALID_AGGREGATE_BUCKET")
        key = (row["source_release_id"], dimension, bucket)
        if key in identities:
            raise ValueError("DUPLICATE_AGGREGATE_KEY")
        identities.add(key)

        count = row["record_count"]
        denominator = row["denominator"]
        if not _is_count(count) or count == 0 or not _is_count(denominator) or denominator == 0:
            raise ValueError("INVALID_AGGREGATE_COUNT")
        existing_denominator = dimension_denominators.setdefault(dimension, denominator)
        if existing_denominator != denominator:
            raise ValueError("INCONSISTENT_DIMENSION_DENOMINATOR")
        dimension_counts[dimension] += count

    for dimension, total in dimension_counts.items():
        if total != dimension_denominators[dimension]:
            raise ValueError("DIMENSION_BUCKET_TOTAL_MISMATCH")
        if dimension_denominators[dimension] != release_count:
            raise ValueError("SOURCE_COUNT_MISMATCH")
    if release_count and not dimension_counts:
        raise ValueError("SOURCE_COUNT_MISMATCH")


def _is_count(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0
