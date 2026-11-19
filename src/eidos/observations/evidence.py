"""Validation of evidence spans against original user-authored text."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any


def validate_evidence_span(
    span: Mapping[str, Any],
    candidate: Mapping[str, Any],
    messages: Sequence[Mapping[str, Any]],
) -> dict[str, Any]:
    """Return a copy with `validation_status` set from source and ownership checks."""
    result = dict(span)
    message = next((item for item in messages if item.get("message_id") == span.get("message_id")), None)
    valid = message is not None
    valid = valid and message.get("role") == "user"  # type: ignore[union-attr]
    valid = valid and span.get("user_id") == candidate.get("user_id") == message.get("user_id")  # type: ignore[union-attr]
    valid = valid and span.get("source_import_id") == candidate.get("source_import_id") == message.get("source_import_id")  # type: ignore[union-attr]
    valid = valid and span.get("observation_candidate_id") == candidate.get("observation_candidate_id")

    part = None
    if message is not None:
        part = next(
            (
                item
                for item in message.get("content_parts", [])
                if isinstance(item, Mapping) and item.get("content_part_id") == span.get("content_part_id")
            ),
            None,
        )
    valid = valid and part is not None and part.get("type") == "text"
    if part is not None and isinstance(part.get("text"), str):
        start = span.get("start_offset")
        end = span.get("end_offset")
        valid = valid and isinstance(start, int) and not isinstance(start, bool)
        valid = valid and isinstance(end, int) and not isinstance(end, bool)
        valid = valid and 0 <= start < end <= len(part["text"])  # type: ignore[operator]
        valid = valid and span.get("offset_unit") == "unicode_code_point"
    else:
        valid = False

    result["validation_status"] = "valid" if valid else "invalid"
    return result
