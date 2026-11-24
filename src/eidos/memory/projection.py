"""Read-only dimension, keyword, and timeline projections over storage bundles."""

from collections.abc import Mapping, Sequence
from copy import deepcopy
from datetime import UTC, datetime
from typing import Any

ExplorationRecord = Mapping[str, Any]
ProjectedExplorationRecord = dict[str, Any]

_BUNDLE_FIELDS = (
    "candidate",
    "evidence_spans",
    "source_messages",
    "source_import_time",
    "annotations",
)


def retrieve_observations(
    exploration_records: Sequence[ExplorationRecord],
    *,
    dimension_id: str | None = None,
    query: str | None = None,
) -> list[ProjectedExplorationRecord]:
    """Filter bundles by exact dimension and literal case-insensitive text.

    A match in an annotation includes the complete bundle and annotation
    history. Bundles are returned as deep copies with their canonical records
    and source time context unchanged.
    """
    if dimension_id is not None and not isinstance(dimension_id, str):
        raise ValueError("INVALID_DIMENSION_ID")
    normalized_query = _normalize_query(query)
    indexed: dict[str, ExplorationRecord] = {}
    for bundle in exploration_records:
        candidate = _bundle_candidate(bundle)
        candidate_id = _required_text(candidate, "observation_candidate_id", "CANDIDATE")
        if candidate_id in indexed:
            raise ValueError("DUPLICATE_CANDIDATE_ID")
        indexed[candidate_id] = bundle

    results: list[ProjectedExplorationRecord] = []
    for candidate_id in sorted(indexed):
        bundle = indexed[candidate_id]
        candidate = bundle["candidate"]
        if dimension_id is not None and candidate.get("dimension_id") != dimension_id:
            continue
        if normalized_query is not None and not _matches(bundle, normalized_query):
            continue
        results.append(deepcopy(dict(bundle)))
    return results


def project_timeline(
    exploration_records: Sequence[ExplorationRecord],
    *,
    dimension_id: str | None = None,
    query: str | None = None,
) -> list[ProjectedExplorationRecord]:
    """Return matching bundles ordered by candidate event-time start.

    Unknown or absent candidate event times sort after known starts. Ties use
    candidate ``created_at`` and ID. Message/import clocks remain in their
    original bundle fields and are never substituted for candidate event time.
    No valid-time inference, conflict resolution, deduplication, or
    supersession is performed.
    """
    bundles = retrieve_observations(
        exploration_records,
        dimension_id=dimension_id,
        query=query,
    )
    bundles.sort(key=lambda bundle: _timeline_key(bundle["candidate"]))
    return bundles


def _bundle_candidate(bundle: ExplorationRecord) -> Mapping[str, Any]:
    if not isinstance(bundle, Mapping):
        raise ValueError("INVALID_EXPLORATION_RECORD")
    missing = [field for field in _BUNDLE_FIELDS if field not in bundle]
    if missing:
        raise ValueError("INCOMPLETE_EXPLORATION_RECORD")
    candidate = bundle.get("candidate")
    if not isinstance(candidate, Mapping):
        raise ValueError("INVALID_CANDIDATE_RECORD")
    for field in ("evidence_spans", "source_messages", "annotations"):
        values = bundle.get(field)
        if not isinstance(values, Sequence) or isinstance(values, (str, bytes)):
            raise ValueError("INVALID_EXPLORATION_RECORD_LIST")
        if any(not isinstance(value, Mapping) for value in values):
            raise ValueError("INVALID_EXPLORATION_RECORD_ITEM")
    if not isinstance(bundle.get("source_import_time"), Mapping):
        raise ValueError("INVALID_SOURCE_IMPORT_TIME")
    return candidate


def _required_text(record: Mapping[str, Any], field: str, label: str) -> str:
    value = record.get(field)
    if not isinstance(value, str) or not value:
        raise ValueError(f"INVALID_{label}_{field.upper()}")
    return value


def _timeline_key(candidate: Mapping[str, Any]) -> tuple[Any, ...]:
    event_time = candidate.get("event_time")
    start = event_time.get("start") if isinstance(event_time, Mapping) else None
    if isinstance(start, str):
        try:
            parsed = datetime.fromisoformat(start.replace("Z", "+00:00"))
        except ValueError as error:
            raise ValueError("INVALID_CANDIDATE_EVENT_TIME") from error
        if parsed.tzinfo is not None:
            parsed = parsed.astimezone(UTC).replace(tzinfo=None)
        event_key = (
            0,
            parsed.toordinal(),
            parsed.hour,
            parsed.minute,
            parsed.second,
            parsed.microsecond,
        )
    else:
        event_key = (1, 0, 0, 0, 0, 0)
    return (
        *event_key,
        str(candidate.get("created_at", "")),
        str(candidate.get("observation_candidate_id", "")),
    )


def _normalize_query(query: str | None) -> str | None:
    if query is None:
        return None
    if not isinstance(query, str):
        raise ValueError("INVALID_QUERY")
    normalized = query.strip().casefold()
    return normalized or None


def _matches(bundle: ExplorationRecord, query: str) -> bool:
    candidate = bundle["candidate"]
    searchable = [candidate.get("claim", "")]
    for message in bundle["source_messages"]:
        for part in message.get("content_parts", []):
            if isinstance(part, Mapping) and part.get("type") == "text":
                searchable.append(part.get("text", ""))
    for annotation in bundle["annotations"]:
        searchable.extend(
            (annotation.get("edited_claim", ""), annotation.get("interpretation", ""))
        )
    return any(isinstance(value, str) and query in value.casefold() for value in searchable)
