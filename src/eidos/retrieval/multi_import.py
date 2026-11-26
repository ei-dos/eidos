"""Selected-import retrieval over a current multi-import Moonphase snapshot."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

from eidos.retrieval.synthetic_answers import answer_synthetic_fixture


_ACTIVE_IMPORT_STATUSES = frozenset({"completed", "completed_with_errors"})
_UNAVAILABLE = {
    "status": "abstained",
    "reason": "snapshot_not_current",
    "answer": None,
    "source_import_ids": [],
    "evidence": [],
    "method": "literal_lexical_retrieval",
}


@dataclass(frozen=True)
class MultiImportSelectionContext:
    """Trusted tenant selection state paired with the selected import lifecycle."""

    tenant_id: str
    selected_source_import_ids: tuple[str, ...]
    selection_version: int
    snapshot_version: int
    snapshot_selection_version: int
    snapshot_status: str
    source_imports: Mapping[str, Mapping[str, Any]]


def answer_selected_imports(
    question: str,
    context: MultiImportSelectionContext,
    snapshot: Mapping[str, Any],
    source_messages: Sequence[Mapping[str, Any]],
    *,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Answer from exact evidence in the current, active selected import set.

    ``snapshot`` uses the projection shape from
    :func:`eidos.memory.multi_import.project_multi_import_moonphase`. The
    context is supplied from the tenant-scoped current selection read and must
    carry the current selection version, snapshot status, and per-import
    lifecycle metadata. ``source_messages`` must be from a tenant-scoped
    authoritative read and contain original text parts. A stale, updating, or
    failed snapshot is never searched.
    """
    if not isinstance(question, str) or not question.strip():
        raise ValueError("QUESTION_REQUIRED")
    _validate_context(context)
    current_time = _current_time(now)
    if not _snapshot_is_current(context, snapshot):
        return _unavailable(context)

    eligible_ids = {
        source_import_id
        for source_import_id in context.selected_source_import_ids
        if _import_is_eligible(
            context.source_imports.get(source_import_id),
            source_import_id,
            context.tenant_id,
            current_time,
        )
    }
    if not eligible_ids:
        return _abstain("unsupported_or_no_matching_evidence", context)

    observations = snapshot.get("observations")
    if not isinstance(observations, Sequence) or isinstance(observations, (str, bytes)):
        return _unavailable(context)
    if not isinstance(source_messages, Sequence) or isinstance(source_messages, (str, bytes)):
        raise ValueError("SOURCE_MESSAGES_REQUIRED")
    if (snapshot.get("status") == "empty") != (len(observations) == 0):
        return _unavailable(context)

    answers: list[tuple[str, dict[str, Any], Mapping[str, Any], Any]] = []
    saw_unknown_time = False
    saw_conflict = False
    included_ids = set(snapshot["lineage"]["included_source_import_ids"])
    for source_import_id in sorted(context.selected_source_import_ids):
        if source_import_id not in eligible_ids or source_import_id not in included_ids:
            continue
        rows = _candidate_rows_for_import(
            observations,
            source_messages,
            source_import_id,
            context.tenant_id,
        )
        if not rows:
            continue
        result = answer_synthetic_fixture(
            _SnapshotRepository(rows),
            context.tenant_id,
            source_import_id,
            question,
        )
        if result["status"] == "answered":
            trace = result["evidence"]
            matched_row = next((
                row for row in rows
                if row["candidate"].get("observation_candidate_id")
                == trace.get("observation_candidate_id")
                and row["source_messages"][0].get("message_id") == trace.get("message_id")
            ), None)
            if matched_row is None:
                continue
            answers.append((
                source_import_id,
                result,
                matched_row["observation"],
                matched_row["source_time"],
            ))
        elif result.get("reason") == "unknown_time":
            saw_unknown_time = True
        elif result.get("reason") == "conflicting_evidence":
            saw_conflict = True

    if saw_conflict:
        return _abstain("conflicting_evidence", context)

    if not answers:
        reason = "unknown_time" if saw_unknown_time else "unsupported_or_no_matching_evidence"
        return _abstain(reason, context)

    claims = {result["answer"] for _import_id, result, _observation, _source_time in answers}
    if len(claims) != 1:
        return _abstain("conflicting_evidence", context)

    evidence: list[dict[str, Any]] = []
    for source_import_id, result, observation, source_time in answers:
        trace = dict(result["evidence"])
        trace["source_import_id"] = source_import_id
        trace["observation_confidence"] = observation.get("confidence")
        trace["event_time"] = source_time
        trace["time_uncertainty"] = _time_uncertainty(source_time)
        evidence.append(trace)

    return {
        "status": "answered",
        "answer": next(iter(claims)),
        "selection_version": context.selection_version,
        "snapshot_version": context.snapshot_version,
        "snapshot_selection_version": context.snapshot_selection_version,
        "source_import_ids": [item[0] for item in answers],
        "evidence": evidence,
        "method": "literal_lexical_retrieval",
    }


