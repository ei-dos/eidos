"""Evidence-backed pilot readiness gates without policy inference."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum


class GateStatus(StrEnum):
    """Explicit state reported for a release evidence gate."""

    PASSED = "passed"
    FAILED = "failed"
    PENDING = "pending"


MANDATORY_PILOT_GATES = (
    "consent_privacy",
    "restore_drill",
    "deletion_propagation",
    "incident_response",
    "security_review",
    "explicit_pilot_consent",
    "operational_metrics",
    "access_audit",
    "support_and_feedback",
)


@dataclass(frozen=True)
class GateEvidence:
    """One gate's reported status and a reference to supporting evidence."""

    status: GateStatus
    evidence_reference: str | None


@dataclass(frozen=True)
class ReadinessResult:
    """Deterministic readiness outcome and unmet gate names."""

    pilot_ready: bool
    pending_gates: tuple[str, ...]
    failed_gates: tuple[str, ...]
    missing_evidence_gates: tuple[str, ...]


def evaluate_pilot_readiness(
    gates: Mapping[str, GateEvidence],
) -> ReadinessResult:
    """Require every mandatory gate to pass and cite evidence.

    Unknown gates are ignored. Missing mandatory gates, invalid entries,
    pending or failed statuses, and empty evidence references all keep the
    result not ready. This function applies no policy beyond that conjunction.
    """
    if not isinstance(gates, Mapping):
        raise TypeError("GATES_MAPPING_REQUIRED")

    pending: list[str] = []
    failed: list[str] = []
    missing_evidence: list[str] = []
    for name in MANDATORY_PILOT_GATES:
        item = gates.get(name)
        if not isinstance(item, GateEvidence):
            pending.append(name)
            missing_evidence.append(name)
            continue
        if item.status == GateStatus.PENDING:
            pending.append(name)
        elif item.status == GateStatus.FAILED:
            failed.append(name)
        elif item.status != GateStatus.PASSED:
            pending.append(name)
        if not isinstance(item.evidence_reference, str) or not item.evidence_reference.strip():
            missing_evidence.append(name)

    is_ready = not pending and not failed and not missing_evidence
    return ReadinessResult(
        pilot_ready=is_ready,
        pending_gates=tuple(pending),
        failed_gates=tuple(failed),
        missing_evidence_gates=tuple(missing_evidence),
    )
