"""Candidate validator for the conditional v0.6 M2 response envelope.

This module validates response metadata only. It does not retrieve evidence,
interpret query text, or establish that a candidate is eligible for M6.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any


ABSTENTION_REASONS = frozenset(
    {
        "unsupported",
        "unknown_time",
        "conflict",
        "ambiguity",
    }
)

_ANSWER_KEYS = frozenset({"status", "claims", "requires_source_time"})
_ABSTAIN_KEYS = frozenset({"status", "reason", "evidence", "requires_source_time"})
_EVIDENCE_KEYS = frozenset(
    {
        "source_import_id",
        "observation_candidate_id",
        "message_id",
        "source_record_id",
        "content_part_id",
        "evidence_span_id",
        "start_offset",
        "end_offset",
        "exact_text",
        "source_time",
    }
)


class ResponseContractError(ValueError):
    """Raised when an envelope violates the candidate response contract."""


def validate_response_envelope(response: Mapping[str, Any]) -> dict[str, Any]:
    """Validate and return a shallow copy of an answered or abstained envelope.

    Each answered claim carries its own exact evidence reference. Abstained
    responses carry no evidence. ``source_time`` may be null; event time and
    import processing time are intentionally not accepted as substitutes.
    This metadata check does not assess whether claim text is semantically
    atomic; each item is contractually intended to contain one claim.
    """
    if not isinstance(response, Mapping):
        raise ResponseContractError("RESPONSE_MUST_BE_MAPPING")

    status = response.get("status")
    requires_source_time = response.get("requires_source_time")
    if not isinstance(requires_source_time, bool):
        raise ResponseContractError("SOURCE_TIME_REQUIREMENT_INVALID")
    if status == "answered":
        if set(response) != _ANSWER_KEYS:
            raise ResponseContractError("ANSWERED_ENVELOPE_KEYS_INVALID")
        claims = response.get("claims")
        if not isinstance(claims, list) or not claims:
            raise ResponseContractError("CLAIMS_REQUIRED")
        validated_claims: list[dict[str, Any]] = []
        for claim in claims:
            if not isinstance(claim, Mapping) or set(claim) != {"claim", "evidence"}:
                raise ResponseContractError("CLAIM_ENVELOPE_INVALID")
            claim_text = claim.get("claim")
            if not isinstance(claim_text, str) or not claim_text.strip():
                raise ResponseContractError("CLAIM_REQUIRED")
            evidence = claim.get("evidence")
            if not isinstance(evidence, Mapping):
                raise ResponseContractError("EXACT_EVIDENCE_REFERENCE_REQUIRED")
            _validate_evidence(evidence)
            if requires_source_time and evidence.get("source_time") is None:
                raise ResponseContractError("REQUIRED_SOURCE_TIME_UNKNOWN")
            validated_claims.append({"claim": claim_text, "evidence": dict(evidence)})
        return {
            "status": status,
            "claims": validated_claims,
            "requires_source_time": requires_source_time,
        }

    if status == "abstained":
        if set(response) != _ABSTAIN_KEYS:
            raise ResponseContractError("ABSTAINED_ENVELOPE_KEYS_INVALID")
        reason = response.get("reason")
        if not isinstance(reason, str) or reason not in ABSTENTION_REASONS:
            raise ResponseContractError("ABSTENTION_REASON_INVALID")
        evidence = response.get("evidence")
        if evidence != []:
            raise ResponseContractError("ABSTENTION_MUST_NOT_CITE_EVIDENCE")
        return {
            "status": status,
            "reason": reason,
            "evidence": [],
            "requires_source_time": requires_source_time,
        }

    raise ResponseContractError("RESPONSE_STATUS_INVALID")


def _validate_evidence(evidence: Mapping[str, Any]) -> None:
    if set(evidence) != _EVIDENCE_KEYS:
        raise ResponseContractError("EVIDENCE_REFERENCE_KEYS_INVALID")
    for field in _EVIDENCE_KEYS - {"start_offset", "end_offset", "exact_text", "source_time"}:
        value = evidence.get(field)
        if not isinstance(value, str) or not value.strip():
            raise ResponseContractError("EVIDENCE_IDENTITY_REQUIRED")
    start, end = evidence.get("start_offset"), evidence.get("end_offset")
    if (
        not isinstance(start, int)
        or isinstance(start, bool)
        or not isinstance(end, int)
        or isinstance(end, bool)
        or start < 0
        or end <= start
    ):
        raise ResponseContractError("EVIDENCE_OFFSETS_INVALID")
    quote = evidence.get("exact_text")
    if not isinstance(quote, str) or not quote:
        raise ResponseContractError("EVIDENCE_TEXT_REQUIRED")
    if end - start != len(quote):
        raise ResponseContractError("EVIDENCE_SPAN_LENGTH_MISMATCH")
    source_time = evidence.get("source_time")
    if source_time is not None and (not isinstance(source_time, str) or not source_time.strip()):
        raise ResponseContractError("SOURCE_TIME_INVALID")
