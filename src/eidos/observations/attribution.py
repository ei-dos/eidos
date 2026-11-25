"""Fail-closed attribution policy for structured observation evidence spans."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any


def classify_evidence_attribution(
    evidence_start: Any,
    evidence_end: Any,
    attribution: Any,
) -> dict[str, str]:
    """Classify evidence using explicit, unverified upstream span metadata."""
    status, reason = "uncertain", "MISSING_OR_INVALID_ATTRIBUTION"
    if isinstance(attribution, Mapping):
        role, kind, adoption = (
            attribution.get("role"), attribution.get("kind"), attribution.get("adoption")
        )
        start, end = attribution.get("start_offset"), attribution.get("end_offset")
        valid_offsets = (
            isinstance(start, int) and not isinstance(start, bool)
            and isinstance(end, int) and not isinstance(end, bool)
            and isinstance(evidence_start, int) and not isinstance(evidence_start, bool)
            and isinstance(evidence_end, int) and not isinstance(evidence_end, bool)
            and 0 <= start <= evidence_start < evidence_end <= end
        )
        if kind == "third_party_quote":
            status, reason = "context_only", "THIRD_PARTY_QUOTE"
            if adoption == "ambiguous":
                status, reason = "uncertain", "AMBIGUOUS_QUOTE_ADOPTION"
        elif role == "user" and kind == "user_authored":
            if adoption == "ambiguous":
                reason = "AMBIGUOUS_ADOPTION"
            elif adoption not in {"none", "explicit"}:
                reason = "INVALID_ADOPTION"
            elif adoption == "explicit" and attribution.get("adoption_scope") != "surrounding_user_span":
                reason = "INVALID_ADOPTION_SCOPE"
            elif not valid_offsets:
                reason = "INVALID_ATTRIBUTION_OFFSETS"
            else:
                status, reason = "direct_evidence", "USER_AUTHORED_SPAN"
        elif role != "user":
            status, reason = "context_only", "NON_USER_ROLE"
    return {
        "attribution_status": status,
        "attribution_reason": reason,
        "attribution_label_verification": "unverified",
    }


def attribute_evidence_spans(
    spans: Sequence[Mapping[str, Any]],
) -> list[dict[str, Any]]:
    """Classify structured spans as direct evidence, context, or abstention.

    Each span must declare ``role`` (``user`` or another role), ``kind``
    (``user_authored`` or ``third_party_quote``), and ``adoption`` (``explicit``,
    ``none``, or ``ambiguous``). A quoted span remains context even when adopted;
    adoption only allows a separately supplied surrounding user-authored span
    with ``adoption_scope == "surrounding_user_span"`` to support a claim.
    This function does not parse text or infer these declarations.
    """
    results: list[dict[str, Any]] = []
    for source in spans:
        result = dict(source)
        role, kind, adoption = (
            source.get("role"), source.get("kind"), source.get("adoption")
        )
        status = "uncertain"
        reason = "MISSING_OR_INVALID_ATTRIBUTION"

        if role == "user" and kind == "user_authored":
            if adoption == "ambiguous":
                reason = "AMBIGUOUS_ADOPTION"
            elif adoption in {"none", "explicit"}:
                if adoption == "explicit" and source.get("adoption_scope") != "surrounding_user_span":
                    reason = "INVALID_ADOPTION_SCOPE"
                else:
                    status, reason = "direct_evidence", "USER_AUTHORED_SPAN"
        elif kind == "third_party_quote":
            status, reason = "context_only", "THIRD_PARTY_QUOTE"
            if adoption == "ambiguous":
                status, reason = "uncertain", "AMBIGUOUS_QUOTE_ADOPTION"
        elif role != "user":
            status, reason = "context_only", "NON_USER_ROLE"

        result["attribution_status"] = status
        result["attribution_reason"] = reason
        results.append(result)
    return results
