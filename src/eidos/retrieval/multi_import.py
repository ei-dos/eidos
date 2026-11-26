"""Selected-import retrieval over a current multi-import Moonphase snapshot."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Protocol

from eidos.retrieval.synthetic_answers import answer_synthetic_fixture


class CandidateRepository(Protocol):
    """Tenant-scoped source of canonical candidate exploration records."""

    def list_candidate_exploration_records_for_import(
        self, user_id: str, source_import_id: str
    ) -> list[dict[str, Any]]: ...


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
    repository: CandidateRepository,
    *,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Answer from exact evidence in the current, active selected import set.

    ``snapshot`` uses the projection shape from
    :func:`eidos.memory.multi_import.project_multi_import_moonphase`. The
    context is supplied from the tenant-scoped current selection read and must
    carry the current selection version, snapshot status, and per-import
    lifecycle metadata. The tenant-scoped repository supplies canonical
    candidate exploration records; the snapshot only limits eligible IDs.
    A stale, updating, or failed snapshot is never searched.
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
    if not callable(getattr(repository, "list_candidate_exploration_records_for_import", None)):
        raise ValueError("CANDIDATE_REPOSITORY_REQUIRED")
    if (snapshot.get("status") == "empty") != (len(observations) == 0):
        return _unavailable(context)

    answers: list[tuple[str, dict[str, Any], Mapping[str, Any], Any]] = []
    saw_unknown_time = False
    saw_conflict = False
    included_ids = set(snapshot["lineage"]["included_source_import_ids"])
    for source_import_id in sorted(context.selected_source_import_ids):
        if source_import_id not in eligible_ids or source_import_id not in included_ids:
            continue
        allowed_evidence_ids = _snapshot_evidence_ids(
            observations, source_import_id, context.tenant_id
        )
        rows = _canonical_rows_for_import(
            repository,
            context.tenant_id,
            source_import_id,
            allowed_evidence_ids,
        )
        if not rows:
            continue
        result = answer_synthetic_fixture(
            _FilteredRepository(rows),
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
                matched_row["candidate"],
                matched_row["source_messages"][0].get("event_time"),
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


class _FilteredRepository:
    def __init__(self, records: list[dict[str, Any]]) -> None:
        self.records = records

    def list_candidate_exploration_records_for_import(
        self, _user_id: str, source_import_id: str
    ) -> list[dict[str, Any]]:
        return [row for row in self.records if row["candidate"].get("source_import_id") == source_import_id]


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


def _snapshot_evidence_ids(
    observations: Sequence[Any], source_import_id: str, tenant_id: str
) -> dict[str, set[str]]:
    evidence_ids_by_candidate: dict[str, set[str]] = {}
    for projected in observations:
        if not isinstance(projected, Mapping) or projected.get("source_import_id") != source_import_id:
            continue
        observation = projected.get("observation")
        spans = projected.get("evidence")
        if (
            not isinstance(observation, Mapping)
            or projected.get("user_id") != tenant_id
            or not isinstance(spans, Sequence)
            or isinstance(spans, (str, bytes))
        ):
            continue
        candidate_id = observation.get("id")
        if not isinstance(candidate_id, str) or not candidate_id:
            continue
        evidence_ids = evidence_ids_by_candidate.setdefault(candidate_id, set())
        for span in spans:
            if not isinstance(span, Mapping):
                continue
            evidence_id = span.get("evidence_span_id")
            if isinstance(evidence_id, str) and evidence_id:
                evidence_ids.add(evidence_id)
    return evidence_ids_by_candidate


def _canonical_rows_for_import(
    repository: CandidateRepository,
    tenant_id: str,
    source_import_id: str,
    allowed_evidence_ids: dict[str, set[str]],
) -> list[dict[str, Any]]:
    if not allowed_evidence_ids:
        return []
    records = repository.list_candidate_exploration_records_for_import(
        tenant_id, source_import_id
    )
    if not isinstance(records, Sequence) or isinstance(records, (str, bytes)):
        return []
    filtered: list[dict[str, Any]] = []
    for row in records:
        if not isinstance(row, Mapping) or not isinstance(row.get("candidate"), Mapping):
            continue
        candidate = row["candidate"]
        candidate_id = candidate.get("observation_candidate_id")
        if (
            candidate.get("user_id") != tenant_id
            or candidate.get("source_import_id") != source_import_id
            or candidate_id not in allowed_evidence_ids
        ):
            continue
        evidence_spans = row.get("evidence_spans")
        if not isinstance(evidence_spans, Sequence) or isinstance(evidence_spans, (str, bytes)):
            continue
        allowed_ids = allowed_evidence_ids[candidate_id]
        selected_spans = [
            span for span in evidence_spans
            if isinstance(span, Mapping)
            and span.get("evidence_span_id") in allowed_ids
        ]
        if not selected_spans:
            continue
        filtered.append({**row, "evidence_spans": selected_spans})
    return filtered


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
