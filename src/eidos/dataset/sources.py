"""Normalize the pinned synthetic v0.5 source-record fixture."""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
import re
from typing import Any


_ALLOWED_ROLES = frozenset({"user", "assistant", "system", "developer", "tool"})
_SHA256_PATTERN = re.compile(r"[0-9a-f]{64}\Z")
_RECORD_FIELDS = {
    "record_schema", "synthetic_only", "source_record_id",
    "conversation_group_id", "messages",
}
_MESSAGE_FIELDS = {
    "message_id", "content_part_id", "message_ordinal", "role",
    "locale", "source_time", "text",
}


class SourceValidationError(ValueError):
    """Content-free source fixture validation failure."""

    def __init__(self, code: str) -> None:
        self.code = code
        super().__init__(code)


@dataclass(frozen=True, slots=True)
class SourceMessage:
    """One preserved source message and its stable input locator."""

    message_id: str
    content_part_id: str
    message_ordinal: int
    role: str
    locale: str | None
    source_time: str | None
    text: str

    @property
    def text_codepoint_length(self) -> int:
        """Length in Unicode code points, matching Python half-open slicing."""
        return len(self.text)


@dataclass(frozen=True, slots=True)
class SourceRecord:
    """A conversation-grouped source record with messages in source order."""

    source_record_id: str
    conversation_group_id: str
    messages: tuple[SourceMessage, ...]


def _unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("DUPLICATE_JSON_KEY")
        result[key] = value
    return result


def _decode_fixture(data: bytes) -> Any:
    try:
        return json.loads(data, object_pairs_hook=_unique_object)
    except (UnicodeDecodeError, json.JSONDecodeError, ValueError, RecursionError):
        raise SourceValidationError("SOURCE_JSON_INVALID") from None


def _required_id(value: Any, error_code: str) -> str:
    if not isinstance(value, str) or not value or len(value) > 256:
        raise SourceValidationError(error_code)
    return value


def _optional_string(value: Any, error_code: str, *, maximum: int = 256) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str) or not value or len(value) > maximum:
        raise SourceValidationError(error_code)
    return value


def _parse_record(payload: Any) -> SourceRecord:
    if not isinstance(payload, dict) or set(payload) != _RECORD_FIELDS:
        raise SourceValidationError("SOURCE_RECORD_SCHEMA_INVALID")
    if payload["record_schema"] != "eidos.v05.source-record.v1" or payload["synthetic_only"] is not True:
        raise SourceValidationError("SOURCE_FIXTURE_NOT_APPROVED")
    source_record_id = _required_id(payload["source_record_id"], "SOURCE_RECORD_ID_INVALID")
    conversation_group_id = _required_id(
        payload["conversation_group_id"], "CONVERSATION_GROUP_ID_INVALID",
    )
    raw_messages = payload["messages"]
    if not isinstance(raw_messages, list) or not raw_messages:
        raise SourceValidationError("SOURCE_MESSAGES_INVALID")

    messages: list[SourceMessage] = []
    message_ids: set[str] = set()
    content_part_ids: set[str] = set()
    for expected_ordinal, raw_message in enumerate(raw_messages):
        if not isinstance(raw_message, dict) or set(raw_message) != _MESSAGE_FIELDS:
            raise SourceValidationError("SOURCE_MESSAGE_SCHEMA_INVALID")
        message_id = _required_id(raw_message["message_id"], "SOURCE_MESSAGE_ID_INVALID")
        content_part_id = _required_id(raw_message["content_part_id"], "SOURCE_CONTENT_PART_ID_INVALID")
        ordinal = raw_message["message_ordinal"]
        if not isinstance(ordinal, int) or isinstance(ordinal, bool) or ordinal != expected_ordinal:
            raise SourceValidationError("SOURCE_MESSAGE_ORDER_INVALID")
        role = raw_message["role"]
        if not isinstance(role, str) or role not in _ALLOWED_ROLES:
            raise SourceValidationError("SOURCE_ROLE_INVALID")
        locale = _optional_string(raw_message["locale"], "SOURCE_LOCALE_INVALID", maximum=64)
        source_time = _optional_string(raw_message["source_time"], "SOURCE_TIME_INVALID")
        text = raw_message["text"]
        if not isinstance(text, str):
            raise SourceValidationError("SOURCE_TEXT_INVALID")
        if message_id in message_ids or content_part_id in content_part_ids:
            raise SourceValidationError("SOURCE_LOCATOR_DUPLICATE")
        message_ids.add(message_id)
        content_part_ids.add(content_part_id)
        messages.append(SourceMessage(
            message_id=message_id,
            content_part_id=content_part_id,
            message_ordinal=ordinal,
            role=role,
            locale=locale,
            source_time=source_time,
            text=text,
        ))
    return SourceRecord(
        source_record_id=source_record_id,
        conversation_group_id=conversation_group_id,
        messages=tuple(messages),
    )


def parse_synthetic_source_record(
    data: bytes,
    *,
    expected_sha256: str | None = None,
) -> SourceRecord:
    """Parse source bytes only after an optional checksum has matched."""
    if not isinstance(data, bytes):
        raise SourceValidationError("SOURCE_BYTES_INVALID")
    if expected_sha256 is not None:
        if not isinstance(expected_sha256, str) or not _SHA256_PATTERN.fullmatch(expected_sha256):
            raise SourceValidationError("SOURCE_CHECKSUM_INVALID")
        if hashlib.sha256(data).hexdigest() != expected_sha256:
            raise SourceValidationError("SOURCE_CHECKSUM_MISMATCH")
    return _parse_record(_decode_fixture(data))
