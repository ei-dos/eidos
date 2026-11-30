"""Bind conditional v0.6 response evidence to an exact synthetic corpus span.

This adapter verifies source identity, role, offsets, text, and source time. It
does not establish semantic support or verify import, candidate, or span IDs.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
import hashlib
from typing import Any, Literal

from eidos.retrieval.v06_corpus import CORPUS_RECORD_SCHEMA_VERSION, CorpusRecord
from eidos.retrieval.v06_response_contract import (
    ResponseContractError,
    validate_response_envelope,
)


class EvidenceBindingError(ValueError):
    """Raised when an answered response cannot be bound to one corpus span."""


@dataclass(frozen=True, slots=True)
class EvidenceBindingResult:
    """Validated envelope plus explicit limits of the local binding check."""

    response: dict[str, Any]
    source_binding: Literal["verified", "not_applicable"]
    claim_bindings: tuple[Literal["verified"], ...] = ()
    claim_atomicity: Literal["not_evaluated"] = "not_evaluated"
    semantic_support: Literal["not_evaluated"] = "not_evaluated"
    source_import_id_verification: Literal["unverified"] = "unverified"
    observation_candidate_id_verification: Literal["unverified"] = "unverified"
    evidence_span_id_verification: Literal["unverified"] = "unverified"


def bind_response_evidence(
    response: Mapping[str, Any], records: Sequence[CorpusRecord]
) -> EvidenceBindingResult:
    """Validate a response and bind answered evidence to one user source span.

    ``source_record_id`` is matched to the corpus locator's record ID, while
    ``message_id`` and ``content_part_id`` remain distinct message/part IDs.
    Every claim is bound independently. Nullable source time is compared
    exactly and never inferred; semantic atomicity is not evaluated here.
    """
    try:
        validated = validate_response_envelope(response)
    except ResponseContractError as exc:
        raise EvidenceBindingError(str(exc)) from exc

    if validated["status"] == "abstained":
        return EvidenceBindingResult(response=validated, source_binding="not_applicable")
    if not isinstance(records, Sequence) or isinstance(records, (str, bytes)):
        raise EvidenceBindingError("CORPUS_RECORDS_INVALID")
    if any(not isinstance(record, CorpusRecord) for record in records):
        raise EvidenceBindingError("CORPUS_RECORD_INVALID")

    bound_claims: list[Literal["verified"]] = []
    for claim in validated["claims"]:
        evidence = claim["evidence"]
        matches = [
            record
            for record in records
            if record.source_locator.source_record_id == evidence["source_record_id"]
            and record.source_locator.message_id == evidence["message_id"]
            and record.source_locator.content_part_id == evidence["content_part_id"]
        ]
        if len(matches) != 1:
            raise EvidenceBindingError("SOURCE_LOCATOR_NOT_UNIQUE")

        record = matches[0]
        if (
            record.schema_version != CORPUS_RECORD_SCHEMA_VERSION
            or record.candidate_status != "synthetic_conditional"
        ):
            raise EvidenceBindingError("CORPUS_RECORD_STATUS_INVALID")
        expected_time_status = "provided" if record.source_locator.source_time is not None else "unknown"
        if record.source_time_status != expected_time_status:
            raise EvidenceBindingError("CORPUS_SOURCE_TIME_STATUS_MISMATCH")
        source_span = record.source_span
        if (
            not isinstance(record.text, str)
            or not isinstance(source_span.start_offset, int)
            or isinstance(source_span.start_offset, bool)
            or not isinstance(source_span.end_offset, int)
            or isinstance(source_span.end_offset, bool)
            or source_span.start_offset < 0
            or source_span.end_offset < source_span.start_offset
            or source_span.end_offset > len(record.text)
            or source_span.text_sha256
            != hashlib.sha256(record.text.encode("utf-8")).hexdigest()
        ):
            raise EvidenceBindingError("CORPUS_SOURCE_SPAN_INVALID")
        if record.source_locator.role != "user":
            raise EvidenceBindingError("SOURCE_ROLE_NOT_USER")
        if evidence["source_time"] != record.source_locator.source_time:
            raise EvidenceBindingError("SOURCE_TIME_MISMATCH")

        start, end = evidence["start_offset"], evidence["end_offset"]
        if start < source_span.start_offset or end > source_span.end_offset:
            raise EvidenceBindingError("SOURCE_SPAN_OUT_OF_BOUNDS")
        if record.text[start:end] != evidence["exact_text"]:
            raise EvidenceBindingError("SOURCE_SPAN_TEXT_MISMATCH")
        bound_claims.append("verified")

    return EvidenceBindingResult(
        response=validated,
        source_binding="verified",
        claim_bindings=tuple(bound_claims),
    )
