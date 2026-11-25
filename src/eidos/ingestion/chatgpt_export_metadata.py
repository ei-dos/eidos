"""Metadata-only audit for synthetic fixtures using unverified field hypotheses.

This module never decodes or returns non-allowlisted JSON string values. It
skips each ``content`` subtree as opaque JSON syntax and summarizes only the
candidate timestamp fields listed in ``CHATGPT_EXPORT_METADATA_FIELD_MANIFEST``.
The field names are hypotheses from community-inferred examples, not a verified
OpenAI export contract.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from io import BytesIO
import json
import re
from typing import Any
from zipfile import BadZipFile, ZipFile
from zlib import error as ZlibError

from eidos.ingestion.synthetic import ImportFormatError
from eidos.ingestion.upload_preflight import UploadPreflightLimits, preflight_zip_upload


CHATGPT_EXPORT_METADATA_FIELD_MANIFEST: dict[str, Any] = {
    "manifest_version": "1",
    "contract_status": "candidate_fields_unverified",
    "allowed_timestamp_paths": [
        "$.create_time",
        "$.update_time",
        "$.mapping[*].message.create_time",
        "$.mapping[*].message.update_time",
        "$[*].create_time",
        "$[*].update_time",
        "$[*].mapping[*].message.create_time",
        "$[*].mapping[*].message.update_time",
    ],
    "allowed_value_metadata": ["json_type", "string_format", "timezone_presence", "fractional_precision"],
    "max_timestamp_literal_bytes_for_classification": 128,
    "forbidden_value_paths": ["**.content", "**.content.parts", "**.message.text"],
    "identifier_values_returned": False,
    "timestamp_values_returned": False,
}


_ALLOWED_TIMESTAMP_PATHS = {
    ("create_time",),
    ("update_time",),
    ("mapping", "*", "message", "create_time"),
    ("mapping", "*", "message", "update_time"),
    ("*", "create_time"),
    ("*", "update_time"),
    ("*", "mapping", "*", "message", "create_time"),
    ("*", "mapping", "*", "message", "update_time"),
}
_CONVERSATION_MEMBER = re.compile(r"conversations(?:-\d+)?\.json\Z")
_DATE_BYTES = re.compile(rb"\d{4}-\d{2}-\d{2}\Z")
_DATETIME_BYTES = re.compile(rb"\d{4}-\d{2}-\d{2}[Tt]\d{2}:\d{2}:\d{2}(?:\.(\d+))?(Z|[+-]\d{2}:?\d{2})?\Z", re.IGNORECASE)
_JSON_NUMBER = re.compile(r"-?(?:0|[1-9]\d*)(?:\.\d+)?(?:[eE][+-]?\d+)?\Z")
_MAX_DECODED_KEY_BYTES = 256
_MAX_TIMESTAMP_LITERAL_BYTES = 128


@dataclass
class _FieldSummary:
    types: Counter[str]
    string_formats: Counter[str]
    timezone_presence: Counter[str]
    fractional_precision: Counter[str]

    @classmethod
    def empty(cls) -> _FieldSummary:
        return cls(Counter(), Counter(), Counter(), Counter())

    def as_dict(self) -> dict[str, Any]:
        return {
            "occurrences": sum(self.types.values()),
            "json_types": dict(sorted(self.types.items())),
            "string_formats": dict(sorted(self.string_formats.items())),
            "timezone_presence": dict(sorted(self.timezone_presence.items())),
            "fractional_precision_digits": dict(sorted(self.fractional_precision.items())),
        }


class _MetadataScanner:
    """Small JSON syntax scanner that decodes only keys and allowlisted times."""

    def __init__(self, raw: bytes) -> None:
        self.raw = raw
        self.pos = 0
        self.fields: dict[str, _FieldSummary] = {}
        self.conversation_count = 0
        self.root_item_count = 0

    def scan(self) -> tuple[str, int, dict[str, _FieldSummary]]:
        self._ws()
        if self._peek() == "[":
            root = "array"
            self._array(("*",), count_conversations=True)
        elif self._peek() == "{":
            root = "object"
            self._object(())
            self.conversation_count = 1
        else:
            raise ImportFormatError("UNSUPPORTED_CHATGPT_EXPORT_SHAPE")
        self._ws()
        if self.pos != len(self.raw):
            raise ImportFormatError("INVALID_CHATGPT_EXPORT_JSON")
        return root, self.conversation_count, self.fields

    def _peek(self) -> str:
        if self.pos >= len(self.raw):
            return ""
        return chr(self.raw[self.pos])

    def _ws(self) -> None:
        while self.pos < len(self.raw) and self.raw[self.pos] in b" \t\r\n":
            self.pos += 1

    def _expect(self, char: str) -> None:
        self._ws()
        if self._peek() != char:
            raise ImportFormatError("INVALID_CHATGPT_EXPORT_JSON")
        self.pos += 1

    def _string(self, *, decode: bool, return_literal: bool = False) -> str | bytes | None:
        self._ws()
        if self._peek() != '"':
            raise ImportFormatError("INVALID_CHATGPT_EXPORT_JSON")
        start = self.pos
        self.pos += 1
        escaped = False
        while self.pos < len(self.raw):
            byte = self.raw[self.pos]
            self.pos += 1
            if escaped:
                if byte == ord("u"):
                    digits = self.raw[self.pos : self.pos + 4]
                    if len(digits) != 4 or not re.fullmatch(rb"[0-9a-fA-F]{4}", digits):
                        raise ImportFormatError("INVALID_CHATGPT_EXPORT_JSON")
                    self.pos += 4
                elif byte not in b'"\\/bfnrt':
                    raise ImportFormatError("INVALID_CHATGPT_EXPORT_JSON")
                escaped = False
            elif byte == 0x5C:
                escaped = True
            elif byte == 0x22:
                if not decode:
                    return self.raw[start + 1 : self.pos - 1] if return_literal else None
                if self.pos - start > _MAX_DECODED_KEY_BYTES:
                    raise ImportFormatError("CHATGPT_METADATA_KEY_TOO_LARGE")
                try:
                    return json.loads(self.raw[start : self.pos].decode("utf-8"))
                except (UnicodeDecodeError, json.JSONDecodeError):
                    raise ImportFormatError("INVALID_CHATGPT_EXPORT_JSON") from None
            elif byte < 0x20:
                raise ImportFormatError("INVALID_CHATGPT_EXPORT_JSON")
        raise ImportFormatError("INVALID_CHATGPT_EXPORT_JSON")

    def _object(self, path: tuple[str, ...]) -> None:
        self._expect("{")
        self._ws()
        if self._peek() == "}":
            self.pos += 1
            return
        mapping_keys = bool(path and path[-1] == "mapping")
        seen_keys: set[str | bytes] = set()
        while True:
            key_start = self.pos
            decoded_key = self._string(decode=not mapping_keys)
            if not mapping_keys and not isinstance(decoded_key, str):
                raise ImportFormatError("INVALID_CHATGPT_EXPORT_JSON")
            key = "*" if mapping_keys else decoded_key
            key_identity: str | bytes = self.raw[key_start : self.pos] if mapping_keys else key
            if not mapping_keys and key_identity in seen_keys:
                raise ImportFormatError("DUPLICATE_CHATGPT_JSON_FIELD")
            if not mapping_keys:
                seen_keys.add(key_identity)
            self._expect(":")
            child_path = path + (("*",) if mapping_keys else (key,))
            self._ws()
            if key == "content":
                self._skip_value()
            else:
                self._value(child_path)
            self._ws()
            if self._peek() == "}":
                self.pos += 1
                return
            self._expect(",")

    def _array(self, path: tuple[str, ...], *, count_conversations: bool = False) -> None:
        self._expect("[")
        self._ws()
        if self._peek() == "]":
            self.pos += 1
            return
        while True:
            self._ws()
            if count_conversations:
                self.root_item_count += 1
            if count_conversations and self._peek() == "{":
                self.conversation_count += 1
            self._value(path)
            self._ws()
            if self._peek() == "]":
                self.pos += 1
                return
            self._expect(",")

    def _value(self, path: tuple[str, ...]) -> None:
        self._ws()
        char = self._peek()
        if char == "{":
            self._record(path, "object", None)
            self._object(path)
        elif char == "[":
            self._record(path, "array", None)
            self._array(path + ("*",))
        elif char == '"':
            allowed = path in _ALLOWED_TIMESTAMP_PATHS
            value = self._string(decode=False, return_literal=allowed)
            if allowed:
                self._record(path, "string", value)
        else:
            start = self.pos
            while self.pos < len(self.raw) and self.raw[self.pos] not in b" \t\r\n,]}:":
                self.pos += 1
            if self.pos == start:
                raise ImportFormatError("INVALID_CHATGPT_EXPORT_JSON")
            token = self.raw[start : self.pos]
            if token == b"null":
                self._record(path, "null", None)
            elif token in (b"true", b"false"):
                self._record(path, "boolean", None)
            else:
                if not _JSON_NUMBER.fullmatch(token.decode("ascii", errors="ignore")):
                    raise ImportFormatError("INVALID_CHATGPT_EXPORT_JSON")
                self._record(path, "number", None)

    def _skip_string(self) -> None:
        self._ws()
        if self._peek() != '"':
            raise ImportFormatError("INVALID_CHATGPT_EXPORT_JSON")
        self.pos += 1
        escaped = False
        while self.pos < len(self.raw):
            byte = self.raw[self.pos]
            self.pos += 1
            if escaped:
                if byte == ord("u"):
                    digits = self.raw[self.pos : self.pos + 4]
                    if len(digits) != 4 or not re.fullmatch(rb"[0-9a-fA-F]{4}", digits):
                        raise ImportFormatError("INVALID_CHATGPT_EXPORT_JSON")
                    self.pos += 4
                elif byte not in b'"\\/bfnrt':
                    raise ImportFormatError("INVALID_CHATGPT_EXPORT_JSON")
                escaped = False
            elif byte == 0x5C:
                escaped = True
            elif byte == 0x22:
                return
            elif byte < 0x20:
                raise ImportFormatError("INVALID_CHATGPT_EXPORT_JSON")
        raise ImportFormatError("INVALID_CHATGPT_EXPORT_JSON")

    def _skip_value(self) -> None:
        self._ws()
        char = self._peek()
        if char == '"':
            self._skip_string()
        elif char == "{":
            self.pos += 1
            self._ws()
            if self._peek() == "}":
                self.pos += 1
                return
            while True:
                self._skip_string()
                self._expect(":")
                self._skip_value()
                self._ws()
                if self._peek() == "}":
                    self.pos += 1
                    return
                self._expect(",")
        elif char == "[":
            self.pos += 1
            self._ws()
            if self._peek() == "]":
                self.pos += 1
                return
            while True:
                self._skip_value()
                self._ws()
                if self._peek() == "]":
                    self.pos += 1
                    return
                self._expect(",")
        else:
            start = self.pos
            while self.pos < len(self.raw) and self.raw[self.pos] not in b" \t\r\n,]}:":
                self.pos += 1
            if self.pos == start:
                raise ImportFormatError("INVALID_CHATGPT_EXPORT_JSON")
            token = self.raw[start : self.pos].decode("ascii", errors="ignore")
            if token not in {"true", "false", "null"} and not _JSON_NUMBER.fullmatch(token):
                raise ImportFormatError("INVALID_CHATGPT_EXPORT_JSON")

    def _record(self, path: tuple[str, ...], json_type: str, value: str | bytes | None) -> None:
        if path not in _ALLOWED_TIMESTAMP_PATHS:
            return
        label = "$" + "".join("[*]" if part == "*" else f".{part}" for part in path)
        summary = self.fields.setdefault(label, _FieldSummary.empty())
        summary.types[json_type] += 1
        if json_type != "string" or value is None:
            return
        if len(value) > _MAX_TIMESTAMP_LITERAL_BYTES:
            summary.string_formats["oversized_not_inspected"] += 1
            summary.timezone_presence["not_inspected"] += 1
            summary.fractional_precision["not_inspected"] += 1
            return
        if b"\\" in value or not value.isascii():
            summary.string_formats["escaped_or_non_ascii_not_interpreted"] += 1
            summary.timezone_presence["not_inspected"] += 1
            summary.fractional_precision["not_inspected"] += 1
            return
        if _DATE_BYTES.fullmatch(value):
            summary.string_formats["date_like"] += 1
            summary.timezone_presence["absent"] += 1
            summary.fractional_precision["none"] += 1
            return
        match = _DATETIME_BYTES.fullmatch(value)
        if not match:
            summary.string_formats["other_string"] += 1
            summary.timezone_presence["unknown"] += 1
            summary.fractional_precision["unknown"] += 1
            return
        timezone = "present" if match.group(2) else "absent"
        summary.timezone_presence[timezone] += 1
        fraction = match.group(1)
        summary.fractional_precision[str(len(fraction)) if fraction else "none"] += 1
        summary.string_formats["datetime_like"] += 1


def _scan_json(raw: bytes) -> dict[str, Any]:
    try:
        scanner = _MetadataScanner(raw)
        root, conversations, fields = scanner.scan()
    except ImportFormatError:
        raise
    except (ValueError, OverflowError):
        raise ImportFormatError("INVALID_CHATGPT_EXPORT_JSON") from None
    if root == "array" and conversations == 0:
        raise ImportFormatError("EMPTY_CHATGPT_EXPORT")
    return {
        "json_root_type": root,
        "root_item_count": scanner.root_item_count if root == "array" else 1,
        "conversation_object_count": conversations,
        "timestamp_fields": {name: summary.as_dict() for name, summary in sorted(fields.items())},
    }


def audit_chatgpt_export_metadata(
    source_bytes: bytes,
    *,
    preflight_limits: UploadPreflightLimits,
    synthetic_fixture_only: bool = False,
) -> dict[str, Any]:
    """Summarize synthetic ZIP metadata without returning names or field values.

    This function is gated to synthetic fixtures and does not establish that
    candidate timestamp paths match any actual provider export schema.
    """
    if not isinstance(source_bytes, bytes) or synthetic_fixture_only is not True:
        raise ImportFormatError("INVALID_CHATGPT_EXPORT_FILE")
    if not isinstance(preflight_limits, UploadPreflightLimits):
        raise ImportFormatError("INVALID_CHATGPT_EXPORT_LIMITS")
    preflight = preflight_zip_upload(source_bytes, preflight_limits)
    if not preflight.accepted:
        raise ImportFormatError("CHATGPT_ARCHIVE_PREFLIGHT_REJECTED")

    try:
        with ZipFile(BytesIO(source_bytes)) as archive:
            members = archive.infolist()
            selected = sorted(
                (member for member in members if _CONVERSATION_MEMBER.fullmatch(member.filename)),
                key=lambda member: member.filename,
            )
            if not selected:
                raise ImportFormatError("CHATGPT_CONVERSATION_JSON_NOT_FOUND")

            aggregate: dict[str, _FieldSummary] = {}
            root_types: Counter[str] = Counter()
            conversation_count = 0
            root_item_count = 0
            total_uncompressed_bytes = 0
            for member in selected:
                with archive.open(member) as stream:
                    raw = stream.read(preflight_limits.max_member_uncompressed_bytes + 1)
                if len(raw) != member.file_size or len(raw) > preflight_limits.max_member_uncompressed_bytes:
                    raise ImportFormatError("CHATGPT_ARCHIVE_MEMBER_SIZE_MISMATCH")
                summary = _scan_json(raw)
                root_types[summary["json_root_type"]] += 1
                conversation_count += summary["conversation_object_count"]
                root_item_count += summary["root_item_count"]
                total_uncompressed_bytes += len(raw)
                if total_uncompressed_bytes > preflight_limits.max_total_uncompressed_bytes:
                    raise ImportFormatError("CHATGPT_CONVERSATION_DATA_TOO_LARGE")
                for path, field_summary in summary["timestamp_fields"].items():
                    bucket = aggregate.setdefault(path, _FieldSummary.empty())
                    for key, amount in field_summary["json_types"].items():
                        bucket.types[key] += amount
                    for key, amount in field_summary["string_formats"].items():
                        bucket.string_formats[key] += amount
                    for key, amount in field_summary["timezone_presence"].items():
                        bucket.timezone_presence[key] += amount
                    for key, amount in field_summary["fractional_precision_digits"].items():
                        bucket.fractional_precision[key] += amount
    except ImportFormatError:
        raise
    except (BadZipFile, EOFError, NotImplementedError, OSError, RuntimeError, ValueError, ZlibError):
        raise ImportFormatError("INVALID_CHATGPT_EXPORT_ARCHIVE") from None

    return {
        "contract_status": "synthetic_fixture_only_candidate_fields_unverified",
        "manifest_version": CHATGPT_EXPORT_METADATA_FIELD_MANIFEST["manifest_version"],
        "archive_member_count": len(members),
        "conversation_member_count": len(selected),
        "conversation_object_count": conversation_count,
        "root_item_count": root_item_count,
        "root_type_counts": dict(sorted(root_types.items())),
        "conversation_uncompressed_bytes": total_uncompressed_bytes,
        "timestamp_fields": {
            name: value.as_dict() for name, value in sorted(aggregate.items())
        },
    }
