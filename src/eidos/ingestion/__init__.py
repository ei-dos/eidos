"""Native source ingestion and its normalized internal evidence contract."""

from .native import NativeExportBatch, NativeItemOutcome, parse_native_exports
from .parser import (
    ContractError,
    EvidenceSpan,
    IngestedConversation,
    IngestedMessage,
    QuarantinedEvidence,
    QuarantineRecord,
    parse_document,
    validate_evidence_span,
)

__all__ = [
    "ContractError",
    "EvidenceSpan",
    "IngestedConversation",
    "IngestedMessage",
    "QuarantinedEvidence",
    "QuarantineRecord",
    "NativeExportBatch",
    "NativeItemOutcome",
    "parse_document",
    "parse_native_exports",
    "validate_evidence_span",
]
