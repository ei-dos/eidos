"""Validate canonical evidence spans against preserved source messages."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any


def validate_evidence_span(
    span: Mapping[str, Any],
    candidate: Mapping[str, Any],
    messages: Sequence[Mapping[str, Any]],
) -> dict[str, Any]:
    """Return a copy marked valid only when ownership, role, and offsets match.

    Contract v1 offsets are half-open Unicode code-point indexes into the exact,
    preserved text content part. No normalization or quote field is required by
    v1, so bounds are checked without modifying source content.
    """
    result = dict(span)
    message_id = span.get("message_id")
    matches = [message for message in messages if message.get("message_id") == message_id]
    valid = len(matches) == 1
    message = matches[0] if valid else None

    if message is None or message.get("role") != "user":
        valid = False
    if message is not None:
        valid = valid and span.get("user_id") == candidate.get("user_id") == message.get("user_id")
        valid = valid and span.get("source_import_id") == candidate.get("source_import_id") == message.get("source_import_id")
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
            valid = valid and 0 <= start < end <= len(part["text"])

    result["validation_status"] = "valid" if valid else "invalid"
    return result