class _SnapshotRepository:
    def __init__(self, records: list[dict[str, Any]]) -> None:
        self.records = records

    def list_candidate_exploration_records_for_import(
        self, _user_id: str, source_import_id: str
    ) -> list[dict[str, Any]]:
        return [
            row for row in self.records
            if row["candidate"]["source_import_id"] == source_import_id
        ]


def _validate_context(context: MultiImportSelectionContext) -> None:
    if not isinstance(context, MultiImportSelectionContext):
        raise ValueError("SELECTION_CONTEXT_REQUIRED")
    if not isinstance(context.tenant_id, str) or not context.tenant_id:
        raise ValueError("TENANT_REQUIRED")
    if (
        not isinstance(context.selection_version, int)
        or isinstance(context.selection_version, bool)
        or context.selection_version < 0
        or not isinstance(context.snapshot_selection_version, int)
        or isinstance(context.snapshot_selection_version, bool)
        or context.snapshot_selection_version < 0
        or not isinstance(context.snapshot_version, int)
        or isinstance(context.snapshot_version, bool)
        or context.snapshot_version < 0
    ):
        raise ValueError("INVALID_SELECTION_VERSION")
    if not isinstance(context.selected_source_import_ids, Sequence) or isinstance(
        context.selected_source_import_ids, (str, bytes)
    ):
        raise ValueError("INVALID_IMPORT_SELECTION")
    if any(not isinstance(value, str) or not value for value in context.selected_source_import_ids):
        raise ValueError("INVALID_IMPORT_SELECTION")
    if len(set(context.selected_source_import_ids)) != len(context.selected_source_import_ids):
        raise ValueError("DUPLICATE_SELECTED_IMPORT")
    if not isinstance(context.source_imports, Mapping):
        raise ValueError("IMPORT_LIFECYCLE_REQUIRED")
    if context.snapshot_status not in {"updating", "completed", "failed"}:
        raise ValueError("INVALID_SNAPSHOT_STATUS")


def _snapshot_is_current(
    context: MultiImportSelectionContext, snapshot: Mapping[str, Any]
) -> bool:
    if not isinstance(snapshot, Mapping) or context.snapshot_status != "completed":
        return False
    if context.snapshot_selection_version != context.selection_version:
        return False
    lineage = snapshot.get("lineage")
    if not isinstance(lineage, Mapping):
        return False
    lineage_selection_version = lineage.get("selection_version")
    lineage_snapshot_version = lineage.get("snapshot_version")
    if (
        not isinstance(lineage_selection_version, int)
        or isinstance(lineage_selection_version, bool)
        or lineage_selection_version != context.selection_version
    ):
        return False
    if (
        not isinstance(lineage_snapshot_version, int)
        or isinstance(lineage_snapshot_version, bool)
        or lineage_snapshot_version != context.snapshot_version
    ):
        return False
    snapshot_selected = lineage.get("selected_source_import_ids")
    if not isinstance(snapshot_selected, Sequence) or isinstance(snapshot_selected, (str, bytes)):
        return False
    if any(not isinstance(value, str) or not value for value in snapshot_selected):
        return False
    if len(set(snapshot_selected)) != len(snapshot_selected):
        return False
    if set(snapshot_selected) != set(context.selected_source_import_ids):
        return False
    included = lineage.get("included_source_import_ids")
    if not isinstance(included, Sequence) or isinstance(included, (str, bytes)):
        return False
    if any(not isinstance(import_id, str) or import_id not in context.selected_source_import_ids for import_id in included):
        return False
    if len(set(included)) != len(included):
        return False
    return snapshot.get("status") in {"ready", "empty"}


