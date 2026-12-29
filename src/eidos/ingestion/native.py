"""Synthetic-testable adapter for native ChatGPT multi-file JSON exports."""

from __future__ import annotations

import json
import math
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from hashlib import sha256
from typing import Iterable, Literal

from .parser import ContractError, EvidenceSpan, IngestedConversation, parse_document

_NATIVE_UNSUPPORTED_TYPE_LABELS = frozenset({
    "image", "audio", "video", "file", "thoughts", "reasoning_recap",
    "code", "execution_output", "tool_call", "tool_result", "user_editable_context",
    "image_asset_pointer", "audio_asset_pointer", "video_asset_pointer",
})
_NATIVE_TEXT_ENVELOPES = frozenset({"text", "multimodal_text"})


@dataclass(frozen=True)
class NativeItemOutcome:
    """One accepted, replayed, or abstained native conversation item."""

    file_id: str
    conversation_id: str | None
    status: Literal["accepted", "duplicate", "abstained"]
    reason_code: str | None
    source_sha256_utf8: str
    source_created_time_original: str | None = None
    source_created_time_utc: str | None = None
    source_updated_time_original: str | None = None
    source_updated_time_utc: str | None = None
    export_namespace: str | None = None
    source_id: str | None = None
    source_revision: str | None = None
    source_locator: str | None = None
    conversation: IngestedConversation | None = None


@dataclass(frozen=True)
class NativeExportBatch:
    """Conversation results and reconciled outcomes for native JSON files."""

    conversations: tuple[IngestedConversation, ...]
    outcomes: tuple[NativeItemOutcome, ...]
    file_count: int
    export_namespace: str

    @property
    def accepted_count(self) -> int:
        return sum(outcome.status == "accepted" for outcome in self.outcomes)

    @property
    def duplicate_count(self) -> int:
        return sum(outcome.status == "duplicate" for outcome in self.outcomes)

    @property
    def abstained_count(self) -> int:
        return sum(outcome.status == "abstained" for outcome in self.outcomes)

    @property
    def conversation_item_count(self) -> int:
        return sum(outcome.conversation_id is not None for outcome in self.outcomes)

    @property
    def outcome_count(self) -> int:
        return len(self.outcomes)


@dataclass(frozen=True)
class _PreparedNativeItem:
    ordinal: int
    outcome: NativeItemOutcome
    identity: tuple[str, str, str]
    fingerprint: str
    conversation: IngestedConversation


def _strict_native_json(payload: bytes) -> object:
    def unique_pairs(pairs: list[tuple[str, object]]) -> dict[str, object]:
        result: dict[str, object] = {}
        for key, value in pairs:
            if key in result:
                raise ValueError("duplicate JSON object key")
            result[key] = value
        return result

    def reject_constant(_value: str) -> None:
        raise ValueError("invalid JSON number")

    return json.loads(payload.decode("utf-8"), object_pairs_hook=unique_pairs,
                      parse_constant=reject_constant)


def _native_timestamp(value: object) -> tuple[str | None, str | None]:
    if value is None:
        return None, None
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise ContractError("native timestamp is invalid")
    try:
        normalized = datetime.fromtimestamp(value, timezone.utc).isoformat().replace("+00:00", "Z")
    except (OverflowError, OSError, ValueError) as exc:
        raise ContractError("native timestamp is outside the supported UTC range") from exc
    return str(value), normalized


