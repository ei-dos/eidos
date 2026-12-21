"""M1 source-preserving conversation ingestion."""

from .parser import (
    ContractError,
    EvidenceSpan,
    IngestedConversation,
    IngestedMessage,
    QuarantinedEvidence,
    QuarantineRecord,
    parse_documents,
    parse_document,
    validate_evidence_span,
)
from .native import NativeExportBatch, NativeItemOutcome, parse_native_exports

__all__ = [
    "ContractError",
    "EvidenceSpan",
    "IngestedConversation",
    "IngestedMessage",
    "QuarantinedEvidence",
    "QuarantineRecord",
    "NativeExportBatch",
    "NativeItemOutcome",
    "parse_documents",
    "parse_document",
    "parse_native_exports",
    "validate_evidence_span",
]
