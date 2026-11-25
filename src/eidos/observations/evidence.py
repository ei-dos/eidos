"""Validate canonical evidence spans against preserved source messages."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
import hashlib
import hmac
from typing import Any

from eidos.observations.attribution import classify_evidence_attribution


def validate_evidence_span(
    span: Mapping[str, Any],
    candidate: Mapping[str, Any],
    messages: Sequence[Mapping[str, Any]],
    source_import: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Return a copy marked valid only when canonical provenance and offsets match.

    Contract v1 offsets are half-open Unicode code-point indexes into the exact,
    preserved text content part. No normalization or quote field is required by
    v1, so bounds are checked without modifying source content.
    """
    result = dict(span)
    attribution = classify_evidence_attribution(
        span.get("start_offset"), span.get("end_offset"), span.get("attribution")
    )
    result.update(attribution)
    message_id = span.get("message_id")
    matches = [message for message in messages if message.get("message_id") == message_id]
    valid = len(matches) == 1
    message = matches[0] if valid else None

    if message is None or message.get("role") != "user":
        valid = False
    if source_import is None:
        valid = False
    else:
        valid = valid and source_import.get("user_id") == candidate.get("user_id")
        valid = valid and source_import.get("source_import_id") == candidate.get("source_import_id")
        valid = valid and isinstance(source_import.get("source_locator"), str) and bool(source_import.get("source_locator"))
        valid = valid and isinstance(source_import.get("parser_name"), str) and bool(source_import.get("parser_name"))
        valid = valid and isinstance(source_import.get("parser_version"), str) and bool(source_import.get("parser_version"))
    if message is not None:
        valid = valid and span.get("user_id") == candidate.get("user_id") == message.get("user_id")
        valid = valid and span.get("source_import_id") == candidate.get("source_import_id") == message.get("source_import_id")
        record_locator = message.get("source_record_locator")
        provenance = message.get("provenance")
        valid = valid and isinstance(record_locator, Mapping)
        valid = valid and isinstance(provenance, Mapping)
        if isinstance(record_locator, Mapping) and source_import is not None:
            valid = valid and record_locator.get("parser_version") == source_import.get("parser_version")
            valid = valid and record_locator.get("conversation_id") == message.get("conversation_id")
            valid = valid and message.get("parser_version") == source_import.get("parser_version")
        if isinstance(record_locator, Mapping) and isinstance(provenance, Mapping):
            provenance_source_import_id = provenance.get("source_import_id")
            if provenance_source_import_id is not None:
                valid = valid and provenance_source_import_id == message.get("source_import_id")
            provenance_locator = provenance.get("source_locator")
            if provenance_locator is not None and source_import is not None:
                valid = valid and provenance_locator == source_import.get("source_locator")
            provenance_record_index = provenance.get("record_index")
            if provenance_record_index is not None:
                valid = valid and provenance_record_index == record_locator.get("record_index")
            adapter_version = provenance.get("adapter_version")
            if adapter_version is not None:
                valid = valid and adapter_version == message.get("parser_version")
        if isinstance(provenance, Mapping) and source_import is not None:
            valid = valid and isinstance(source_import.get("source_locator"), str)
    valid = valid and span.get("observation_candidate_id") == candidate.get("observation_candidate_id")
    valid = valid and span.get("offset_unit") == "unicode_code_point"

    parts: Sequence[Any] = message.get("content_parts", ()) if message is not None else ()
    matching_parts = [
        part for part in parts
        if isinstance(part, Mapping) and part.get("content_part_id") == span.get("content_part_id")
    ]
    valid = valid and len(matching_parts) == 1
    part = matching_parts[0] if len(matching_parts) == 1 else None
    if part is None or part.get("type") != "text" or not isinstance(part.get("text"), str):
        valid = False
    else:
        start, end = span.get("start_offset"), span.get("end_offset")
        integer_offsets = (
            isinstance(start, int) and not isinstance(start, bool)
            and isinstance(end, int) and not isinstance(end, bool)
        )
        valid = valid and integer_offsets
        if integer_offsets:
            offsets_in_bounds = 0 <= start < end <= len(part["text"])
            valid = valid and offsets_in_bounds
            quote_digest = span.get("quote_digest")
            if quote_digest is not None:
                if not offsets_in_bounds or not isinstance(quote_digest, str):
                    valid = False
                else:
                    selected_text = part["text"][start:end]
                    expected_digest = "sha256:utf8-span-v1:" + hashlib.sha256(
                        selected_text.encode("utf-8")
                    ).hexdigest()
                    valid = valid and hmac.compare_digest(quote_digest, expected_digest)

    valid = valid and attribution["attribution_status"] == "direct_evidence"
    result["validation_status"] = "valid" if valid else "invalid"
    return result
