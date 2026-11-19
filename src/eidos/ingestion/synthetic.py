"""Parser for the approved canonical v1 synthetic conversation fixture."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime
import hashlib
import json
from typing import Any

SCHEMA_VERSION = "1"
KNOWN_ROLES = {"user", "assistant", "tool", "system", "developer"}


class ImportFormatError(ValueError):
    """A safe, stable error for invalid synthetic import structure."""

    def __init__(self, code: str) -> None:
        self.code = code
        super().__init__(code)


def _timestamp(value: Any) -> str:
    if not isinstance(value, str):
        raise ImportFormatError("INVALID_IMPORT_TIMESTAMP")
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as error:
        raise ImportFormatError("INVALID_IMPORT_TIMESTAMP") from error
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise ImportFormatError("INVALID_IMPORT_TIMESTAMP")
    return value


def _message_digest(role: str, sequence: int, content_parts: list[dict[str, Any]]) -> str:
    digest_parts = [{key: value for key, value in part.items() if key != "content_part_id"} for part in content_parts]
    digest_input = {"original_role": role, "sequence": sequence, "content_parts": digest_parts}
    # The supported synthetic JCS subset uses only strings, integers, arrays, and
    # objects; JSON's compact UTF-8 encoding is canonical for these fixture values.
    encoded = json.dumps(digest_input, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")
    return "sha256:jcs-rfc8785-message-v1:" + hashlib.sha256(encoded).hexdigest()


def parse_synthetic_input(
    source: Mapping[str, Any],
    import_context: Mapping[str, Any],
    source_bytes: bytes,
    parser: Mapping[str, Any],
    id_plan: Mapping[str, Any],
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Normalize raw source records into canonical v1 import and message records."""
    if not isinstance(source, Mapping) or not isinstance(source.get("messages"), list) or not source["messages"]:
        raise ImportFormatError("EMPTY_OR_INVALID_MESSAGE_LIST")
    conversation_id = source.get("conversation_id")
    parser_name, parser_version = parser.get("name"), parser.get("version")
    if not all(isinstance(v, str) and v for v in (conversation_id, parser_name, parser_version)):
        raise ImportFormatError("MISSING_PARSER_METADATA")
    if import_context.get("consent_status") != "verified" or "synthetic_fixture_processing" not in import_context.get("consent_scope_ids", []):
        raise ImportFormatError("CONSENT_SCOPE_NOT_VERIFIED")
    if import_context.get("status") not in {"completed", "completed_with_errors"}:
        raise ImportFormatError("IMPORT_NOT_COMPLETED")
    for field in ("observed_at", "recorded_at"):
        _timestamp(import_context.get(field))

    import_id = id_plan["source_import_id"]
    consent_id = id_plan["consent_record_id"]
    source_import = {
        "source_import_id": import_id,
        "user_id": import_context["user_id"],
        "source_type": import_context["source_type"],
        "source_content_hash": "sha256:raw-v1:" + hashlib.sha256(source_bytes).hexdigest(),
        "consent_record_id": consent_id,
        "consent_version": import_context["consent_version"],
        "consent_scope_ids": import_context["consent_scope_ids"],
        "consent_status": import_context["consent_status"],
        "status": import_context["status"],
        "observed_at": import_context["observed_at"],
        "recorded_at": import_context["recorded_at"],
        "source_locator": import_context["source_locator"],
        "parser_name": parser_name,
        "parser_version": parser_version,
        "failure_code": None,
        "schema_version": SCHEMA_VERSION,
    }
    messages: list[dict[str, Any]] = []
    seen_sequences: set[int] = set()
    for index, raw in enumerate(source["messages"]):
        if not isinstance(raw, Mapping):
            raise ImportFormatError("INVALID_MESSAGE_RECORD")
        role, sequence = raw.get("role"), raw.get("sequence")
        if not isinstance(role, str) or not role:
            raise ImportFormatError("MISSING_MESSAGE_ROLE")
        if not isinstance(sequence, int) or isinstance(sequence, bool) or sequence < 0 or sequence in seen_sequences:
            raise ImportFormatError("INVALID_OR_DUPLICATE_MESSAGE_SEQUENCE")
        raw_parts = raw.get("content_parts")
        if not isinstance(raw_parts, list) or not raw_parts:
            raise ImportFormatError("EMPTY_OR_INVALID_CONTENT_PARTS")
        parts: list[dict[str, Any]] = []
        for part_index, raw_part in enumerate(raw_parts):
            if not isinstance(raw_part, Mapping) or not isinstance(raw_part.get("type"), str):
                raise ImportFormatError("INVALID_CONTENT_PART")
            part = {"content_part_id": id_plan["content_part_ids"][index], "type": raw_part["type"]}
            if raw_part["type"] == "text":
                if not isinstance(raw_part.get("text"), str):
                    raise ImportFormatError("INVALID_TEXT_CONTENT_PART")
                part["text"] = raw_part["text"]
            elif "reference" in raw_part:
                part["reference"] = raw_part["reference"]
            parts.append(part)
        source_id = raw.get("source_message_id")
        if source_id is not None and (not isinstance(source_id, str) or not source_id):
            raise ImportFormatError("INVALID_SOURCE_MESSAGE_ID")
        event_time = raw.get("event_time")
        if event_time is not None and not isinstance(event_time, Mapping):
            raise ImportFormatError("INVALID_EVENT_TIME")
        seen_sequences.add(sequence)
        messages.append({
            "message_id": id_plan["message_ids"][index],
            "user_id": import_context["user_id"],
            "source_import_id": import_id,
            "conversation_id": conversation_id,
            "source_message_id": source_id,
            "source_record_locator": {"conversation_id": conversation_id, "record_index": index, "parser_version": parser_version},
            "role": role if role in KNOWN_ROLES else "unknown",
            "original_role": role,
            "sequence": sequence,
            "content_parts": parts,
            "event_time": dict(event_time) if event_time is not None else None,
            "observed_at": import_context["observed_at"],
            "recorded_at": import_context["recorded_at"],
            "parser_version": parser_version,
            "content_digest": _message_digest(role, sequence, parts),
            "provenance": {"source_locator": import_context["source_locator"], "record_index": index},
            "schema_version": SCHEMA_VERSION,
        })
    return source_import, messages