def _selected_native_messages(
    conversation: dict[str, object],
) -> list[tuple[str, dict[str, object], dict[str, object]]]:
    raw_mapping = conversation.get("mapping")
    current_node = conversation.get("current_node")
    if not isinstance(raw_mapping, dict) or not isinstance(current_node, str) or not current_node:
        raise ContractError("native conversation mapping or current node is missing")

    parent_by_node: dict[str, str | None] = {}
    derived_children: dict[str, list[str]] = {node_id: [] for node_id in raw_mapping}
    for node_id, raw_node in raw_mapping.items():
        if not isinstance(node_id, str) or not node_id or not isinstance(raw_node, dict):
            raise ContractError("native mapping node identity is invalid")
        if raw_node.get("id") != node_id or "parent" not in raw_node:
            raise ContractError("native mapping node identity or parent is missing")
        parent_id = raw_node["parent"]
        if parent_id is not None and not isinstance(parent_id, str):
            raise ContractError("native mapping parent ID is invalid")
        if parent_id is not None:
            if parent_id not in raw_mapping:
                raise ContractError("native mapping parent references an unknown node")
            derived_children[parent_id].append(node_id)
        parent_by_node[node_id] = parent_id

    # Parent pointers define the graph and are checked globally so a malformed
    # off-branch node cannot be hidden by a valid current path.
    complete: set[str] = set()
    for start_node in raw_mapping:
        active: set[str] = set()
        node_id: str | None = start_node
        while node_id is not None and node_id not in complete:
            if node_id in active:
                raise ContractError("native mapping contains a parent cycle")
            active.add(node_id)
            node_id = parent_by_node[node_id]
        complete.update(active)

    mapping: dict[str, dict[str, object]] = {}
    for node_id, raw_node in raw_mapping.items():
        children = derived_children[node_id]
        if "children" not in raw_node:
            mapping[node_id] = {**raw_node, "children": list(children)}
            continue
        explicit = raw_node["children"]
        if (
            not isinstance(explicit, list)
            or any(not isinstance(child_id, str) or child_id not in raw_mapping for child_id in explicit)
            or len(explicit) != len(set(explicit))
            or set(explicit) != set(children)
        ):
            raise ContractError("native explicit children conflict with parent links")
        # Use the original node and list so valid explicit order and lineage
        # remain exactly as supplied.
        mapping[node_id] = raw_node

    node_id = current_node
    reverse_path: list[tuple[str, dict[str, object], dict[str, object]]] = []
    seen: set[str] = set()
    while node_id is not None:
        if node_id in seen:
            raise ContractError("native selected branch contains a parent cycle")
        seen.add(node_id)
        node = mapping.get(node_id)
        if not isinstance(node, dict) or node.get("id") != node_id:
            raise ContractError("native selected branch references an unknown node")
        children = node.get("children")
        if not isinstance(children, list) or any(not isinstance(child, str) for child in children):
            raise ContractError("native selected branch child IDs are invalid")
        parent_id = node.get("parent")
        if parent_id is not None and not isinstance(parent_id, str):
            raise ContractError("native selected branch parent ID is invalid")
        if parent_id is not None:
            parent = mapping.get(parent_id)
            if (not isinstance(parent, dict) or not isinstance(parent.get("children"), list)
                    or node_id not in parent["children"]):
                raise ContractError("native selected branch parent-child links disagree")
        message = node.get("message")
        if message is not None:
            if not isinstance(message, dict):
                raise ContractError("native message node is ambiguous")
            reverse_path.append((node_id, node, message))
        node_id = parent_id
    if not reverse_path:
        raise ContractError("native selected branch has no messages")
    reverse_path.reverse()
    return reverse_path


