"""Parser for the approved canonical v1 synthetic conversation fixture."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import datetime
import hashlib
import json
from typing import Any

from eidos.memory.source_time import inspect_source_time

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


def _content_part_ids(id_plan: Mapping[str, Any], message_index: int, part_count: int) -> list[str]:
    """Read allocated part IDs while retaining compatibility with v1 golden plans."""
    planned = id_plan.get("content_part_ids")
    if not isinstance(planned, list) or message_index >= len(planned):
        raise ImportFormatError("INVALID_CONTENT_PART")
    entry = planned[message_index]
    # Existing v1 plans allocate one ID per message. Accept that shape only for
    # single-part messages; multi-part messages need an explicit ID per part.
    if isinstance(entry, str):
        ids = [entry] if part_count == 1 else []
    elif isinstance(entry, list):
        ids = entry
    else:
        ids = []
    if (
        len(ids) != part_count
        or any(not isinstance(value, str) or not value for value in ids)
        or len(set(ids)) != len(ids)
    ):
        raise ImportFormatError("INVALID_CONTENT_PART")
    return ids


def parse_synthetic_input(
    source: Mapping[str, Any],
    import_context: Mapping[str, Any],
    source_bytes: bytes,
    parser: Mapping[str, Any],
    id_plan: Mapping[str, Any],
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Normalize raw source records into canonical v1 import and message records."""
    if (
        not isinstance(source, Mapping)
        or not isinstance(import_context, Mapping)
        or not isinstance(parser, Mapping)
        or not isinstance(id_plan, Mapping)
        or not isinstance(source_bytes, bytes)
        or not isinstance(source.get("messages"), list)
        or not source["messages"]
    ):
        raise ImportFormatError("EMPTY_OR_INVALID_MESSAGE_LIST")
    conversation_id = source.get("conversation_id")
    parser_name, parser_version = parser.get("name"), parser.get("version")
    if not all(isinstance(v, str) and v for v in (conversation_id, parser_name, parser_version)):
        raise ImportFormatError("MISSING_PARSER_METADATA")
    scopes = import_context.get("consent_scope_ids")
    if (
        import_context.get("consent_status") != "verified"
        or not isinstance(scopes, list)
        or "synthetic_fixture_processing" not in scopes
    ):
        raise ImportFormatError("CONSENT_SCOPE_NOT_VERIFIED")
    if import_context.get("status") not in {"completed", "completed_with_errors"}:
        raise ImportFormatError("IMPORT_NOT_COMPLETED")
    required_context = ("user_id", "source_type", "consent_version", "source_locator")
    if any(not isinstance(import_context.get(field), str) or not import_context[field] for field in required_context):
        raise ImportFormatError("INVALID_MESSAGE_RECORD")
    for field in ("observed_at", "recorded_at"):
        _timestamp(import_context.get(field))

    import_id = id_plan.get("source_import_id")
    consent_id = id_plan.get("consent_record_id")
    if any(not isinstance(value, str) or not value for value in (import_id, consent_id)):
        raise ImportFormatError("INVALID_MESSAGE_RECORD")
    message_ids = id_plan.get("message_ids")
    if (
        not isinstance(message_ids, list)
        or len(message_ids) != len(source["messages"])
        or any(not isinstance(value, str) or not value for value in message_ids)
    ):
        raise ImportFormatError("INVALID_MESSAGE_RECORD")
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
    seen_content_part_ids: set[str] = set()
    seen_source_message_ids: set[str] = set()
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
        part_ids = _content_part_ids(id_plan, index, len(raw_parts))
        if any(part_id in seen_content_part_ids for part_id in part_ids):
            raise ImportFormatError("INVALID_CONTENT_PART")
        for part_index, raw_part in enumerate(raw_parts):
            if (
                not isinstance(raw_part, Mapping)
                or not isinstance(raw_part.get("type"), str)
                or not raw_part["type"]
            ):
                raise ImportFormatError("INVALID_CONTENT_PART")
            part = {"content_part_id": part_ids[part_index], "type": raw_part["type"]}
            if raw_part["type"] == "text":
                if not isinstance(raw_part.get("text"), str):
                    raise ImportFormatError("INVALID_TEXT_CONTENT_PART")
                part["text"] = raw_part["text"]
            elif "reference" in raw_part:
                reference = raw_part["reference"]
                if reference is not None and not isinstance(reference, str):
                    raise ImportFormatError("INVALID_CONTENT_PART")
                part["reference"] = reference
            parts.append(part)
        seen_content_part_ids.update(part_ids)
        source_id = raw.get("source_message_id")
        if source_id is not None and (not isinstance(source_id, str) or not source_id):
            raise ImportFormatError("INVALID_SOURCE_MESSAGE_ID")
        if source_id is not None and source_id in seen_source_message_ids:
            raise ImportFormatError("DUPLICATE_SOURCE_MESSAGE_ID")
        event_time = raw.get("event_time")
        if event_time is not None and not isinstance(event_time, Mapping):
            raise ImportFormatError("INVALID_EVENT_TIME")
        seen_sequences.add(sequence)
        if source_id is not None:
            seen_source_message_ids.add(source_id)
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


def parse_synthetic_input_with_source_time(
    source: Mapping[str, Any],
    import_context: Mapping[str, Any],
    source_bytes: bytes,
    parser: Mapping[str, Any],
    id_plan: Mapping[str, Any],
    source_time_field_path: Sequence[str],
    source_time_adapter_version: str,
) -> tuple[dict[str, Any], list[dict[str, Any]], dict[str, dict[str, Any]]]:
    """Return canonical synthetic records plus a non-persisted source-time sidecar.

    The caller-selected path is relative to each raw message. Sidecar entries
    are keyed by canonical message ID and are deliberately kept outside
    ``event_time`` and canonical ``provenance`` until a persistence contract is
    approved. No provider field semantics or fallback clock is assumed.
    """
    if not isinstance(source_time_adapter_version, str) or not source_time_adapter_version:
        raise ImportFormatError("INVALID_SOURCE_TIME_ADAPTER_VERSION")
    source_import, messages = parse_synthetic_input(
        source, import_context, source_bytes, parser, id_plan
    )
    source_times: dict[str, dict[str, Any]] = {}
    for raw_message, message in zip(source["messages"], messages, strict=True):
        try:
            source_time = inspect_source_time(raw_message, source_time_field_path)
        except ValueError as error:
            raise ImportFormatError(str(error)) from error
        source_times[message["message_id"]] = {
            "adapter_version": source_time_adapter_version,
            "source_field_path": list(source_time.source_field_path),
            "status": source_time.status,
            "source_value": source_time.source_value,
            "timezone_present": source_time.timezone_present,
            "fractional_precision": source_time.fractional_precision,
            "parsed_instant": None,
        }
    return source_import, messages, source_times
