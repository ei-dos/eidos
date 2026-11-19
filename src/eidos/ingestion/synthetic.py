"""Parser for the approved synthetic vertical-slice fixture format."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime
from typing import Any

SCHEMA_VERSION = "1"
KNOWN_ROLES = {"user", "assistant", "tool", "system", "developer"}
IMPORT_STATUSES = {
    "created", "validating", "processing", "completed", "completed_with_errors",
    "failed", "cancelled", "deletion_pending", "deleted",
}


class ImportFormatError(ValueError):
    """A safe, stable error for invalid synthetic import structure."""

    def __init__(self, code: str) -> None:
        self.code = code
        super().__init__(code)


def parse_synthetic_input(source: Mapping[str, Any]) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Normalize fixture input into v1 SourceImport and Message records.

    IDs and digest placeholders are supplied by the synthetic fixture. This
    adapter intentionally does not define production ID or digest policies.
    Text content is copied exactly, without normalization or translation.
    """
    if not isinstance(source, Mapping) or not isinstance(source.get("source_import"), Mapping):
        raise ImportFormatError("INVALID_SOURCE_IMPORT")
    source_import = source["source_import"]
    required_import = (
        "source_import_id", "user_id", "source_type", "source_content_hash", "consent_version",
        "status", "observed_at", "recorded_at", "source_locator",
    )
    if any(not isinstance(source_import.get(key), str) or not source_import[key] for key in required_import):
        raise ImportFormatError("MISSING_SOURCE_IMPORT_FIELD")
    if source_import["status"] not in IMPORT_STATUSES:
        raise ImportFormatError("INVALID_IMPORT_STATUS")
    for field in ("observed_at", "recorded_at"):
        try:
            timestamp = datetime.fromisoformat(source_import[field].replace("Z", "+00:00"))
        except ValueError as error:
            raise ImportFormatError("INVALID_IMPORT_TIMESTAMP") from error
        if timestamp.tzinfo is None or timestamp.utcoffset() is None:
            raise ImportFormatError("INVALID_IMPORT_TIMESTAMP")
    if not isinstance(source.get("messages"), list) or not source["messages"]:
        raise ImportFormatError("EMPTY_OR_INVALID_MESSAGE_LIST")
    conversation_id = source.get("conversation_id")
    parser_name = source.get("parser_name")
    parser_version = source.get("parser_version")
    if not all(isinstance(value, str) and value for value in (conversation_id, parser_name, parser_version)):
        raise ImportFormatError("MISSING_PARSER_METADATA")

    canonical_import = {
        **{key: source_import[key] for key in required_import},
        "parser_name": parser_name,
        "parser_version": parser_version,
        "failure_code": None,
        "schema_version": SCHEMA_VERSION,
    }

    messages: list[dict[str, Any]] = []
    seen_source_ids: set[str] = set()
    seen_message_ids: set[str] = set()
    seen_part_ids: set[str] = set()
    seen_sequences: set[int] = set()
    user_id = canonical_import["user_id"]
    import_id = canonical_import["source_import_id"]
    for record_index, raw_message in enumerate(source["messages"]):
        if not isinstance(raw_message, Mapping):
            raise ImportFormatError("INVALID_MESSAGE_RECORD")
        message_id = raw_message.get("assigned_message_id")
        source_message_id = raw_message.get("source_message_id")
        role = raw_message.get("role")
        sequence = raw_message.get("sequence")
        content_parts = raw_message.get("content_parts")
        content_digest = raw_message.get("content_digest")
        if not all(isinstance(value, str) and value for value in (message_id, source_message_id, role, content_digest)):
            raise ImportFormatError("MISSING_MESSAGE_IDENTITY")
        if source_message_id in seen_source_ids:
            raise ImportFormatError("DUPLICATE_SOURCE_MESSAGE_ID")
        if message_id in seen_message_ids:
            raise ImportFormatError("DUPLICATE_MESSAGE_ID")
        if not isinstance(sequence, int) or isinstance(sequence, bool) or sequence < 0 or sequence in seen_sequences:
            raise ImportFormatError("INVALID_OR_DUPLICATE_MESSAGE_SEQUENCE")
        if not isinstance(content_parts, list) or not content_parts:
            raise ImportFormatError("EMPTY_OR_INVALID_CONTENT_PARTS")
        for part in content_parts:
            if (
                not isinstance(part, Mapping)
                or not isinstance(part.get("content_part_id"), str)
                or not part["content_part_id"]
                or not isinstance(part.get("type"), str)
                or not part["type"]
            ):
                raise ImportFormatError("INVALID_CONTENT_PART")
            if part["content_part_id"] in seen_part_ids:
                raise ImportFormatError("DUPLICATE_CONTENT_PART_ID")
            if part.get("type") == "text" and not isinstance(part.get("text"), str):
                raise ImportFormatError("INVALID_TEXT_CONTENT_PART")
        event_time = raw_message.get("event_time")
        event_time_precision = raw_message.get("event_time_precision")
        if event_time is not None and not isinstance(event_time, str):
            raise ImportFormatError("INVALID_EVENT_TIME")
        if event_time_precision is not None and not isinstance(event_time_precision, str):
            raise ImportFormatError("INVALID_EVENT_TIME_PRECISION")

        seen_source_ids.add(source_message_id)
        seen_message_ids.add(message_id)
        seen_sequences.add(sequence)
        seen_part_ids.update(part["content_part_id"] for part in content_parts)
        messages.append(
            {
                "message_id": message_id,
                "user_id": user_id,
                "source_import_id": import_id,
                "conversation_id": conversation_id,
                "source_message_id": source_message_id,
                "role": role if role in KNOWN_ROLES else "unknown",
                "original_role": role,
                "sequence": sequence,
                "content_parts": [dict(part) for part in content_parts],
                "event_time": event_time,
                "event_time_precision": event_time_precision,
                "observed_at": canonical_import["observed_at"],
                "recorded_at": canonical_import["recorded_at"],
                "parser_version": parser_version,
                "content_digest": content_digest,
                "provenance": {
                    "source_locator": canonical_import["source_locator"],
                    "record_index": record_index,
                },
                "schema_version": SCHEMA_VERSION,
            }
        )
    return canonical_import, messages