def _convert_native_conversation(
    export_namespace: str,
    file_id: str,
    file_hash: str,
    item_index: int,
    raw: object,
    import_intent: str,
) -> tuple[IngestedConversation, tuple[str, str, str], str,
           tuple[str | None, str | None, str | None, str | None], bool]:
    if not isinstance(raw, dict):
        raise ContractError("native conversation must be an object")
    conversation_id = raw.get("id")
    if not isinstance(conversation_id, str) or not conversation_id.strip():
        raise ContractError("native conversation ID is missing")
    created_original, created_utc = _native_timestamp(raw.get("create_time"))
    updated_original, updated_utc = _native_timestamp(raw.get("update_time"))
    revision = updated_original or "unknown"
    source_id = f"chatgpt-native:{export_namespace}:{conversation_id}"
    source_locator = f"{file_id}#/{item_index}"
    messages: list[dict[str, object]] = []
    evidence_spans: list[EvidenceSpan] = []
    original_times: list[str | None] = []
    native_parts_by_message: dict[str, tuple[dict[str, object], ...]] = {}
    has_unsupported_parts = False
    selected_path = _selected_native_messages(raw)
    selected_branch_node_ids = [node_id for node_id, _node, _message in selected_path]
    for order, (node_id, node, native_message) in enumerate(selected_path):
        message_id = native_message.get("id")
        author = native_message.get("author")
        content = native_message.get("content")
        if not isinstance(message_id, str) or not message_id.strip() or not isinstance(author, dict):
            raise ContractError("native message identity or author is invalid")
        role = author.get("role")
        if role not in {"user", "assistant", "system", "developer", "tool"}:
            raise ContractError("native message author role is unsupported")
        # The branch, identity and role are required; a content envelope is
        # not. Preserve the message's structural lineage and redact unsupported
        # payloads (including assistant thoughts/recaps) at the message boundary.
        raw_content_type = content.get("content_type") if isinstance(content, dict) else None
        content_type = (raw_content_type if isinstance(raw_content_type, str)
                        and raw_content_type in (_NATIVE_TEXT_ENVELOPES | _NATIVE_UNSUPPORTED_TYPE_LABELS)
                        else "unknown")
        raw_parts = content.get("parts") if isinstance(content, dict) else None
        supported_envelope = content_type in _NATIVE_TEXT_ENVELOPES and isinstance(raw_parts, list) and bool(raw_parts)
        # A single opaque placeholder preserves an unknown envelope without
        # inspecting its fields or accidentally interpreting strings as evidence.
        native_parts = raw_parts if supported_envelope else [None]
        parts: list[dict[str, object]] = []
        parse_parts: list[dict[str, object]] = []
        for part_index, text in enumerate(native_parts):
            lineage = {
                "content_part_id": f"{message_id}:part:{part_index}",
                "native_node_id": node_id,
                "native_parent_node_id": node["parent"],
                "native_child_node_ids": list(node["children"]),
                "native_selected_branch_node_ids": selected_branch_node_ids,
                "native_current_node_id": selected_branch_node_ids[-1],
                "native_part_index": part_index,
                "source_offsets_available": False,
            }
            if supported_envelope and isinstance(text, str):
                part = {**lineage, "type": "text", "text": text,
                        "native_content_type": content_type}
                parts.append(part)
                parse_parts.append(part)
            else:
                # Keep only bounded structural metadata for unsupported parts;
                # never persist an image/audio payload or pointer as evidence.
                has_unsupported_parts = True
                raw_type = (text.get("content_type") if isinstance(text, dict) else None) if supported_envelope else content_type
                unsupported = {
                    **lineage,
                    "type": "unsupported",
                    "native_content_type": (
                        raw_type if isinstance(raw_type, str)
                        and raw_type in _NATIVE_UNSUPPORTED_TYPE_LABELS else "unknown"
                    ),
                    "native_unsupported_reason_code": "native_content_part_unsupported",
                }
                parts.append(unsupported)
                # The internal M1 parser requires text parts. An empty structural
                # placeholder is removed from the returned native message below.
                parse_parts.append({
                    **lineage,
                    "type": "text",
                    "text": "",
                    "native_content_type": content_type,
                })
            if supported_envelope and isinstance(text, str) and role == "user" and text.strip():
                # These are code-point offsets inside the decoded text part,
                # not byte offsets in the containing native JSON file.
                evidence_spans.append(EvidenceSpan(
                    evidence_id=f"native-evidence:{conversation_id}:{message_id}:part:{part_index}",
                    source_message_id=message_id,
                    content_part_id=f"{message_id}:part:{part_index}",
                    start=0,
                    end=len(text),
                    text=text,
                    sha256_utf8=sha256(text.encode("utf-8")).hexdigest(),
                ))
        original_time, normalized_time = _native_timestamp(native_message.get("create_time"))
        original_times.append(original_time)
        messages.append({
            "source_message_id": message_id,
            "order": order,
            "role": role,
            "locator": f"{file_id}#/{item_index}/mapping/{node_id}/message",
            "source_time": normalized_time,
            "source_time_zone": "UTC" if normalized_time is not None else None,
            "content_parts": parse_parts,
        })
        native_parts_by_message[message_id] = tuple(parts)

    # Keep the prior fail-closed behavior for a media/unknown-only conversation
    # with no usable user evidence. Mixed conversations retain every valid text
    # part; an unsupported ancestor alone must not discard the conversation.
    if has_unsupported_parts and not evidence_spans:
        raise ContractError("native text parts are missing or ambiguous")

    canonical_item = json.dumps(raw, ensure_ascii=False, sort_keys=True,
                                separators=(",", ":"), allow_nan=False)
    fingerprint = sha256(canonical_item.encode("utf-8")).hexdigest()
    document = {
        "contract_version": "m1",
        "conversation_id": conversation_id,
        "source": {
            "source_id": source_id,
            "revision": revision,
            "kind": "person_provided",
            "locator": source_locator,
        },
        "messages": messages,
        "evidence_spans": [{
            "evidence_id": span.evidence_id,
            "source_message_id": span.source_message_id,
            "content_part_id": span.content_part_id,
            "start": span.start,
            "end": span.end,
            "text": span.text,
            "sha256_utf8": span.sha256_utf8,
        } for span in evidence_spans],
    }
    converted = parse_document(json.dumps(document, ensure_ascii=False,
                                          separators=(",", ":")).encode("utf-8"),
                               import_intent=import_intent)
    preserved_messages = tuple(
        replace(message, source_time_original=original_times[index],
                content_parts=native_parts_by_message[message.source_message_id])
        for index, message in enumerate(converted.messages)
    )
    provenance = replace(converted.provenance, source_sha256_utf8=file_hash,
                         source_locator=source_locator)
    timestamps = (created_original, created_utc, updated_original, updated_utc)
    return (replace(converted, provenance=provenance, messages=preserved_messages),
            (export_namespace, conversation_id, revision), fingerprint, timestamps, source_id,
            has_unsupported_parts)


