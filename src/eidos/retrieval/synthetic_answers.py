"""Deterministic evidence search limited to one synthetic source import."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import date, datetime
import re
from typing import Any, Protocol


class CandidateRepository(Protocol):
    """Tenant-scoped read interface implemented by canonical storage."""

    def list_candidate_exploration_records_for_import(
        self, user_id: str, source_import_id: str
    ) -> list[dict[str, Any]]: ...


_TOKEN = re.compile(r"[a-z0-9]+", re.IGNORECASE)
_TIME_TERMS = frozenset({"when", "date", "dated", "time", "timeline", "before", "after"})
_STOP_WORDS = frozenset({"a", "an", "and", "did", "do", "does", "i", "me", "my", "the", "what", "which", "you"})


def answer_synthetic_fixture(
    repository: CandidateRepository,
    user_id: str,
    source_import_id: str,
    question: str,
    *,
    dimension_id: str | None = None,
    source_message_id: str | None = None,
    time_from: str | None = None,
    time_to: str | None = None,
) -> dict[str, Any]:
    """Return only claims grounded in exact, validated user evidence.

    This adapter intentionally performs literal lexical retrieval rather than
    model inference. The import ID is mandatory so a query cannot span imports.
    """
    if not isinstance(user_id, str) or not user_id:
        raise ValueError("AUTHENTICATED_USER_REQUIRED")
    if not isinstance(source_import_id, str) or not source_import_id:
        raise ValueError("SINGLE_SOURCE_IMPORT_REQUIRED")
    if not isinstance(question, str) or not question.strip():
        raise ValueError("QUESTION_REQUIRED")
    lower_bound = _parse_date(time_from, "INVALID_TIME_FROM")
    upper_bound = _parse_date(time_to, "INVALID_TIME_TO")
    if lower_bound and upper_bound and lower_bound > upper_bound:
        raise ValueError("INVALID_TIME_RANGE")

    rows = repository.list_candidate_exploration_records_for_import(
        user_id, source_import_id
    )
    within_import = [
        row for row in rows
        if isinstance(row, Mapping)
        and isinstance(row.get("candidate"), Mapping)
        and row["candidate"].get("source_import_id") == source_import_id
    ]
    if dimension_id is not None:
        within_import = [
            row for row in within_import
            if row["candidate"].get("dimension_id") == dimension_id
        ]

    query_terms = _terms(question)
    time_requested = bool(query_terms & _TIME_TERMS) or lower_bound is not None or upper_bound is not None
    matched: list[tuple[Mapping[str, Any], Mapping[str, Any], Mapping[str, Any], str]] = []
    unknown_time_match = False
    for row in within_import:
        candidate = row["candidate"]
        if candidate.get("candidate_status") != "evidence_validated":
            continue
        source_message, evidence, exact_text = _validated_evidence(row, source_message_id)
        if source_message is None or evidence is None:
            continue
        if not _matches_query(candidate, query_terms, exact_text):
            continue
        event_day = _event_day(source_message.get("source_message_time"))
        if time_requested:
            if event_day is None:
                unknown_time_match = True
                continue
            if lower_bound and event_day < lower_bound:
                continue
            if upper_bound and event_day > upper_bound:
                continue
        matched.append((candidate, source_message, evidence, exact_text))

    if not matched:
        if unknown_time_match:
            return _abstain("unknown_time", source_import_id)
        return _abstain("unsupported_or_no_matching_evidence", source_import_id)

    claims = {str(candidate.get("claim", "")).strip() for candidate, *_ in matched}
    if len(claims) != 1:
        return _abstain("conflicting_evidence", source_import_id)

    candidate, message, evidence, exact_text = matched[0]
    claim = next(iter(claims))
    return {
        "status": "answered",
        "answer": claim,
        "source_import_id": source_import_id,
        "dimension_id": candidate.get("dimension_id"),
        "evidence": {
            "observation_candidate_id": candidate.get("observation_candidate_id"),
            "message_id": message.get("message_id"),
            "source_message_id": message.get("source_message_id"),
            "evidence_span_id": evidence.get("evidence_span_id"),
            "exact_text": exact_text,
            "start_offset": evidence.get("start_offset"),
            "end_offset": evidence.get("end_offset"),
            "event_time": message.get("event_time"),
        },
        "method": "literal_lexical_retrieval",
    }


def _validated_evidence(
    row: Mapping[str, Any], source_message_id: str | None
) -> tuple[Mapping[str, Any] | None, Mapping[str, Any] | None, str | None]:
    candidate = row["candidate"]
    for evidence in row.get("evidence_spans", ()):
        if not isinstance(evidence, Mapping):
            continue
        if (
            evidence.get("validation_status") != "valid"
            or evidence.get("attribution_status") != "direct_evidence"
            or evidence.get("label_verification") != "verified"
            or evidence.get("observation_candidate_id") != candidate.get("observation_candidate_id")
            or evidence.get("source_import_id") != candidate.get("source_import_id")
        ):
            continue
        for message in row.get("source_messages", ()):
            if not isinstance(message, Mapping) or message.get("message_id") != evidence.get("message_id"):
                continue
            if source_message_id and message.get("source_message_id") != source_message_id:
                continue
            if message.get("role") != "user" or message.get("source_import_id") != candidate.get("source_import_id"):
                continue
            start, end = evidence.get("start_offset"), evidence.get("end_offset")
            if (
                not isinstance(start, int) or isinstance(start, bool)
                or not isinstance(end, int) or isinstance(end, bool)
                or start < 0 or end <= start
            ):
                continue
            for part in message.get("content_parts", ()):
                if (
                    isinstance(part, Mapping)
                    and part.get("content_part_id") == evidence.get("content_part_id")
                    and part.get("type") == "text"
                    and isinstance(part.get("text"), str)
                    and end <= len(part["text"])
                ):
                    text = part["text"][start:end]
                    if text:
                        return message, evidence, text
    return None, None, None


def _matches_query(
    candidate: Mapping[str, Any], query_terms: set[str], exact_text: str
) -> bool:
    if not query_terms:
        return True
    claim_terms = _terms(str(candidate.get("claim", "")))
    searchable = claim_terms | _terms(exact_text)
    meaningful = query_terms - _STOP_WORDS - _TIME_TERMS
    if not meaningful:
        return bool(searchable)
    return any(_term_matches(term, searchable) for term in meaningful)


def _term_matches(term: str, searchable: set[str]) -> bool:
    return any(value == term or value.startswith(term) or term.startswith(value) for value in searchable)


def _terms(value: str) -> set[str]:
    return {token.casefold() for token in _TOKEN.findall(value)}


def _parse_date(value: str | None, error: str) -> date | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValueError(error)
    try:
        return date.fromisoformat(value)
    except ValueError as exception:
        raise ValueError(error) from exception


def _event_day(value: Any) -> date | None:
    if isinstance(value, datetime):
        return value.date() if value.tzinfo is not None else None
    if isinstance(value, str):
        try:
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            try:
                return date.fromisoformat(value)
            except ValueError:
                return None
        return parsed.date() if parsed.tzinfo is not None else None
    if isinstance(value, Mapping):
        start = value.get("start")
        kind = value.get("kind")
        if kind in {"unknown", "unspecified"} or start is None:
            return None
        return _event_day(start)
    return None


def _abstain(reason: str, source_import_id: str) -> dict[str, Any]:
    return {
        "status": "abstained",
        "reason": reason,
        "source_import_id": source_import_id,
        "answer": None,
        "evidence": [],
        "method": "literal_lexical_retrieval",
    }
