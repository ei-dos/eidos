"""Evidence-backed M3 exit checks; this is not a processing authorization."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from enum import Enum


class GateStatus(str, Enum):
    """Reported state of an M3 acceptance criterion."""

    PASS = "pass"
    FAIL = "fail"
    PENDING = "pending"


REQUIRED_M3_CRITERIA = (
    "actual_export_timestamp_verification",
    "production_auth_consent_tenant_proof",
    "retention_deletion_backup_purge_restore",
    "content_free_logging",
)


@dataclass(frozen=True)
class CriterionEvidence:
    """Caller-reviewed criterion status and reference to its evidence artifact."""

    status: GateStatus
    evidence_reference: str | None


@dataclass(frozen=True)
class CriterionResult:
    """Evaluated status for one required M3 criterion."""

    name: str
    status: GateStatus
    evidence_reference: str | None


@dataclass(frozen=True)
class M3ExitGateReport:
    """M3 evidence outcome, explicitly separate from processing/pilot authority."""

    criteria: tuple[CriterionResult, ...]
    m3_exit_complete: bool
    personal_data_processing_authorized: bool = False
    pilot_authorized: bool = False


def evaluate_m3_exit_gate(
    evidence: Mapping[str, CriterionEvidence],
) -> M3ExitGateReport:
    """Mark M3 complete only when every required criterion passes with a reference.

    Missing or malformed evidence remains pending. A pass without a nonblank
    reference also remains pending. Evidence references must point to artifacts
    reviewed by the caller; this pure evaluator does not dereference or validate
    external evidence. It never authorizes personal-data processing or a pilot.
    SLO targets are not inputs and are not treated as measured outcomes here.
    """
    if not isinstance(evidence, Mapping):
        raise TypeError("M3_EVIDENCE_MAPPING_REQUIRED")

    results: list[CriterionResult] = []
    for name in REQUIRED_M3_CRITERIA:
        item = evidence.get(name)
        if not isinstance(item, CriterionEvidence):
            results.append(CriterionResult(name, GateStatus.PENDING, None))
            continue

        reference = item.evidence_reference
        has_reference = isinstance(reference, str) and bool(reference.strip())
        if item.status == GateStatus.PASS and not has_reference:
            results.append(CriterionResult(name, GateStatus.PENDING, None))
        else:
            results.append(
                CriterionResult(name, item.status, reference if has_reference else None)
            )

    complete = all(result.status == GateStatus.PASS for result in results)
    return M3ExitGateReport(tuple(results), complete)
