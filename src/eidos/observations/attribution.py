"""Fail-closed attribution policy for structured observation evidence spans."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any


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
