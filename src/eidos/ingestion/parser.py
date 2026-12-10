"""Strict, source-preserving parser for the M1 conversation contract.

The parser is intentionally independent of storage and orchestration. It accepts
the exact JSON bytes so source digests describe the imported representation.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from hashlib import sha256
from typing import Any, Iterable, Literal, Mapping
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
import json
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StrictInt,
    StrictStr,
    ValidationError,
    field_validator,
)


CONTRACT_VERSION = "m1"
PARSER_VERSION = "m1.1"
M2_CONTRACT_VERSION = "m2"
M2_PARSER_VERSION = "m2.0"


class ContractError(ValueError):
    """The document does not satisfy its versioned input contract."""

    def __init__(self, message: str, *, field_path: str | None = None) -> None:
        super().__init__(message)
        self.field_path = field_path


class _M2InputModel(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")


class _M2SourceInput(_M2InputModel):
    source_id: StrictStr
    revision: StrictStr
    kind: Literal["synthetic_fixture", "licensed_reference", "person_provided"]
    locator: StrictStr

    @field_validator("source_id", "revision", "locator")
    @classmethod
    def non_empty_identity(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("must be a non-empty string")
        return value


class _M2ContentPartInput(_M2InputModel):
    model_config = ConfigDict(strict=True, extra="allow")

    content_part_id: StrictStr
    type: Literal["text"]
    text: StrictStr

    @field_validator("content_part_id")
    @classmethod
    def non_empty_id(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("must be a non-empty string")
        return value


class _M2MessageInput(_M2InputModel):
    source_message_id: StrictStr
    order: StrictInt = Field(ge=0)
    role: StrictStr
    locator: StrictStr
    source_time: StrictStr | None
    source_time_zone: StrictStr | None
    content_parts: list[_M2ContentPartInput] = Field(min_length=1)

    @field_validator("source_message_id", "role", "locator")
    @classmethod
    def non_empty_message_fields(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("must be a non-empty string")
        return value


class _M2EvidenceSpanInput(_M2InputModel):
    evidence_id: StrictStr
    source_message_id: StrictStr
    content_part_id: StrictStr
    start: StrictInt
    end: StrictInt
    text: StrictStr
    sha256_utf8: StrictStr

    @field_validator("evidence_id", "source_message_id", "content_part_id", "sha256_utf8")
    @classmethod
    def non_empty_evidence_fields(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("must be a non-empty string")
        return value


class _M2ConversationInput(_M2InputModel):
    contract_version: Literal["m2"]
    conversation_id: StrictStr
    source: _M2SourceInput
    messages: list[_M2MessageInput]
    evidence_spans: list[_M2EvidenceSpanInput] = Field(default_factory=list)

    @field_validator("conversation_id")
    @classmethod
    def non_empty_conversation_id(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("must be a non-empty string")
        return value


@dataclass(frozen=True)
class EvidenceSpan:
    """A validated half-open Unicode span tied to its exact source part."""

    evidence_id: str
    source_message_id: str
    content_part_id: str
    start: int
    end: int
    text: str
    sha256_utf8: str


@dataclass(frozen=True)
class SourceProvenance:
    source_id: str
    source_revision: str
    source_kind: str
    source_locator: str
    source_sha256_utf8: str
    import_intent: str
    contract_version: str
    parser_version: str


@dataclass(frozen=True)
class IngestedMessage:
    source_message_id: str
    order: int
    role: str
    content_parts: tuple[Mapping[str, Any], ...]
    locator: str
    source_time_original: str | None
    source_time_zone: str | None
    source_time_utc: str | None


@dataclass(frozen=True)
class IngestedConversation:
    conversation_id: str
    provenance: SourceProvenance
    messages: tuple[IngestedMessage, ...]
    evidence_spans: tuple[EvidenceSpan, ...]
    quarantined_evidence: tuple["QuarantinedEvidence", ...]


@dataclass(frozen=True)
class QuarantineRecord:
    source_id: str | None
    source_revision: str | None
    reason: str
    source_sha256_utf8: str


@dataclass(frozen=True)
class QuarantinedEvidence:
    evidence_id: str | None
    source_message_id: str | None
    content_part_id: str | None
    reason: str


def _required_string(value: Any, label: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ContractError(f"{label} must be a non-empty string")
    return value


def _normalize_source_time(value: Any, zone_name: Any) -> tuple[str | None, str | None, str | None]:
    if value is None:
        if zone_name is not None:
            raise ContractError("source_time_zone requires source_time")
        return None, None, None
    if not isinstance(value, str) or not value:
        raise ContractError("source_time must be an ISO-8601 string or null")

    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise ContractError("source_time is not valid ISO-8601") from exc

    zone: ZoneInfo | None = None
    if zone_name is not None:
        if not isinstance(zone_name, str) or not zone_name:
            raise ContractError("source_time_zone must be an IANA zone name")
        try:
            zone = ZoneInfo(zone_name)
        except (ZoneInfoNotFoundError, ValueError) as exc:
            raise ContractError(f"unknown IANA time zone: {zone_name}") from exc

    if parsed.tzinfo is not None:
        # An explicit offset identifies one instant. Keep the supplied zone as
        # provenance, but do not reinterpret the instant using that zone.
        return value, zone_name, parsed.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")

    if zone is None:
        raise ContractError("a local source_time requires its IANA source_time_zone")

    # A local clock time is valid only if it round-trips, and is unambiguous
    # only if both folds resolve to the same offset.
    first = parsed.replace(tzinfo=zone, fold=0)
    second = parsed.replace(tzinfo=zone, fold=1)
    first_back = first.astimezone(timezone.utc).astimezone(zone).replace(tzinfo=None)
    second_back = second.astimezone(timezone.utc).astimezone(zone).replace(tzinfo=None)
    if first_back != parsed or second_back != parsed:
        raise ContractError("source_time is nonexistent in source_time_zone")
    if first.utcoffset() != second.utcoffset():
        raise ContractError("source_time is ambiguous in source_time_zone")
    return value, zone_name, first.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def _message_fingerprint(message: Mapping[str, Any]) -> str:
    canonical = json.dumps(message, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return sha256(canonical.encode("utf-8")).hexdigest()


def _recover_source_identity(payload: Any) -> tuple[str, str] | None:
    """Recover a source identity from malformed JSON-contract payloads when possible."""
    if not isinstance(payload, bytes):
        return None
    try:
        document = json.loads(payload.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return None
    if not isinstance(document, dict):
        return None
    source = document.get("source")
    if not isinstance(source, dict):
        return None
    source_id, revision = source.get("source_id"), source.get("revision")
    if (
        isinstance(source_id, str)
        and source_id.strip()
        and isinstance(revision, str)
        and revision.strip()
    ):
        return source_id, revision
    return None


def parse_document(payload: bytes, *, import_intent: str = "development") -> IngestedConversation:
    """Select the versioned input contract while preserving the exact source bytes."""
    if not isinstance(payload, bytes):
        raise TypeError("payload must be bytes so its exact source digest is preserved")
    source_digest = sha256(payload).hexdigest()
    try:
        document = json.loads(payload.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ContractError("source must be valid UTF-8 JSON") from exc
    if not isinstance(document, dict):
        raise ContractError("document must be a JSON object")

    if document.get("contract_version") == M2_CONTRACT_VERSION:
        return _parse_m2_document(document, source_digest, import_intent)
    return _parse_m1_document(document, source_digest, import_intent)


def _parse_m1_document(
    document: dict[str, Any], source_digest: str, import_intent: str
) -> IngestedConversation:
    if document.get("contract_version") != CONTRACT_VERSION:
        raise ContractError(f"contract_version must be {CONTRACT_VERSION!r}")
    if not isinstance(import_intent, str) or not import_intent.strip():
        raise ContractError("import_intent must be a non-empty string")

    source = document.get("source")
    if not isinstance(source, dict):
        raise ContractError("source must be an object")
    source_id = _required_string(source.get("source_id"), "source.source_id")
    revision = _required_string(source.get("revision"), "source.revision")
    kind = _required_string(source.get("kind"), "source.kind")
    locator = _required_string(source.get("locator"), "source.locator")
    if kind not in {"synthetic_fixture", "licensed_reference", "person_provided"}:
        raise ContractError("source.kind is unsupported")

    conversation_id = _required_string(document.get("conversation_id"), "conversation_id")
    raw_messages = document.get("messages")
    if not isinstance(raw_messages, list):
        raise ContractError("messages must be an array")

    messages: list[IngestedMessage] = []
    seen: dict[str, str] = {}
    seen_content_part_ids: set[str] = set()
    for index, raw in enumerate(raw_messages):
        if not isinstance(raw, dict):
            raise ContractError(f"messages[{index}] must be an object")
        message_id = _required_string(raw.get("source_message_id"), f"messages[{index}].source_message_id")
        fingerprint = _message_fingerprint(raw)
        if message_id in seen:
            if seen[message_id] != fingerprint:
                raise ContractError(f"conflicting duplicate source_message_id: {message_id}")
            raise ContractError(f"duplicate source_message_id: {message_id}")
        seen[message_id] = fingerprint
        order = raw.get("order")
        if isinstance(order, bool) or not isinstance(order, int) or order < 0:
            raise ContractError(f"messages[{index}].order must be a non-negative integer")
        role = _required_string(raw.get("role"), f"messages[{index}].role")
        parts = raw.get("content_parts")
        if not isinstance(parts, list) or not parts:
            raise ContractError(f"messages[{index}].content_parts must be a non-empty array")
        normalized_parts: list[Mapping[str, Any]] = []
        for part_index, part in enumerate(parts):
            if not isinstance(part, dict):
                raise ContractError(f"messages[{index}].content_parts[{part_index}] must be an object")
            part_type = _required_string(part.get("type"), "content part type")
            if part_type != "text":
                raise ContractError(f"unsupported content part type: {part_type}")
            content_part_id = _required_string(part.get("content_part_id"), "content_part_id")
            if content_part_id in seen_content_part_ids:
                raise ContractError(f"duplicate content_part_id: {content_part_id}")
            seen_content_part_ids.add(content_part_id)
            text = part.get("text")
            if not isinstance(text, str):
                raise ContractError("text content part must contain a string")
            # Keep source-specific typed-part attributes (for example provider
            # annotations or locators) intact for downstream provenance.
            normalized_parts.append(dict(part))
        message_locator = _required_string(raw.get("locator"), f"messages[{index}].locator")
        original_time, time_zone, time_utc = _normalize_source_time(
            raw.get("source_time"), raw.get("source_time_zone")
        )
        messages.append(
            IngestedMessage(
                source_message_id=message_id,
                order=order,
                role=role,
                content_parts=tuple(normalized_parts),
                locator=message_locator,
                source_time_original=original_time,
                source_time_zone=time_zone,
                source_time_utc=time_utc,
            )
        )

    orders = [message.order for message in messages]
    if len(orders) != len(set(orders)):
        raise ContractError("message order values must be unique")
    messages.sort(key=lambda message: message.order)
    provenance = SourceProvenance(
        source_id=source_id,
        source_revision=revision,
        source_kind=kind,
        source_locator=locator,
        source_sha256_utf8=source_digest,
        import_intent=import_intent,
        contract_version=CONTRACT_VERSION,
        parser_version=PARSER_VERSION,
    )
    valid_evidence, quarantined_evidence = _parse_evidence_spans(document.get("evidence_spans", []), messages)
    return IngestedConversation(
        conversation_id,
        provenance,
        tuple(messages),
        valid_evidence,
        quarantined_evidence,
    )


def _parse_m2_document(
    document: dict[str, Any], source_digest: str, import_intent: str
) -> IngestedConversation:
    if not isinstance(import_intent, str) or not import_intent.strip():
        raise ContractError("import_intent must be a non-empty string")
    try:
        source = _M2ConversationInput.model_validate(document, strict=True)
    except ValidationError as exc:
        errors = exc.errors(include_input=False, include_context=False)
        formatted = []
        field_path = None
        for error in errors:
            path = ".".join(str(part) for part in error["loc"]) or "document"
            field_path = field_path or path
            formatted.append(f"{path}: {error['msg']}")
        raise ContractError("; ".join(formatted), field_path=field_path) from exc

    messages: list[IngestedMessage] = []
    seen_message_ids: dict[str, str] = {}
    seen_content_part_ids: set[str] = set()
    seen_orders: set[int] = set()
    for index, raw in enumerate(source.messages):
        message_path = f"messages.{index}"
        message_data = raw.model_dump(mode="python")
        message_fingerprint = _message_fingerprint(message_data)
        previous = seen_message_ids.get(raw.source_message_id)
        if previous is not None:
            detail = "conflicting duplicate source_message_id" if previous != message_fingerprint else "duplicate source_message_id"
            path = f"{message_path}.source_message_id"
            raise ContractError(f"{path}: {detail}", field_path=path)
        seen_message_ids[raw.source_message_id] = message_fingerprint
        if raw.order in seen_orders:
            path = f"{message_path}.order"
            raise ContractError(f"{path}: message order values must be unique", field_path=path)
        seen_orders.add(raw.order)

        normalized_parts: list[Mapping[str, Any]] = []
        for part_index, part in enumerate(raw.content_parts):
            if part.content_part_id in seen_content_part_ids:
                path = f"{message_path}.content_parts.{part_index}.content_part_id"
                raise ContractError(f"{path}: duplicate content_part_id", field_path=path)
            seen_content_part_ids.add(part.content_part_id)
            normalized_parts.append(part.model_dump(mode="python"))

        try:
            original_time, time_zone, time_utc = _normalize_source_time(
                raw.source_time, raw.source_time_zone
            )
        except ContractError as exc:
            message = str(exc)
            if (
                "unknown IANA time zone" in message
                or "requires its IANA source_time_zone" in message
                or "source_time_zone requires source_time" in message
            ):
                field = "source_time_zone"
            else:
                field = "source_time"
            safe_message = "unknown IANA time zone" if "unknown IANA time zone" in message else message
            path = f"{message_path}.{field}"
            raise ContractError(f"{path}: {safe_message}", field_path=path) from exc

        messages.append(
            IngestedMessage(
                source_message_id=raw.source_message_id,
                order=raw.order,
                role=raw.role,
                content_parts=tuple(normalized_parts),
                locator=raw.locator,
                source_time_original=original_time,
                source_time_zone=time_zone,
                source_time_utc=time_utc,
            )
        )

    messages.sort(key=lambda message: message.order)
    valid_evidence, quarantined_evidence = _parse_evidence_spans(
        [span.model_dump(mode="python") for span in source.evidence_spans], messages
    )
    provenance = SourceProvenance(
        source_id=source.source.source_id,
        source_revision=source.source.revision,
        source_kind=source.source.kind,
        source_locator=source.source.locator,
        source_sha256_utf8=source_digest,
        import_intent=import_intent,
        contract_version=M2_CONTRACT_VERSION,
        parser_version=M2_PARSER_VERSION,
    )
    return IngestedConversation(
        conversation_id=source.conversation_id,
        provenance=provenance,
        messages=tuple(messages),
        evidence_spans=valid_evidence,
        quarantined_evidence=quarantined_evidence,
    )


def _parse_evidence_spans(
    raw_spans: Any, messages: list[IngestedMessage]
) -> tuple[tuple[EvidenceSpan, ...], tuple[QuarantinedEvidence, ...]]:
    if not isinstance(raw_spans, list):
        raise ContractError("evidence_spans must be an array")

    by_message_id = {message.source_message_id: message for message in messages}
    candidates: list[tuple[Mapping[str, Any], str | None, str | None, str | None]] = []
    quarantined: list[QuarantinedEvidence] = []
    for raw in raw_spans:
        if not isinstance(raw, dict):
            quarantined.append(QuarantinedEvidence(None, None, None, "evidence span must be an object"))
            continue
        evidence_id = raw.get("evidence_id") if isinstance(raw.get("evidence_id"), str) else None
        message_id = raw.get("source_message_id") if isinstance(raw.get("source_message_id"), str) else None
        part_id = raw.get("content_part_id") if isinstance(raw.get("content_part_id"), str) else None
        candidates.append((raw, evidence_id, message_id, part_id))

    evidence_id_counts: dict[str, int] = {}
    for _, evidence_id, _, _ in candidates:
        if evidence_id:
            evidence_id_counts[evidence_id] = evidence_id_counts.get(evidence_id, 0) + 1

    accepted: list[EvidenceSpan] = []
    for raw, evidence_id, message_id, part_id in candidates:
        reason: str | None = None
        if not evidence_id or not message_id or not part_id:
            reason = "evidence_id, source_message_id, and content_part_id are required"
        elif evidence_id_counts[evidence_id] > 1:
            reason = "duplicate evidence_id"
        else:
            message = by_message_id.get(message_id)
            if message is None:
                reason = "evidence references an unknown source_message_id"
            elif message.role != "user":
                reason = "non-user message cannot support direct evidence"
            else:
                part = next(
                    (part for part in message.content_parts if part.get("content_part_id") == part_id),
                    None,
                )
                if part is None:
                    reason = "evidence content_part_id does not belong to source_message_id"
                elif part.get("type") != "text" or not isinstance(part.get("text"), str):
                    reason = "evidence must reference one text content part"
                else:
                    start, end = raw.get("start"), raw.get("end")
                    exact_text, digest = raw.get("text"), raw.get("sha256_utf8")
                    if (
                        isinstance(start, bool)
                        or isinstance(end, bool)
                        or not isinstance(start, int)
                        or not isinstance(end, int)
                        or not isinstance(exact_text, str)
                        or not isinstance(digest, str)
                    ):
                        reason = "evidence offsets, exact text, and UTF-8 digest are required"
                    else:
                        candidate = EvidenceSpan(
                            evidence_id, message_id, part_id, start, end, exact_text, digest
                        )
                        if validate_evidence_span(part["text"], candidate, role=message.role):
                            accepted.append(candidate)
                        else:
                            reason = "evidence offsets, exact slice, or UTF-8 digest do not validate"
        if reason is not None:
            quarantined.append(QuarantinedEvidence(evidence_id, message_id, part_id, reason))
    return tuple(accepted), tuple(quarantined)


def parse_documents(
    documents: Iterable[bytes], *, import_intent: str = "development"
) -> tuple[tuple[IngestedConversation, ...], tuple[QuarantineRecord, ...]]:
    """Parse a batch and quarantine malformed or conflicting source identities.

    Identical bytes for an identical source ID and revision are replayed once.
    A changed payload for that same identity quarantines every copy in the
    batch. Distinct source IDs are never deduplicated by message text.
    """
    # Each record participates in identity conflict detection, including a
    # malformed payload whose source ID and revision can still be recovered.
    records: list[tuple[str, tuple[str, str] | None, IngestedConversation | None, str | None]] = []
    for payload in documents:
        digest = sha256(payload).hexdigest() if isinstance(payload, bytes) else ""
        try:
            conversation = parse_document(payload, import_intent=import_intent)
            identity = (conversation.provenance.source_id, conversation.provenance.source_revision)
            records.append((digest, identity, conversation, None))
        except (ContractError, TypeError) as exc:
            records.append((digest, _recover_source_identity(payload), None, str(exc)))

    # Collapse byte-identical replays before conflict detection. This applies
    # to malformed payloads too: one bad replay should yield one quarantine.
    unique_records: list[
        tuple[str, tuple[str, str] | None, IngestedConversation | None, str | None]
    ] = []
    seen_input: set[tuple[tuple[str, str] | None, str]] = set()
    for record in records:
        digest, identity, _, _ = record
        replay_key = (identity, digest)
        if digest:
            if replay_key in seen_input:
                continue
            seen_input.add(replay_key)
        unique_records.append(record)
    records = unique_records

    by_identity: dict[tuple[str, str], list[tuple[str, IngestedConversation | None, str | None]]] = {}
    for digest, identity, conversation, error in records:
        if identity is not None:
            by_identity.setdefault(identity, []).append((digest, conversation, error))

    conflicts = {
        identity
        for identity, items in by_identity.items()
        if len({digest for digest, _, _ in items}) > 1
    }

    accepted: list[IngestedConversation] = []
    quarantined: list[QuarantineRecord] = []
    seen: set[tuple[str, str, str]] = set()
    for digest, identity, conversation, error in records:
        if identity in conflicts:
            quarantined.append(
                QuarantineRecord(
                    identity[0], identity[1], "conflicting payloads for same source ID and revision", digest
                )
            )
            continue
        if conversation is None:
            source_id, revision = identity if identity is not None else (None, None)
            quarantined.append(QuarantineRecord(source_id, revision, error or "invalid source payload", digest))
            continue
        provenance = conversation.provenance
        key = (provenance.source_id, provenance.source_revision)
        replay_key = (*key, digest)
        if replay_key in seen:
            continue
        seen.add(replay_key)
        accepted.append(conversation)
    return tuple(accepted), tuple(quarantined)


def validate_evidence_span(part_text: str, span: EvidenceSpan, *, role: str) -> bool:
    """Check exact code-point offsets, text, digest, and user authorship."""
    if role != "user" or not isinstance(part_text, str):
        return False
    if not span.evidence_id or not span.source_message_id or not span.content_part_id:
        return False
    if (
        isinstance(span.start, bool)
        or isinstance(span.end, bool)
        or not isinstance(span.start, int)
        or not isinstance(span.end, int)
        or span.start < 0
        or span.end < span.start
        or span.end > len(part_text)
    ):
        return False
    exact = part_text[span.start : span.end]
    digest = sha256(exact.encode("utf-8")).hexdigest()
    return exact == span.text and digest == span.sha256_utf8
