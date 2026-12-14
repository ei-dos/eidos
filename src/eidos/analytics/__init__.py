"""Metadata-only analytics authorization contracts."""

from .rights import (
    OperationDecision,
    RightsGateDecision,
    SourceIdentity,
    evaluate_rights,
)

__all__ = [
    "OperationDecision",
    "RightsGateDecision",
    "SourceIdentity",
    "evaluate_rights",
]
