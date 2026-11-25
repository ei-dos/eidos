"""Evidence-backed M3 exit checks; this is not a processing authorization."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date
from enum import Enum


class GateStatus(str, Enum):
    """Reported state of an M3 acceptance criterion."""

    PASS = "pass"
    FAIL = "fail"
    PENDING = "pending"


REQUIRED_M3_CRITERIA = (
    "upload_consent_tenant_scope_and_ownership",
    "upload_file_size_archive_path_timeout_safety",
    "actual_export_adapter_timestamp_provenance",
    "import_idempotency_409_retry_partial_success",
    "production_auth_tenant_read_write_fence_and_retention",
    "deletion_provider_backup_purge_and_restore",
    "content_free_logging",
    "user_visible_results_and_partial_error_reporting",
)


@dataclass(frozen=True)
class CriterionEvidence:
    """Caller-reviewed status and provenance for one evidence artifact."""

    status: GateStatus
    evidence_reference: str | None
    reviewer_role: str | None = None
    reviewed_on: str | None = None


@dataclass(frozen=True)
class CriterionResult:
    """Evaluated status for one required M3 criterion."""

    name: str
    status: GateStatus
    evidence_reference: str | None
    reviewer_role: str | None
    reviewed_on: str | None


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
    """Mark M3 complete only when every required row has reviewed pass evidence.

    Missing or malformed evidence remains pending. A pass without a nonblank
    reference, reviewer role, or valid ISO date also remains pending. Evidence
    references must point to artifacts reviewed by the caller; this pure
    evaluator does not dereference or validate external evidence. It never
    authorizes personal-data processing or a pilot. SLO targets are not inputs
    and are not treated as measured outcomes here.
    """
    if not isinstance(evidence, Mapping):
        raise TypeError("M3_EVIDENCE_MAPPING_REQUIRED")

    results: list[CriterionResult] = []
    for name in REQUIRED_M3_CRITERIA:
        item = evidence.get(name)
        if not isinstance(item, CriterionEvidence):
            results.append(CriterionResult(name, GateStatus.PENDING, None, None, None))
            continue

        reference = item.evidence_reference
        has_reference = isinstance(reference, str) and bool(reference.strip())
        reviewer_role = item.reviewer_role.strip() if isinstance(item.reviewer_role, str) else ""
        reviewed_on = item.reviewed_on
        has_review_date = isinstance(reviewed_on, str) and _is_iso_date(reviewed_on)

        if item.status == GateStatus.PASS:
            status = (
                GateStatus.PASS
                if has_reference and reviewer_role and has_review_date
                else GateStatus.PENDING
            )
        elif item.status in (GateStatus.FAIL, GateStatus.PENDING):
            status = item.status
        else:
            status = GateStatus.PENDING

        results.append(
            CriterionResult(
                name,
                status,
                reference.strip() if has_reference else None,
                reviewer_role or None,
                reviewed_on if has_review_date else None,
            )
        )

    complete = all(result.status == GateStatus.PASS for result in results)
    return M3ExitGateReport(tuple(results), complete)


def _is_iso_date(value: str) -> bool:
    try:
        return date.fromisoformat(value).isoformat() == value
    except ValueError:
        return False
