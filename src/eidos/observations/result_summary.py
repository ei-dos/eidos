"""Content-free observation result summary for framework-neutral callers."""

from __future__ import annotations

from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any


_SAFE_HOLD_REASONS = frozenset(
    {
        "EVIDENCE_ATTRIBUTION_UNVERIFIED_OR_INSUFFICIENT",
        "INSUFFICIENT_VALID_EVIDENCE",
        "NO_DETERMINISTIC_RULE_MATCH",
    }
)


@dataclass(frozen=True)
class ObservationResultSummary:
    """Safe counts for a UI/API to present after synthetic extraction."""

    status: str
    candidate_count: int
    reviewable_count: int
    held_count: int
    hold_reason_counts: tuple[tuple[str, int], ...]


def summarize_observation_result(
    candidates: Sequence[Mapping[str, Any]],
    evidence_spans: Sequence[Mapping[str, Any]],
    holds: Sequence[Mapping[str, Any]] = (),
) -> ObservationResultSummary:
    """Project records to counts without exposing text, claims, or identifiers.

    A candidate is reviewable only when explicitly marked displayable, in the
    evidence-validated state, and supported by at least one valid evidence span.
    Every other candidate is counted as held. Unknown hold reasons are collapsed
    to a stable generic category rather than copied into the result.
    """
    evidence_by_candidate: dict[Any, list[Mapping[str, Any]]] = {}
    for span in evidence_spans:
        key = span.get("observation_candidate_id")
        if isinstance(key, str):
            evidence_by_candidate.setdefault(key, []).append(span)

    reviewable_count = 0
    for candidate in candidates:
        linked = evidence_by_candidate.get(candidate.get("observation_candidate_id"), [])
        if (
            candidate.get("candidate_status") == "evidence_validated"
            and candidate.get("displayable") is True
            and linked
            and all(
                span.get("validation_status") == "valid"
                and span.get("attribution_status") == "direct_evidence"
                and span.get("label_verification") == "verified"
                for span in linked
            )
        ):
            reviewable_count += 1

    candidate_count = len(candidates)
    held_count = candidate_count - reviewable_count
    reason_counts: Counter[str] = Counter()
    for hold in holds:
        reason = hold.get("reason")
        safe_reason = (
            reason
            if isinstance(reason, str) and reason in _SAFE_HOLD_REASONS
            else "INSUFFICIENT_VALID_EVIDENCE"
        )
        reason_counts[safe_reason] += 1
    if held_count and not reason_counts:
        reason_counts["INSUFFICIENT_VALID_EVIDENCE"] = held_count

    if candidate_count == 0:
        status = "abstained" if holds else "empty"
    elif reviewable_count == 0:
        status = "held"
    elif held_count:
        status = "partial"
    else:
        status = "review_ready"
    return ObservationResultSummary(
        status=status,
        candidate_count=candidate_count,
        reviewable_count=reviewable_count,
        held_count=held_count,
        hold_reason_counts=tuple(sorted(reason_counts.items())),
    )
