"""Adapter for the EIDOS synthetic export fixture format only.

This is not an OpenAI export parser. Its member name, JSON keys, and timestamp
rules define a test fixture contract and make no claims about provider files.
Fixture ``event_time`` is canonical EIDOS event-time data only; it is never
interpreted as source-message creation time or derived from a provider field.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import date, datetime
from io import BytesIO
import json
import re
from typing import Any
from zipfile import BadZipFile, ZipFile
from zlib import error as ZlibError

from eidos.ingestion.synthetic import ImportFormatError, KNOWN_ROLES
from eidos.ingestion.synthetic_import_coordinator import AdaptedBatch
from eidos.ingestion.upload_preflight import UploadPreflightLimits, preflight_zip_upload


SYNTHETIC_EXPORT_MEMBER = "eidos-synthetic-export-v1.json"
SYNTHETIC_EXPORT_FORMAT = "eidos-synthetic-export-v1"
SYNTHETIC_ADAPTER_VERSION = "eidos-synthetic-export-adapter-v1"

_UNKNOWN_EVENT_TIME = {
    "kind": "unknown",
    "start": None,
    "end": None,
    "precision": "unknown",
    "source_expression": None,
}
_TIME_KINDS = {"instant", "interval", "date", "period", "unknown"}
_PRECISIONS = {"millisecond", "second", "minute", "hour", "day", "month", "year", "unknown"}
_DATETIME_PATTERN = re.compile(
    r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:\d{2})\Z"
)
_DATE_PATTERN = re.compile(r"\d{4}-\d{2}-\d{2}\Z")


def _is_datetime(value: object) -> bool:
    if not isinstance(value, str) or not _DATETIME_PATTERN.fullmatch(value):
        return False
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return False
    return parsed.tzinfo is not None and parsed.utcoffset() is not None


def _is_date(value: object) -> bool:
    if not isinstance(value, str) or not _DATE_PATTERN.fullmatch(value):
        return False
    try:
        date.fromisoformat(value)
    except ValueError:
        return False
    return True


def _trusted_event_time(value: object) -> tuple[dict[str, Any], bool]:
    """Retain canonical typed values; otherwise emit a value-free unknown."""
    if not isinstance(value, Mapping) or set(value) != {
        "kind", "start", "end", "precision", "source_expression"
    }:
        return dict(_UNKNOWN_EVENT_TIME), False
    kind, start, end = value["kind"], value["start"], value["end"]
    precision, source_expression = value["precision"], value["source_expression"]
    if (
        not isinstance(kind, str)
        or kind not in _TIME_KINDS
        or not isinstance(precision, str)
        or precision not in _PRECISIONS
        or (start is not None and not isinstance(start, str))
        or (end is not None and not isinstance(end, str))
        or (source_expression is not None and not isinstance(source_expression, str))
    ):
        return dict(_UNKNOWN_EVENT_TIME), False

    valid = False
    if kind == "unknown":
        valid = start is None and end is None and precision == "unknown" and source_expression is None
    elif kind == "instant":
        valid = _is_datetime(start) and end is None and precision in {"millisecond", "second"}
    elif kind == "interval":
        valid = (
            _is_datetime(start)
            and _is_datetime(end)
            and precision in {"millisecond", "second", "minute", "hour", "day"}
        )
    elif kind == "date":
        valid = _is_date(start) and end is None and precision == "day"
    elif kind == "period":
        valid = _is_date(start) and _is_date(end) and precision in {"month", "year"}
    if not valid:
        return dict(_UNKNOWN_EVENT_TIME), False
    return (
        {
            "kind": kind,
            "start": start,
            "end": end,
            "precision": precision,
            "source_expression": source_expression,
        },
        True,
    )


def _content_parts(value: object) -> list[dict[str, Any]] | None:
    """Preserve text and opaque type/reference parts; quarantine other shapes."""
    if not isinstance(value, list) or not value:
        return None
    normalized: list[dict[str, Any]] = []
    for part in value:
        if not isinstance(part, Mapping):
            return None
        part_type = part.get("type")
        if not isinstance(part_type, str) or not part_type:
            return None
        if part_type == "text":
            if set(part) != {"type", "text"} or not isinstance(part.get("text"), str):
                return None
            normalized.append({"type": "text", "text": part["text"]})
        else:
            if set(part) != {"type", "reference"}:
                return None
            reference = part.get("reference")
            if reference is not None and not isinstance(reference, str):
                return None
            normalized.append({"type": part_type, "reference": reference})
    return normalized


def _unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("DUPLICATE_JSON_KEY")
        result[key] = value
    return result


def _reject_json_constant(value: str) -> None:
    raise ValueError("INVALID_JSON_CONSTANT")


def _parse_payload(raw: bytes) -> AdaptedBatch:
    try:
        payload = json.loads(
            raw,
            object_pairs_hook=_unique_object,
            parse_constant=_reject_json_constant,
        )
    except (UnicodeDecodeError, json.JSONDecodeError, ValueError, RecursionError):
        raise ImportFormatError("INVALID_SYNTHETIC_EXPORT_JSON") from None
    if (
        not isinstance(payload, Mapping)
        or set(payload) != {"format", "conversations"}
        or payload.get("format") != SYNTHETIC_EXPORT_FORMAT
        or not isinstance(payload.get("conversations"), list)
        or not payload["conversations"]
    ):
        raise ImportFormatError("UNSUPPORTED_SYNTHETIC_EXPORT_SHAPE")

    accepted: list[Mapping[str, Any]] = []
    quarantined: list[Mapping[str, Any]] = []
    rejected_count = 0
    rejected_counts_by_conversation: dict[str, int] = {}
    errors: set[str] = set()
    warnings: set[str] = set()
    seen_conversation_ids: set[str] = set()
    conversation_order: list[str] = []
    global_sequence = 0

    for conversation in payload["conversations"]:
        if (
            not isinstance(conversation, Mapping)
            or set(conversation) != {"conversation_id", "messages"}
            or not isinstance(conversation.get("conversation_id"), str)
            or not conversation["conversation_id"]
            or not isinstance(conversation.get("messages"), list)
            or not conversation["messages"]
            or conversation["conversation_id"] in seen_conversation_ids
        ):
            raise ImportFormatError("INVALID_SYNTHETIC_CONVERSATION")
        conversation_id = conversation["conversation_id"]
        seen_conversation_ids.add(conversation_id)
        conversation_order.append(conversation_id)
        rejected_counts_by_conversation[conversation_id] = 0
        seen_source_message_ids: set[str] = set()

        for record_index, message in enumerate(conversation["messages"]):
            sequence = global_sequence
            global_sequence += 1
            if not isinstance(message, Mapping) or set(message) - {
                "role", "source_message_id", "content_parts", "event_time"
            }:
                rejected_count += 1
                rejected_counts_by_conversation[conversation_id] += 1
                errors.add("adapter_rejected")
                continue
            original_role = message.get("role")
            source_message_id = message.get("source_message_id")
            if (
                not isinstance(original_role, str)
                or not original_role
                or (source_message_id is not None and (not isinstance(source_message_id, str) or not source_message_id))
                or (source_message_id is not None and source_message_id in seen_source_message_ids)
            ):
                rejected_count += 1
                rejected_counts_by_conversation[conversation_id] += 1
                errors.add("adapter_rejected")
                continue
            if source_message_id is not None:
                seen_source_message_ids.add(source_message_id)

            parts = _content_parts(message.get("content_parts"))
            event_time, trusted_time = _trusted_event_time(message.get("event_time"))
            if not trusted_time:
                warnings.add("source_time_unknown")
            normalized = {
                "conversation_id": conversation_id,
                "source_message_id": source_message_id,
                "role": original_role if original_role in KNOWN_ROLES else "unknown",
                "original_role": original_role if original_role in KNOWN_ROLES else "unknown",
                "sequence": sequence,
                "content_parts": parts if parts is not None else message.get("content_parts"),
                "event_time": event_time,
                "source_record_locator": {
                    "conversation_id": conversation_id,
                    "record_index": record_index,
                    "parser_version": SYNTHETIC_ADAPTER_VERSION,
                },
            }
            if parts is None:
                raw_parts = message.get("content_parts")
                unsupported_type = "other"
                if isinstance(raw_parts, list):
                    unsupported = [part.get("type") for part in raw_parts if isinstance(part, Mapping)
                                   and isinstance(part.get("type"), str)]
                    if unsupported:
                        candidate = unsupported[0]
                        unsupported_type = candidate if candidate in {"text", "image", "audio", "video", "file", "refusal", "tool_call"} else "other"
                quarantined.append({
                    "conversation_id": conversation_id,
                    "source_record_index": record_index,
                    "locator_parser_version": SYNTHETIC_ADAPTER_VERSION,
                    "original_role": original_role if original_role in KNOWN_ROLES else "unknown",
                    "reason": "unsupported_content_part",
                    "unsupported_type": unsupported_type,
                    "unsupported_count": 1,
                })
                warnings.add("unsupported_content_part")
            else:
                normalized["content_parts"] = parts
                accepted.append(normalized)

    return AdaptedBatch(
        accepted_records=tuple(accepted),
        rejected_count=rejected_count,
        rejected_counts_by_conversation=rejected_counts_by_conversation,
        unsupported_count=len(quarantined),
        error_categories=tuple(sorted(errors)),
        warning_categories=tuple(sorted(warnings)),
        quarantined_records=tuple(quarantined),
        conversation_ids=tuple(conversation_order),
    )


class SyntheticZipExportAdapter:
    """Parse a bounded ZIP containing the versioned EIDOS synthetic fixture."""

    synthetic_fixture_only = True
    version = SYNTHETIC_ADAPTER_VERSION

    def __init__(self, limits: UploadPreflightLimits) -> None:
        if not isinstance(limits, UploadPreflightLimits):
            raise ValueError("INVALID_PREFLIGHT_LIMITS")
        self._limits = limits

    def adapt(self, archive_bytes: bytes) -> AdaptedBatch:
        report = preflight_zip_upload(archive_bytes, self._limits)
        if not report.accepted:
            raise ImportFormatError("SYNTHETIC_EXPORT_ARCHIVE_REJECTED")
        try:
            with ZipFile(BytesIO(archive_bytes)) as archive:
                candidates = [
                    member for member in archive.infolist()
                    if member.filename == SYNTHETIC_EXPORT_MEMBER
                ]
                if len(candidates) != 1:
                    raise ImportFormatError("SYNTHETIC_EXPORT_MEMBER_INVALID")
                member = candidates[0]
                with archive.open(member) as stream:
                    raw = stream.read(self._limits.max_member_uncompressed_bytes + 1)
                if len(raw) != member.file_size or len(raw) > self._limits.max_member_uncompressed_bytes:
                    raise ImportFormatError("SYNTHETIC_EXPORT_MEMBER_INVALID")
        except ImportFormatError:
            raise
        except (BadZipFile, EOFError, NotImplementedError, OSError, RuntimeError, ValueError, ZlibError):
            raise ImportFormatError("INVALID_SYNTHETIC_EXPORT_ARCHIVE") from None
        return _parse_payload(raw)
