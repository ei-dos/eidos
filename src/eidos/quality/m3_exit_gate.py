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


@dataclass(frozen=True)
class RequiredCriterion:
    """One explicit M3 acceptance row and the evidence expected for it."""

    key: str
    evidence_expectation: str


REQUIRED_M3_CRITERIA = (
    RequiredCriterion(
        "verified_upload_consent_scope",
        "Approved source and purpose scope, consent validity, and revocation handling.",
    ),
    RequiredCriterion(
        "authenticated_principal_tenant_binding",
        "Server-derived principal-to-tenant binding and cross-tenant denial evidence.",
    ),
    RequiredCriterion(
        "upload_bounds_and_preflight_safety",
        "File/member/expanded-size limits, archive/path defenses, timeout bounds, and fail-closed preflight.",
    ),
    RequiredCriterion(
        "synthetic_adapter_role_locator_and_order",
        "Supported synthetic adapter preserves role, sequence, source locator, and user-only direct evidence.",
    ),
    RequiredCriterion(
        "synthetic_timestamp_provenance_and_unknowns",
        "Synthetic timestamp source, format/timezone/precision preservation, and missing-as-unknown behavior.",
    ),
    RequiredCriterion(
        "actual_export_format_and_timestamp_verification",
        "Separately reviewed actual-export field and timestamp verification; synthetic fixtures do not satisfy this row.",
    ),
    RequiredCriterion(
        "import_request_idempotency",
        "Same tenant/key/canonical request reuses the result; a new upload intent remains distinct.",
    ),
    RequiredCriterion(
        "changed_request_conflict_409",
        "Changed canonical payload under a reused idempotency key returns the approved conflict response.",
    ),
    RequiredCriterion(
        "bounded_transient_retry_at_most_five",
        "Transient-only retries are bounded to at most five retries after the initial attempt.",
    ),
    RequiredCriterion(
        "checkpoint_resume_idempotency",
        "Interrupted processing resumes from checkpoints without duplicating completed side effects.",
    ),
    RequiredCriterion(
        "visible_partial_success_and_error_counts",
        "Partial completion, rejected/failed units, and safe error categories are visible to the user.",
    ),
    RequiredCriterion(
        "tenant_scoped_read_fence",
        "Authenticated reads cannot cross tenant boundaries or expose fenced/expired imports.",
    ),
    RequiredCriterion(
        "tenant_scoped_write_fence",
        "Authenticated writes and worker commits cannot cross tenant boundaries or bypass fencing.",
    ),
    RequiredCriterion(
        "retention_expiry_fence",
        "Retention expiry blocks reads and new processing according to the approved policy.",
    ),
    RequiredCriterion(
        "deletion_read_job_provider_dispatch_fence",
        "Deletion immediately blocks reads, new jobs, retries, and provider dispatch.",
    ),
    RequiredCriterion(
        "all_store_and_derived_data_purge",
        "Deletion evidence covers canonical storage and all in-scope derived stores, indexes, and caches.",
    ),
    RequiredCriterion(
        "provider_copy_purge",
        "Every configured provider copy has a verified purge receipt.",
    ),
    RequiredCriterion(
        "backup_purge_and_restore_non_resurrection",
        "Backup purge and isolated restore evidence show deleted data cannot reappear.",
    ),
    RequiredCriterion(
        "content_free_logs_and_traces",
        "Captured logs, traces, metrics, and dead-letter metadata contain no source content or secrets.",
    ),
    RequiredCriterion(
        "safe_error_content",
        "User-visible and operational errors expose stable safe codes, not raw payloads or exception text.",
    ),
    RequiredCriterion(
        "user_visible_processing_status_and_results",
        "The user can see accepted/running/terminal state and retrieve validated results or partial outcomes.",
    ),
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
    evidence_expectation: str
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
    references must point to artifacts appropriate to the row and reviewed by
    the caller. In particular, synthetic fixtures cannot satisfy the actual
    export verification row. This pure evaluator does not dereference or
    validate external evidence. It never authorizes personal-data processing
    or a pilot. SLO targets are not inputs and are not treated as measured
    outcomes here.
    """
    if not isinstance(evidence, Mapping):
        raise TypeError("M3_EVIDENCE_MAPPING_REQUIRED")

    results: list[CriterionResult] = []
    for criterion in REQUIRED_M3_CRITERIA:
        name = criterion.key
        item = evidence.get(name)
        if not isinstance(item, CriterionEvidence):
            results.append(
                CriterionResult(
                    name,
                    criterion.evidence_expectation,
                    GateStatus.PENDING,
                    None,
                    None,
                    None,
                )
            )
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
                criterion.evidence_expectation,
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
