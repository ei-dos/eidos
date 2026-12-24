"""Immutable evidence and source identities shared by ingestion and storage."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Mapping


class ContractError(ValueError):
    """The document does not satisfy its versioned input contract."""

    def __init__(self, message: str, *, field_path: str | None = None) -> None:
        super().__init__(message)
        self.field_path = field_path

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
