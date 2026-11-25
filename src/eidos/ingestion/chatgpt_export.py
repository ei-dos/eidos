"""Synthetic-fixture-only legacy parser for observed ChatGPT export JSON.

The payload shape is community-inferred and is not an OpenAI-supported contract.
This module performs full-content parsing and is not approved for user exports.
The accepted user-export scope is metadata-only structure and timestamp audit;
that path is not implemented here. Do not pass actual user exports to these
functions.
Only text-only legacy ``mapping`` conversations are accepted; unsupported shapes
and non-text parts fail closed. Structural nodes and empty-content events are
intentionally omitted because they contain no supported text evidence.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from io import BytesIO
import json
import re
from typing import Any
from zipfile import BadZipFile, ZipFile
from zlib import error as ZlibError

from eidos.ingestion.synthetic import ImportFormatError, parse_synthetic_input


@dataclass(frozen=True)
class ChatGPTExportLimits:
    """Caller-selected resource limits for a downloaded export ZIP."""

    max_archive_bytes: int
    max_members: int
    max_member_bytes: int
    max_total_conversation_bytes: int

    def __post_init__(self) -> None:
        values = (
            self.max_archive_bytes,
            self.max_members,
            self.max_member_bytes,
            self.max_total_conversation_bytes,
        )
        if any(not isinstance(value, int) or isinstance(value, bool) or value <= 0 for value in values):
            raise ImportFormatError("INVALID_CHATGPT_EXPORT_LIMITS")


def _active_path(conversation: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    mapping = conversation.get("mapping")
    current = conversation.get("current_node")
    if not isinstance(mapping, Mapping) or not isinstance(current, str):
        raise ImportFormatError("UNSUPPORTED_CHATGPT_EXPORT_SHAPE")
    path: list[Mapping[str, Any]] = []
    visited: set[str] = set()
    node_id: str | None = current
    while node_id is not None:
        if node_id in visited or node_id not in mapping:
            raise ImportFormatError("INVALID_CHATGPT_MESSAGE_GRAPH")
        visited.add(node_id)
        node = mapping[node_id]
        if not isinstance(node, Mapping):
            raise ImportFormatError("INVALID_CHATGPT_MESSAGE_GRAPH")
        path.append(node)
        parent = node.get("parent")
        if parent is not None and not isinstance(parent, str):
            raise ImportFormatError("INVALID_CHATGPT_MESSAGE_GRAPH")
        node_id = parent
    path.reverse()
    return path


def _conversation_to_source(conversation: Mapping[str, Any]) -> dict[str, Any]:
    conversation_id = conversation.get("conversation_id")
    if not isinstance(conversation_id, str) or not conversation_id:
        raise ImportFormatError("INVALID_CHATGPT_CONVERSATION")
    messages: list[dict[str, Any]] = []
    for node in _active_path(conversation):
        message = node.get("message")
        if message is None:
            continue
        if not isinstance(message, Mapping):
            raise ImportFormatError("INVALID_CHATGPT_MESSAGE")
        author = message.get("author")
        content = message.get("content")
        if not isinstance(author, Mapping) or not isinstance(author.get("role"), str):
            raise ImportFormatError("INVALID_CHATGPT_MESSAGE")
        if not isinstance(content, Mapping) or not isinstance(content.get("parts"), list):
            raise ImportFormatError("UNSUPPORTED_CHATGPT_CONTENT")
        parts: list[dict[str, str]] = []
        for part in content["parts"]:
            if not isinstance(part, str):
                raise ImportFormatError("UNSUPPORTED_CHATGPT_CONTENT_PART")
            parts.append({"type": "text", "text": part})
        # Empty/tool-only nodes are structural events rather than message evidence.
        if not parts:
            continue
        message_id = message.get("id")
        if message_id is not None and not isinstance(message_id, str):
            raise ImportFormatError("INVALID_CHATGPT_MESSAGE")
        messages.append({
            "source_message_id": message_id,
            "role": author["role"],
            "sequence": len(messages),
            "content_parts": parts,
        })
    if not messages:
        raise ImportFormatError("EMPTY_OR_INVALID_MESSAGE_LIST")
    return {"conversation_id": conversation_id, "messages": messages}


def parse_chatgpt_export_json(
    source_bytes: bytes, *, synthetic_fixture_only: bool = False
) -> list[dict[str, Any]]:
    """Return canonical-parser input sources for a ChatGPT ``conversations.json``.

    This legacy full-content parser requires explicit synthetic-fixture mode.
    Accepts a JSON array or one conversation object. ZIP unpacking and newer
    payload variants are deliberately outside this initial adapter.
    """
    if synthetic_fixture_only is not True:
        raise ImportFormatError("OPENAI_EXPORT_CONTENT_INGESTION_DISABLED")
    return _parse_synthetic_fixture_json(source_bytes)


def _parse_synthetic_fixture_json(source_bytes: bytes) -> list[dict[str, Any]]:
    try:
        payload = json.loads(source_bytes)
    except (UnicodeDecodeError, json.JSONDecodeError) as error:
        raise ImportFormatError("INVALID_CHATGPT_EXPORT_JSON") from error
    if isinstance(payload, Mapping):
        conversations = [payload]
    elif isinstance(payload, list):
        conversations = payload
    else:
        raise ImportFormatError("UNSUPPORTED_CHATGPT_EXPORT_SHAPE")
    if not conversations:
        raise ImportFormatError("EMPTY_CHATGPT_EXPORT")
    sources: list[dict[str, Any]] = []
    for conversation in conversations:
        if not isinstance(conversation, Mapping):
            raise ImportFormatError("INVALID_CHATGPT_CONVERSATION")
        sources.append(_conversation_to_source(conversation))
    return sources


def parse_chatgpt_export_file(
    source_bytes: bytes,
    *,
    archive_limits: ChatGPTExportLimits | None = None,
    synthetic_fixture_only: bool = False,
) -> list[dict[str, Any]]:
    """Read direct JSON or a bounded export ZIP and return its conversations.

    ZIP support recognizes only ``conversations.json`` and numbered siblings.
    Other archive members are left opaque and are never extracted to disk.
    """
    if not isinstance(source_bytes, bytes):
        raise ImportFormatError("INVALID_CHATGPT_EXPORT_FILE")
    if synthetic_fixture_only is not True:
        raise ImportFormatError("OPENAI_EXPORT_CONTENT_INGESTION_DISABLED")
    if archive_limits is not None and not isinstance(archive_limits, ChatGPTExportLimits):
        raise ImportFormatError("INVALID_CHATGPT_EXPORT_LIMITS")
    if not source_bytes.startswith((b"PK\x03\x04", b"PK\x05\x06", b"PK\x07\x08")):
        if (
            archive_limits is not None
            and len(source_bytes) > archive_limits.max_total_conversation_bytes
        ):
            raise ImportFormatError("CHATGPT_CONVERSATION_DATA_TOO_LARGE")
        return _parse_synthetic_fixture_json(source_bytes)
    if archive_limits is None:
        raise ImportFormatError("CHATGPT_ARCHIVE_LIMITS_REQUIRED")
    if len(source_bytes) > archive_limits.max_archive_bytes:
        raise ImportFormatError("CHATGPT_ARCHIVE_TOO_LARGE")

    try:
        with ZipFile(BytesIO(source_bytes)) as archive:
            members = archive.infolist()
            if len(members) > archive_limits.max_members:
                raise ImportFormatError("CHATGPT_ARCHIVE_TOO_MANY_MEMBERS")
            names = [member.filename for member in members]
            if len(names) != len(set(names)):
                raise ImportFormatError("DUPLICATE_CHATGPT_ARCHIVE_MEMBER")
            conversation_members = [
                member
                for member in members
                if re.fullmatch(r"conversations(?:-\d+)?\.json", member.filename)
            ]
            conversation_members.sort(
                key=lambda member: (
                    member.filename != "conversations.json",
                    int(re.fullmatch(r"conversations-(\d+)\.json", member.filename).group(1))
                    if member.filename != "conversations.json"
                    else -1,
                )
            )
            if not conversation_members:
                raise ImportFormatError("CHATGPT_CONVERSATION_JSON_NOT_FOUND")

            sources: list[dict[str, Any]] = []
            total_bytes = 0
            for member in conversation_members:
                if member.flag_bits & 0x1:
                    raise ImportFormatError("ENCRYPTED_CHATGPT_ARCHIVE_MEMBER")
                if member.file_size > archive_limits.max_member_bytes:
                    raise ImportFormatError("CHATGPT_ARCHIVE_MEMBER_TOO_LARGE")
                if total_bytes + member.file_size > archive_limits.max_total_conversation_bytes:
                    raise ImportFormatError("CHATGPT_CONVERSATION_DATA_TOO_LARGE")
                with archive.open(member) as content:
                    raw = content.read(archive_limits.max_member_bytes + 1)
                if len(raw) > archive_limits.max_member_bytes or len(raw) != member.file_size:
                    raise ImportFormatError("CHATGPT_ARCHIVE_MEMBER_SIZE_MISMATCH")
                total_bytes += len(raw)
                if total_bytes > archive_limits.max_total_conversation_bytes:
                    raise ImportFormatError("CHATGPT_CONVERSATION_DATA_TOO_LARGE")
                sources.extend(_parse_synthetic_fixture_json(raw))
            return sources
    except ImportFormatError:
        raise
    except (
        BadZipFile,
        EOFError,
        NotImplementedError,
        OSError,
        RuntimeError,
        ValueError,
        ZlibError,
    ) as error:
        raise ImportFormatError("INVALID_CHATGPT_EXPORT_ARCHIVE") from error


def parse_chatgpt_export_input(
    source_bytes: bytes,
    import_context: Mapping[str, Any],
    parser: Mapping[str, Any],
    id_plan: Mapping[str, Any],
    *,
    archive_limits: ChatGPTExportLimits | None = None,
    synthetic_fixture_only: bool = False,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Normalize a whole JSON export as one file-level import.

    IDs in ``id_plan`` are allocated in flattened conversation/message order.
    Every resulting message references the upload intent's SourceImport and
    exact-file hash. Storage request idempotency is separate from this parser.
    """
    if synthetic_fixture_only is not True:
        raise ImportFormatError("OPENAI_EXPORT_CONTENT_INGESTION_DISABLED")
    sources = parse_chatgpt_export_file(
        source_bytes,
        archive_limits=archive_limits,
        synthetic_fixture_only=True,
    )
    total_messages = sum(len(source["messages"]) for source in sources)
    message_ids = id_plan.get("message_ids")
    part_ids = id_plan.get("content_part_ids")
    if not isinstance(message_ids, list) or len(message_ids) != total_messages:
        raise ImportFormatError("INVALID_MESSAGE_RECORD")
    if not isinstance(part_ids, list) or len(part_ids) != total_messages:
        raise ImportFormatError("INVALID_CONTENT_PART")

    source_import: dict[str, Any] | None = None
    all_messages: list[dict[str, Any]] = []
    seen_message_ids: set[str] = set()
    seen_part_ids: set[str] = set()
    seen_source_ids: set[str] = set()
    seen_conversation_ids: set[str] = set()
    offset = 0
    for source in sources:
        conversation_id = source["conversation_id"]
        if conversation_id in seen_conversation_ids:
            raise ImportFormatError("DUPLICATE_CHATGPT_CONVERSATION_ID")
        seen_conversation_ids.add(conversation_id)
        count = len(source["messages"])
        local_plan = {
            "source_import_id": id_plan.get("source_import_id"),
            "consent_record_id": id_plan.get("consent_record_id"),
            "message_ids": message_ids[offset : offset + count],
            "content_part_ids": part_ids[offset : offset + count],
        }
        current_import, current_messages = parse_synthetic_input(
            source, import_context, source_bytes, parser, local_plan
        )
        if source_import is None:
            source_import = current_import
        elif source_import != current_import:
            raise ImportFormatError("INCONSISTENT_CHATGPT_SOURCE_IMPORT")
        for message, allocated_id, allocated_parts in zip(
            current_messages,
            local_plan["message_ids"],
            local_plan["content_part_ids"],
            strict=True,
        ):
            if allocated_id in seen_message_ids:
                raise ImportFormatError("DUPLICATE_MESSAGE_ID")
            seen_message_ids.add(allocated_id)
            normalized_part_ids = [allocated_parts] if isinstance(allocated_parts, str) else allocated_parts
            for part_id in normalized_part_ids:
                if part_id in seen_part_ids:
                    raise ImportFormatError("INVALID_CONTENT_PART")
                seen_part_ids.add(part_id)
            source_id = message["source_message_id"]
            if source_id is not None:
                if source_id in seen_source_ids:
                    raise ImportFormatError("DUPLICATE_SOURCE_MESSAGE_ID")
                seen_source_ids.add(source_id)
        all_messages.extend(current_messages)
        offset += count
    if source_import is None:
        raise ImportFormatError("EMPTY_CHATGPT_EXPORT")
    return source_import, all_messages