def _import_is_eligible(
    source_import: Any,
    source_import_id: str,
    tenant_id: str,
    now: datetime,
) -> bool:
    if not isinstance(source_import, Mapping):
        return False
    if source_import.get("source_import_id") != source_import_id:
        return False
    owner_id = source_import.get("user_id")
    if owner_id is not None and owner_id != tenant_id:
        return False
    if source_import.get("status") not in _ACTIVE_IMPORT_STATUSES:
        return False
    consent_status = source_import.get("consent_status")
    if consent_status is not None and consent_status != "verified":
        return False
    due = _parse_instant(source_import.get("retention_due_at"))
    return due is not None and due > now


def _candidate_rows_for_import(
    observations: Sequence[Any],
    source_messages: Sequence[Mapping[str, Any]],
    source_import_id: str,
    tenant_id: str,
) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for projected in observations:
        if not isinstance(projected, Mapping) or projected.get("source_import_id") != source_import_id:
            continue
        observation = projected.get("observation")
        source_message = projected.get("source_message")
        spans = projected.get("evidence")
        if (
            not isinstance(observation, Mapping)
            or not isinstance(source_message, Mapping)
            or not isinstance(spans, Sequence)
            or isinstance(spans, (str, bytes))
            or projected.get("user_id") != tenant_id
            or observation.get("candidate_status") != "evidence_validated"
        ):
            continue
        candidate_id = observation.get("id")
        message_id = source_message.get("message_id")
        if (
            not isinstance(candidate_id, str)
            or not candidate_id
            or not isinstance(message_id, str)
            or not message_id
        ):
            continue
        source_record = _find_source_message(
            source_messages,
            tenant_id,
            source_import_id,
            message_id,
            source_message.get("source_message_id"),
        )
        if source_record is None:
            continue
        candidate = {
            "observation_candidate_id": candidate_id,
            "source_import_id": source_import_id,
            "dimension_id": observation.get("dimension_id"),
            "claim": observation.get("claim"),
            "confidence": observation.get("confidence"),
            "candidate_status": observation["candidate_status"],
        }
        source_time = source_message.get("time")
        event_time = _m6_event_time(source_time)
        message = {
            "message_id": message_id,
            "source_message_id": source_message.get("source_message_id"),
            "source_import_id": source_import_id,
            "role": source_message.get("role"),
            "event_time": event_time,
            "source_message_time": event_time,
            "content_parts": source_record["content_parts"],
        }
        evidence_spans: list[dict[str, Any]] = []
        for span in spans:
            if not isinstance(span, Mapping):
                continue
            part_id = span.get("content_part_id")
            exact_text = span.get("exact_text")
            start, end = span.get("start_offset"), span.get("end_offset")
            if (
                not isinstance(part_id, str)
                or not isinstance(exact_text, str)
                or not isinstance(start, int)
                or isinstance(start, bool)
                or not isinstance(end, int)
                or isinstance(end, bool)
                or start < 0
                or end <= start
                or end - start != len(exact_text)
                or not isinstance(span.get("evidence_span_id"), str)
                or not span.get("evidence_span_id")
                or span.get("observation_candidate_id") != candidate_id
                or span.get("source_import_id") != source_import_id
                or span.get("message_id") != message_id
                or span.get("offset_unit") != "unicode_code_point"
                or span.get("validation_status") != "valid"
                or span.get("attribution_status") != "direct_evidence"
                or span.get("attribution_reason") != "USER_AUTHORED_SPAN"
                or span.get("label_verification") != "verified"
            ):
                continue
            matching_parts = [
                part for part in source_record["content_parts"]
                if part.get("content_part_id") == part_id
            ]
            if len(matching_parts) != 1:
                continue
            part_text = matching_parts[0].get("text")
            if (
                matching_parts[0].get("type") != "text"
                or not isinstance(part_text, str)
                or end > len(part_text)
                or part_text[start:end] != exact_text
            ):
                continue
            evidence_spans.append({
                "evidence_span_id": span.get("evidence_span_id"),
                "observation_candidate_id": span.get("observation_candidate_id"),
                "source_import_id": span.get("source_import_id"),
                "message_id": span.get("message_id"),
                "content_part_id": part_id,
                "start_offset": start,
                "end_offset": end,
                "validation_status": span.get("validation_status"),
                "attribution_status": span.get("attribution_status"),
                "label_verification": span.get("label_verification"),
            })
        if evidence_spans:
            rows.append({
                "candidate": candidate,
                "evidence_spans": evidence_spans,
                "source_messages": [message],
                "observation": observation,
                "source_time": source_message.get("time"),
            })
    return rows


