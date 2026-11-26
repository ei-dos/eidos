"""Deterministic cumulative Moonphase projection across selected imports."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Mapping, Sequence
from datetime import datetime, timezone
from typing import Any


SELECTION_SCHEMA_VERSION = "moonphase-import-selection-v1"
SNAPSHOT_SCHEMA_VERSION = "moonphase-cumulative-snapshot-v1"
_COMPLETED_IMPORT_STATUSES = frozenset({"completed", "completed_with_errors"})


def project_multi_import_moonphase(
    import_bundles: Sequence[Mapping[str, Any]],
    selected_source_import_ids: Sequence[str],
    *,
    snapshot_at: str,
    selection_version: int = 0,
    snapshot_version: int = 0,
) -> dict[str, Any]:
    """Build a read-only snapshot from an explicit set of eligible imports.

    Each bundle has ``source_import`` lifecycle metadata and ``records``. A
    record contains a validated ``candidate``, its ``evidence_spans``, one
    ``source_message``, and an optional ``ulm_mapping``. Input is expected to
    come from committed repository reads; this function rechecks lifecycle,
    linkage, exact text slices, and the validated/direct/verified evidence
    flags before projecting any observation.

    Recency is descriptive: records are ordered by source-message time, with
    unknown times last. Conflicts are reported for differing claims in the
    same dimension, without choosing a winner or calculating a score.
    """
    _require_counter(selection_version, "INVALID_SELECTION_VERSION")
    _require_counter(snapshot_version, "INVALID_SNAPSHOT_VERSION")
    snapshot_instant = _parse_instant(snapshot_at, "INVALID_SNAPSHOT_TIME")
    if not isinstance(import_bundles, Sequence) or isinstance(import_bundles, (str, bytes)):
        raise ValueError("INVALID_IMPORT_BUNDLES")
    if not isinstance(selected_source_import_ids, Sequence) or isinstance(selected_source_import_ids, (str, bytes)):
        raise ValueError("INVALID_IMPORT_SELECTION")

    selected: list[str] = []
    for import_id in selected_source_import_ids:
        if not isinstance(import_id, str) or not import_id:
            raise ValueError("INVALID_IMPORT_SELECTION")
        if import_id in selected:
            raise ValueError("DUPLICATE_SELECTED_IMPORT")
        selected.append(import_id)

    bundles_by_id: dict[str, Mapping[str, Any]] = {}
    for bundle in import_bundles:
        if not isinstance(bundle, Mapping) or not isinstance(bundle.get("source_import"), Mapping):
            continue
        source_import = bundle["source_import"]
        import_id = source_import.get("source_import_id")
        if isinstance(import_id, str) and import_id:
            if import_id in bundles_by_id:
                raise ValueError("DUPLICATE_IMPORT_BUNDLE")
            bundles_by_id[import_id] = bundle

    observations: list[dict[str, Any]] = []
    excluded: list[dict[str, str]] = []
    included_import_ids: list[str] = []
    selected_user_id: str | None = None
    for import_id in selected:
        bundle = bundles_by_id.get(import_id)
        if bundle is None:
            excluded.append({"source_import_id": import_id, "reason": "not_available"})
            continue
        reason = _ineligible_reason(bundle["source_import"], import_id, snapshot_instant)
        if reason is not None:
            excluded.append({"source_import_id": import_id, "reason": reason})
            continue
        user_id = bundle["source_import"].get("user_id")
        if not _nonempty(user_id):
            excluded.append({"source_import_id": import_id, "reason": "owner_unavailable"})
            continue
        if selected_user_id is not None and user_id != selected_user_id:
            raise ValueError("CROSS_OWNER_IMPORT_SELECTION")
        selected_user_id = user_id
        included_import_ids.append(import_id)
        records = bundle.get("records", ())
        if not isinstance(records, Sequence) or isinstance(records, (str, bytes)):
            excluded.append({"source_import_id": import_id, "reason": "invalid_committed_records"})
            included_import_ids.pop()
            continue
        for record in records:
            projected = _project_record(import_id, user_id, record)
            if projected is not None:
                observations.append(projected)

    observations.sort(key=_observation_sort_key)
    conflicts = _conflicts(observations)
    return {
        "status": "ready" if observations else "empty",
        "observations": observations,
        "conflicts": conflicts,
        "lineage": {
            "selection_version": selection_version,
            "snapshot_version": snapshot_version,
            "selection_schema_version": SELECTION_SCHEMA_VERSION,
            "snapshot_schema_version": SNAPSHOT_SCHEMA_VERSION,
            "snapshot_at": _utc_string(snapshot_instant),
            "selected_source_import_ids": list(selected),
            "included_source_import_ids": included_import_ids,
            "excluded_source_imports": excluded,
        },
    }


def _project_record(source_import_id: str, user_id: str, record: Any) -> dict[str, Any] | None:
    if not isinstance(record, Mapping):
        return None
    candidate = record.get("candidate")
    message = record.get("source_message")
    mapping = record.get("ulm_mapping")
    spans = record.get("evidence_spans")
    if not isinstance(candidate, Mapping) or not isinstance(message, Mapping):
        return None
    if candidate.get("candidate_status") != "evidence_validated":
        return None
    if (
        candidate.get("source_import_id") != source_import_id
        or message.get("source_import_id") != source_import_id
        or candidate.get("user_id") != user_id
        or message.get("user_id") != user_id
    ):
        return None
    if message.get("role") != "user":
        return None
    candidate_id = candidate.get("observation_candidate_id")
    message_id = message.get("message_id")
    if (
        not _nonempty(candidate_id)
        or not _nonempty(message_id)
        or not _nonempty(candidate.get("dimension_id"))
        or not isinstance(candidate.get("claim"), str)
        or not candidate["claim"]
    ):
        return None
    if not isinstance(spans, Sequence) or isinstance(spans, (str, bytes)) or not spans:
        return None

    exact_evidence: list[dict[str, Any]] = []
    parts = message.get("content_parts")
    if not isinstance(parts, Sequence) or isinstance(parts, (str, bytes)):
        return None
    for span in spans:
        selected = _validated_span(span, candidate_id, source_import_id, message, parts)
        if selected is None:
            return None
        exact_evidence.append(selected)

    source_time = message.get("source_message_time")
    normalized_time = _source_time(source_time)
    if normalized_time is None:
        normalized_time = {"kind": "unknown", "value": None}

    if mapping is not None:
        if not isinstance(mapping, Mapping):
            return None
        mapping_observation_id = mapping.get("observation_id")
        if mapping_observation_id is not None and mapping_observation_id != candidate_id:
            return None
        mapping_record: dict[str, Any] | None = dict(mapping)
    else:
        mapping_record = None

    return {
        "source_import_id": source_import_id,
        "user_id": user_id,
        "observation": {
            "id": candidate_id,
            "dimension_id": candidate.get("dimension_id"),
            "claim": candidate.get("claim"),
            "epistemic_type": candidate.get("epistemic_type"),
            "confidence": candidate.get("confidence"),
            "candidate_status": candidate.get("candidate_status"),
        },
        "mapping": mapping_record,
        "source_message": {
            "message_id": message_id,
            "source_message_id": message.get("source_message_id"),
            "role": "user",
            "time": normalized_time,
        },
        "evidence": exact_evidence,
    }


def _validated_span(
    span: Any,
    candidate_id: str,
    source_import_id: str,
    message: Mapping[str, Any],
    parts: Sequence[Any],
) -> dict[str, Any] | None:
    if not isinstance(span, Mapping):
        return None
    if (
        span.get("validation_status") != "valid"
        or span.get("attribution_status") != "direct_evidence"
        or span.get("attribution_reason") != "USER_AUTHORED_SPAN"
        or span.get("label_verification") != "verified"
        or span.get("observation_candidate_id") != candidate_id
        or span.get("source_import_id") != source_import_id
        or span.get("message_id") != message.get("message_id")
        or span.get("offset_unit") != "unicode_code_point"
        or not _nonempty(span.get("evidence_span_id"))
        or not _nonempty(span.get("content_part_id"))
    ):
        return None
    start, end = span.get("start_offset"), span.get("end_offset")
    if (
        not isinstance(start, int) or isinstance(start, bool)
        or not isinstance(end, int) or isinstance(end, bool)
        or start < 0 or end <= start
    ):
        return None
    matching_parts = [
        part for part in parts
        if isinstance(part, Mapping) and part.get("content_part_id") == span.get("content_part_id")
    ]
    if len(matching_parts) != 1:
        return None
    part = matching_parts[0]
    text = part.get("text")
    if part.get("type") != "text" or not isinstance(text, str) or end > len(text):
        return None
    return {
        "evidence_span_id": span.get("evidence_span_id"),
        "observation_candidate_id": candidate_id,
        "source_import_id": source_import_id,
        "message_id": message["message_id"],
        "content_part_id": part["content_part_id"],
        "start_offset": start,
        "end_offset": end,
        "offset_unit": "unicode_code_point",
        "exact_text": text[start:end],
        "validation_status": "valid",
        "attribution_status": "direct_evidence",
        "attribution_reason": "USER_AUTHORED_SPAN",
        "label_verification": "verified",
    }


def _ineligible_reason(
    source_import: Mapping[str, Any], import_id: str, snapshot_instant: datetime
) -> str | None:
    if source_import.get("source_import_id") != import_id:
        return "import_identity_mismatch"
    if source_import.get("status") in {"deletion_pending", "deleted"}:
        return "deleted_or_pending_deletion"
    if source_import.get("status") not in _COMPLETED_IMPORT_STATUSES:
        return "import_not_committed"
    if source_import.get("consent_status") != "verified":
        return "consent_not_verified"
    due = source_import.get("retention_due_at")
    try:
        due_at = _parse_instant(due, "INVALID_RETENTION_DEADLINE")
    except ValueError:
        return "retention_deadline_unavailable"
    if due_at <= snapshot_instant:
        return "retention_expired"
    return None


def _source_time(value: Any) -> dict[str, Any] | None:
    if value is None:
        return None
    if isinstance(value, Mapping):
        if value.get("kind") in {"unknown", "unspecified"} or value.get("start") is None:
            return None
        start = value.get("start")
        try:
            instant = _parse_instant(start, "INVALID_SOURCE_MESSAGE_TIME")
        except ValueError:
            return None
        return {"kind": "known", "value": _utc_string(instant), "precision": value.get("precision")}
    try:
        instant = _parse_instant(value, "INVALID_SOURCE_MESSAGE_TIME")
    except ValueError:
        return None
    return {"kind": "known", "value": _utc_string(instant), "precision": None}


def _parse_instant(value: Any, error: str) -> datetime:
    if isinstance(value, datetime):
        parsed = value
    elif isinstance(value, str):
        try:
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            raise ValueError(error) from None
    else:
        raise ValueError(error)
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise ValueError(error)
    return parsed.astimezone(timezone.utc)


def _observation_sort_key(item: Mapping[str, Any]) -> tuple[Any, ...]:
    source_time = item["source_message"]["time"]
    if source_time["kind"] == "known":
        instant = _parse_instant(source_time["value"], "INVALID_PROJECTED_SOURCE_TIME")
        return (0, instant, item["source_import_id"], item["observation"]["id"])
    return (1, "", item["source_import_id"], item["observation"]["id"])


def _conflicts(observations: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    claims_by_dimension: dict[Any, dict[str, list[dict[str, str]]]] = defaultdict(lambda: defaultdict(list))
    for item in observations:
        observation = item["observation"]
        dimension = observation.get("dimension_id")
        claim = observation.get("claim")
        if not isinstance(dimension, str) or not isinstance(claim, str):
            continue
        claims_by_dimension[dimension][claim].append({
            "source_import_id": item["source_import_id"],
            "observation_id": str(observation["id"]),
        })
    return [
        {
            "dimension_id": dimension,
            "claims": [
                {"claim": claim, "references": sorted(references, key=lambda ref: (ref["source_import_id"], ref["observation_id"]))}
                for claim, references in sorted(claims.items())
            ],
        }
        for dimension, claims in sorted(claims_by_dimension.items())
        if len(claims) > 1
    ]


def _require_counter(value: Any, error: str) -> None:
    if not isinstance(value, int) or isinstance(value, bool) or value < 0:
        raise ValueError(error)


def _nonempty(value: Any) -> bool:
    return isinstance(value, str) and bool(value)


def _utc_string(value: datetime) -> str:
    return value.isoformat().replace("+00:00", "Z")
