"""Evidence-backed M7 expansion proposals."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum

from eidos.ops.readiness import ReadinessResult


class ExpansionKind(StrEnum):
    """The capability area proposed for evidence-backed expansion."""

    SOURCE = "source"
    DIMENSION = "dimension"
    RETRIEVAL = "retrieval"
    INFRASTRUCTURE = "infrastructure"


@dataclass(frozen=True)
class ExpansionProposal:
    """A proposal with references to evidence and design artifacts."""

    proposal_id: str
    kind: ExpansionKind
    user_value_evidence: str | None
    operational_need_evidence: str | None
    measured_need_evidence: str | None
    m6_pilot_evidence: str | None
    source_data_type: str | None = None
    consent_design_evidence: str | None = None
    deletion_design_evidence: str | None = None
    evaluation_design_evidence: str | None = None


@dataclass(frozen=True)
class ExpansionDecision:
    """Eligibility result; eligibility is not deployment authorization."""

    eligible_for_prioritization: bool
    unmet_requirements: tuple[str, ...]


def evaluate_expansion_proposal(
    proposal: ExpansionProposal,
    *,
    m6_readiness: ReadinessResult,
) -> ExpansionDecision:
    """Require M6 evidence and measured need before an M7 proposal advances.

    Evidence references are checked for presence only. This function cannot
    verify their contents, approve policy, or authorize implementation or release.
    """
    if not isinstance(proposal, ExpansionProposal):
        raise TypeError("EXPANSION_PROPOSAL_REQUIRED")
    if not isinstance(m6_readiness, ReadinessResult):
        raise TypeError("M6_READINESS_RESULT_REQUIRED")
    if not isinstance(proposal.kind, ExpansionKind):
        raise TypeError("EXPANSION_KIND_REQUIRED")

    requirements: dict[str, str | None] = {
        "proposal_id": proposal.proposal_id,
        "user_value_evidence": proposal.user_value_evidence,
        "operational_need_evidence": proposal.operational_need_evidence,
        "measured_need_evidence": proposal.measured_need_evidence,
        "m6_pilot_evidence": proposal.m6_pilot_evidence,
    }
    if (
        not m6_readiness.pilot_ready
        or m6_readiness.pending_gates
        or m6_readiness.failed_gates
        or m6_readiness.missing_evidence_gates
    ):
        requirements["m6_readiness_gate"] = None
    if proposal.kind == ExpansionKind.SOURCE:
        requirements.update(
            {
                "source_data_type": proposal.source_data_type,
                "consent_design_evidence": proposal.consent_design_evidence,
                "deletion_design_evidence": proposal.deletion_design_evidence,
                "evaluation_design_evidence": proposal.evaluation_design_evidence,
            }
        )

    unmet = tuple(
        name
        for name, value in requirements.items()
        if not isinstance(value, str) or not value.strip()
    )
    return ExpansionDecision(not unmet, unmet)