def parse_native_exports(
    exports: Iterable[tuple[str, bytes]], *, export_namespace: str,
    import_intent: str = "native-export",
) -> NativeExportBatch:
    """Parse native `conversations.json` exports without flattening branches or IDs.

    Each input is a caller-provided stable file ID and the exact file bytes.
    Unknown or ambiguous content becomes a bounded abstention outcome.
    """
    if not isinstance(import_intent, str) or not import_intent.strip():
        raise ContractError("import_intent must be a non-empty string")
    if not isinstance(export_namespace, str) or not export_namespace.strip():
        raise ContractError("export_namespace must be a non-empty trusted identity")

    file_count = 0
    outcomes: dict[int, NativeItemOutcome] = {}
    prepared: list[_PreparedNativeItem] = []
    ordinal = 0
    for file_entry in exports:
        file_count += 1
        try:
            file_id, payload = file_entry
            if not isinstance(file_id, str) or not file_id.strip() or not isinstance(payload, bytes):
                raise ValueError("invalid export file identity or bytes")
        except (TypeError, ValueError):
            outcomes[ordinal] = NativeItemOutcome("unknown-file", None, "abstained",
                                                  "native_file_input_invalid", "",
                                                  export_namespace=export_namespace,
                                                  source_locator="unknown-file")
            ordinal += 1
            continue
        file_hash = sha256(payload).hexdigest()
        try:
            document = _strict_native_json(payload)
        except (UnicodeDecodeError, ValueError, json.JSONDecodeError):
            outcomes[ordinal] = NativeItemOutcome(file_id, None, "abstained",
                                                  "native_json_invalid", file_hash,
                                                  export_namespace=export_namespace,
                                                  source_locator=file_id)
            ordinal += 1
            continue
        if not isinstance(document, list):
            outcomes[ordinal] = NativeItemOutcome(file_id, None, "abstained",
                                                  "native_export_not_array", file_hash,
                                                  export_namespace=export_namespace,
                                                  source_locator=file_id)
            ordinal += 1
            continue
        for item_index, raw in enumerate(document):
            candidate_id = raw.get("id") if isinstance(raw, dict) and isinstance(raw.get("id"), str) else None
            try:
                (
                    conversation,
                    identity,
                    fingerprint,
                    timestamps,
                    source_id,
                    has_unsupported_parts,
                ) = _convert_native_conversation(
                    export_namespace, file_id, file_hash, item_index, raw, import_intent
                )
            except (ContractError, TypeError, ValueError, OverflowError):
                candidate_revision = (str(raw.get("update_time"))
                                      if isinstance(raw, dict) and isinstance(raw.get("update_time"), (int, float))
                                      and not isinstance(raw.get("update_time"), bool) else "unknown")
                outcomes[ordinal] = NativeItemOutcome(file_id, candidate_id, "abstained",
                                                      "native_conversation_unsupported", file_hash,
                                                      export_namespace=export_namespace,
                                                      source_id=(f"chatgpt-native:{export_namespace}:{candidate_id}"
                                                                 if candidate_id else None),
                                                      source_revision=candidate_revision if candidate_id else None,
                                                      source_locator=f"{file_id}#/{item_index}")
                ordinal += 1
                continue
            outcome = NativeItemOutcome(
                file_id,
                conversation.conversation_id,
                "accepted",
                "native_content_part_unsupported" if has_unsupported_parts else None,
                file_hash,
                *timestamps,
                export_namespace,
                source_id,
                identity[2],
                conversation.provenance.source_locator,
                conversation,
            )
            prepared.append(_PreparedNativeItem(ordinal, outcome, identity, fingerprint, conversation))
            ordinal += 1

    grouped: dict[tuple[str, str, str], list[_PreparedNativeItem]] = {}
    for item in prepared:
        grouped.setdefault(item.identity, []).append(item)

    for group in grouped.values():
        if len({item.fingerprint for item in group}) > 1:
            for item in group:
                outcomes[item.ordinal] = replace(item.outcome, status="abstained",
                                                 reason_code="native_identity_conflict")
            continue
        outcomes[group[0].ordinal] = group[0].outcome
        for replay in group[1:]:
            outcomes[replay.ordinal] = replace(replay.outcome, status="duplicate",
                                               reason_code="verified_native_identity_replay")

    ordered_outcomes = tuple(outcomes[index] for index in range(ordinal))
    accepted = tuple(item.conversation for item in prepared
                     if outcomes[item.ordinal].status == "accepted")
    return NativeExportBatch(accepted, ordered_outcomes, file_count, export_namespace)
