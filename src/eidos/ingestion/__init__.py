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

__all__ = [
    "ContractError",
    "EvidenceSpan",
    "IngestedConversation",
    "IngestedMessage",
    "QuarantinedEvidence",
    "QuarantineRecord",
    "parse_documents",
    "parse_document",
    "validate_evidence_span",
]