def _find_source_message(
    source_messages: Sequence[Mapping[str, Any]],
    tenant_id: str,
    source_import_id: str,
    message_id: str,
    source_message_id: Any,
) -> Mapping[str, Any] | None:
    matches = [
        message for message in source_messages
        if isinstance(message, Mapping)
        and message.get("user_id") == tenant_id
        and message.get("source_import_id") == source_import_id
        and message.get("message_id") == message_id
        and message.get("source_message_id") == source_message_id
        and message.get("role") == "user"
    ]
    if len(matches) != 1:
        return None
    content_parts = matches[0].get("content_parts")
    if not isinstance(content_parts, Sequence) or isinstance(content_parts, (str, bytes)):
        return None
    return matches[0]


def _m6_event_time(source_time: Any) -> dict[str, Any]:
    if not isinstance(source_time, Mapping) or source_time.get("kind") != "known":
        return {"kind": "unknown", "start": None, "end": None}
    return {
        "kind": "instant",
        "start": source_time.get("value"),
        "end": None,
    }


def _time_uncertainty(event_time: Any) -> dict[str, Any]:
    if not isinstance(event_time, Mapping):
        return {"kind": "unspecified"}
    kind = event_time.get("kind", "unspecified")
    return {
        "kind": kind,
        "precision": event_time.get("precision"),
    }


def _parse_instant(value: Any) -> datetime | None:
    if isinstance(value, datetime):
        parsed = value
    elif isinstance(value, str):
        try:
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return None
    else:
        return None
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        return None
    return parsed.astimezone(timezone.utc)


def _current_time(value: datetime | None) -> datetime:
    current = value or datetime.now(timezone.utc)
    if current.tzinfo is None or current.utcoffset() is None:
        raise ValueError("TIMEZONE_REQUIRED")
    return current.astimezone(timezone.utc)


def _abstain(reason: str, context: MultiImportSelectionContext) -> dict[str, Any]:
    return {
        "status": "abstained",
        "reason": reason,
        "answer": None,
        "selection_version": context.selection_version,
        "snapshot_version": context.snapshot_version,
        "snapshot_selection_version": context.snapshot_selection_version,
        "source_import_ids": [],
        "evidence": [],
        "method": "literal_lexical_retrieval",
    }


def _unavailable(context: MultiImportSelectionContext) -> dict[str, Any]:
    return {
        **_UNAVAILABLE,
        "selection_version": context.selection_version,
        "snapshot_version": context.snapshot_version,
        "snapshot_selection_version": context.snapshot_selection_version,
    }
