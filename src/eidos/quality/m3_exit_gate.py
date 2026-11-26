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
    """One M3 acceptance row, separating repository evidence from deployed proof."""

    key: str
    evidence_expectation: str
    repository_evidence: tuple[str, ...] = ()
    external_evidence_expectation: str | None = None


REQUIRED_M3_CRITERIA = (
    RequiredCriterion(
        "verified_upload_consent_scope",
        "Approved source and purpose scope, consent validity, and revocation handling.",
        ("tests/unit/test_canonical_v1_pipeline.py::test_unverified_consent_is_blocked_before_import",),
        "Owner-approved production consent policy and deployed enforcement/revocation evidence.",
    ),
    RequiredCriterion(
        "authenticated_principal_tenant_binding",
        "Server-derived principal-to-tenant binding and cross-tenant denial evidence.",
        ("tests/storage/test_storage_unit.py::test_requires_authenticated_user_context_before_connecting",),
        "Deployed authentication/principal binding and authorization review or test evidence.",
    ),
    RequiredCriterion(
        "upload_bounds_and_preflight_safety",
        "File/member/expanded-size limits, archive/path defenses, timeout bounds, and fail-closed preflight.",
        (
            "Synthetic code evidence only — PR #19 @ 488b2e52306068e7926e47c9db04aaaddd68f66e: "
            "tests/unit/test_upload_preflight.py::test_checks_synthetic_zip_metadata_without_decoding_member_content",
            "Synthetic code evidence only — PR #19 @ 488b2e52306068e7926e47c9db04aaaddd68f66e: "
            "tests/unit/test_synthetic_import_coordinator.py::test_upload_accepts_before_parse_and_worker_redacts_quarantine",
        ),
        "Approved upload limits plus deployed preflight, archive, and timeout verification.",
    ),
    RequiredCriterion(
        "synthetic_adapter_role_locator_and_order",
        "Supported synthetic adapter preserves role, sequence, source locator, and user-only direct evidence.",
        (
            "Synthetic code evidence only — PR #19 @ 488b2e52306068e7926e47c9db04aaaddd68f66e: "
            "tests/unit/test_synthetic_import_coordinator.py::test_ordering_retry_mismatch_partial_summary_and_non_disclosure",
            "Synthetic code evidence only — PR #19 @ 488b2e52306068e7926e47c9db04aaaddd68f66e: "
            "tests/storage/test_postgres_storage.py::test_atomic_observation_commit_preserves_lineage_and_holds_unverified_candidates",
            "Synthetic fail-closed attribution evidence only — PR #19 @ 488b2e52306068e7926e47c9db04aaaddd68f66e: "
            "tests/storage/test_postgres_storage.py::test_standalone_evidence_write_recomputes_forged_direct_labels",
            "Synthetic fail-closed attribution evidence only — PR #19 @ 488b2e52306068e7926e47c9db04aaaddd68f66e: "
            "tests/unit/test_observation_validation.py::test_missing_attribution_quarantines_and_holds_candidate",
            "Synthetic fixture — PR #19 @ 488b2e52306068e7926e47c9db04aaaddd68f66e: "
            "evals/fixtures/vertical-slice-synthetic-v1.json",
        ),
    ),
    RequiredCriterion(
        "synthetic_timestamp_provenance_and_unknowns",
        "Synthetic timestamp source, format/timezone/precision preservation, and missing-as-unknown behavior.",
        (
            "Synthetic code evidence only — PR #19 @ 488b2e52306068e7926e47c9db04aaaddd68f66e: "
            "tests/contract/test_source_time_sidecar_contract.py::test_all_statuses_keep_parsed_instant_unknown",
            "Synthetic PostgreSQL evidence only — PR #19 @ 488b2e52306068e7926e47c9db04aaaddd68f66e: "
            "tests/storage/test_source_time_sidecar.py::test_repository_round_trips_source_time_statuses_by_adapter_version",
            "Synthetic fixture — PR #19 @ 488b2e52306068e7926e47c9db04aaaddd68f66e: "
            "evals/fixtures/vertical-slice-synthetic-v1.json",
        ),
    ),
    RequiredCriterion(
        "actual_export_format_and_timestamp_verification",
        "Separately reviewed actual-export field and timestamp verification; synthetic fixtures do not satisfy this row.",
        (),
        "Reviewed external export samples and field/timestamp verification report; synthetic fixtures are ineligible.",
    ),
    RequiredCriterion(
        "import_request_idempotency",
        "Same tenant/key/canonical request reuses the result; a new upload intent remains distinct.",
        (
            "Synthetic PostgreSQL evidence only — PR #19 @ 488b2e52306068e7926e47c9db04aaaddd68f66e: "
            "tests/storage/test_postgres_storage.py::test_atomic_import_acceptance_replay_conflict_and_status",
            "Synthetic PostgreSQL evidence only — PR #19 @ 488b2e52306068e7926e47c9db04aaaddd68f66e: "
            "tests/storage/test_postgres_storage.py::test_same_hash_new_intent_creates_import_and_idempotency_replays",
            "Synthetic code evidence only — PR #19 @ 488b2e52306068e7926e47c9db04aaaddd68f66e: "
            "tests/unit/test_synthetic_import_coordinator.py::test_ordering_retry_mismatch_partial_summary_and_non_disclosure",
        ),
        "Operational/API replay evidence for the approved request key semantics.",
    ),
    RequiredCriterion(
        "changed_request_conflict_409",
        "Changed canonical payload under a reused idempotency key returns the approved conflict response.",
        (
            "Synthetic API code evidence only — "
            "tests/unit/test_import_application.py::test_api_route_replay_mismatch_and_legacy_route_are_separate",
        ),
        "Deployed HTTP/API evidence that changed requests return the approved 409 response.",
    ),
    RequiredCriterion(
        "import_cancellation_contract",
        "Tenant-scoped idempotent cancellation fences queued and running work, preserves terminal states, and returns a safe status.",
        (
            "Synthetic API/auth/tenant/idempotency evidence — "
            "tests/unit/test_import_application.py::test_cancel_import_is_tenant_scoped_idempotent_and_returns_safe_status",
            "Synthetic API authentication/key-conflict evidence — "
            "tests/unit/test_import_application.py::test_cancel_import_maps_authentication_and_key_conflict_safely",
            "Synthetic PostgreSQL queued-job, outbox, and replay evidence — "
            "tests/storage/test_postgres_storage.py::test_cancel_import_fences_queued_jobs_and_replays_idempotently",
            "Synthetic PostgreSQL worker claim/dispatch/commit fence evidence — "
            "tests/storage/test_postgres_storage.py::test_cancel_import_fences_running_dispatch_and_commit",
            "Synthetic PostgreSQL terminal-state and deletion-fence evidence — "
            "tests/storage/test_postgres_storage.py::test_cancel_import_preserves_terminal_states_and_hides_deletion_fences",
        ),
        "Deployed authentication-to-tenant binding and observed API/worker cancellation-fence evidence.",
    ),
    RequiredCriterion(
        "bounded_transient_retry_at_most_five",
        "Transient-only retries are bounded to at most five retries after the initial attempt.",
        (
            "Synthetic PostgreSQL evidence only — PR #19 @ 488b2e52306068e7926e47c9db04aaaddd68f66e: "
            "tests/storage/test_postgres_storage.py::test_job_allows_five_retries_after_initial_attempt",
        ),
        "Configured worker retry execution evidence, including transient classification and attempt counts.",
    ),
    RequiredCriterion(
        "checkpoint_resume_idempotency",
        "Interrupted processing resumes from checkpoints without duplicating completed side effects.",
        (
            "Synthetic PostgreSQL evidence only — "
            "tests/storage/test_postgres_storage.py::test_conversation_resume_after_interrupted_commit_has_no_duplicate_outputs",
        ),
        "Worker interruption/reclaim run evidence proving checkpoint resume and side-effect idempotency.",
    ),
    RequiredCriterion(
        "visible_partial_success_and_error_counts",
        "Partial completion, rejected/failed units, and safe error categories are visible to the user.",
        (
            "Synthetic PostgreSQL status evidence only — PR #19 @ 488b2e52306068e7926e47c9db04aaaddd68f66e: "
            "tests/storage/test_postgres_storage.py::test_atomic_fanout_and_conversation_commit_redacts_quarantine_and_finishes_import",
            "Synthetic code/non-disclosure evidence only — PR #19 @ 488b2e52306068e7926e47c9db04aaaddd68f66e: "
            "tests/unit/test_synthetic_import_coordinator.py::test_ordering_retry_mismatch_partial_summary_and_non_disclosure",
        ),
        "Operational/API evidence showing partial-result and safe error counts in the user response.",
    ),
    RequiredCriterion(
        "tenant_scoped_read_fence",
        "Authenticated reads cannot cross tenant boundaries or expose fenced/expired imports.",
        ("tests/storage/test_storage_unit.py::test_requires_authenticated_user_context_before_connecting", "tests/storage/test_postgres_storage.py::test_every_read_is_scoped_to_authenticated_user"),
        "Deployed authenticated cross-tenant and expired/deleted import read-denial evidence.",
    ),
    RequiredCriterion(
        "tenant_scoped_write_fence",
        "Authenticated writes and worker commits cannot cross tenant boundaries or bypass fencing.",
        ("tests/storage/test_storage_unit.py::test_rejects_record_owner_mismatch_before_connecting", "tests/storage/test_postgres_storage.py::test_cross_tenant_row_links_are_rejected_by_composite_foreign_key"),
        "Deployed cross-tenant write and worker-commit denial evidence.",
    ),
    RequiredCriterion(
        "retention_expiry_fence",
        "Retention expiry blocks reads and new processing according to the approved policy.",
        (
            "Synthetic PostgreSQL lock-wait evidence only — PR #20 @ 8ed160d20621c8b57f53ef5b48b1c5dddff03c4e: "
            "tests/storage/test_postgres_storage.py::test_child_insert_waiting_on_import_lock_is_fenced_after_retention_deadline",
        ),
        "Deployed expiry/read/processing fence evidence under the approved one-year retention policy.",
    ),
    RequiredCriterion(
        "deletion_read_job_provider_dispatch_fence",
        "Deletion immediately blocks reads, new jobs, retries, and provider dispatch.",
        (),
        "Operational deletion lifecycle evidence covering read, job, retry, and provider dispatch fences.",
    ),
    RequiredCriterion(
        "all_store_and_derived_data_purge",
        "Deletion evidence covers canonical storage and all in-scope derived stores, indexes, and caches.",
        (),
        "Reviewed purge receipts for every in-scope primary and derived store, index, and cache.",
    ),
    RequiredCriterion(
        "provider_copy_purge",
        "Every configured provider copy has a verified purge receipt.",
        (),
        "Provider inventory and provider-issued purge receipts; no provider evidence is present in this repository.",
    ),
    RequiredCriterion(
        "backup_purge_and_restore_non_resurrection",
        "Backup purge and isolated restore evidence show deleted data cannot reappear.",
        (),
        "Backup purge receipt and isolated restore test evidence; no backup/restore evidence is present in this repository.",
    ),
    RequiredCriterion(
        "content_free_logs_and_traces",
        "Captured logs, traces, metrics, and dead-letter metadata contain no source content or secrets.",
        ("tests/quality/test_harness.py::test_approved_golden_fixture_reports_contract_checks (synthetic harness only)",),
        "Captured deployed logs, traces, metrics, and dead-letter samples reviewed for content/secrets.",
    ),
    RequiredCriterion(
        "safe_error_content",
        "User-visible and operational errors expose stable safe codes, not raw payloads or exception text.",
        (
            "Synthetic storage/status evidence only — PR #19 @ 488b2e52306068e7926e47c9db04aaaddd68f66e: "
            "tests/storage/test_postgres_storage.py::test_atomic_import_acceptance_replay_conflict_and_status",
            "Synthetic code/non-disclosure evidence only — PR #19 @ 488b2e52306068e7926e47c9db04aaaddd68f66e: "
            "tests/unit/test_synthetic_import_coordinator.py::test_ordering_retry_mismatch_partial_summary_and_non_disclosure",
        ),
        "Deployed API and operational error samples reviewed for safe content.",
    ),
    RequiredCriterion(
        "user_visible_processing_status_and_results",
        "The user can see accepted/running/terminal state and retrieve validated results or partial outcomes.",
        (),
        "Deployed user flow evidence for processing status, terminal results, and partial outcomes.",
    ),
)


@dataclass(frozen=True)
class CriterionEvidence:
    """Caller-reviewed repository and external evidence assessments."""

    repository_status: GateStatus | None = GateStatus.PENDING
    repository_evidence_reference: str | None = None
    repository_reviewer_role: str | None = None
    repository_reviewed_on: str | None = None
    external_status: GateStatus = GateStatus.PENDING
    external_evidence_reference: str | None = None
    external_reviewer_role: str | None = None
    external_reviewed_on: str | None = None


@dataclass(frozen=True)
class CriterionResult:
    """Evaluated status for one required M3 criterion."""

    name: str
    evidence_expectation: str
    status: GateStatus
    repository_status: GateStatus | None
    repository_evidence_reference: str | None
    repository_reviewer_role: str | None
    repository_reviewed_on: str | None
    repository_evidence: tuple[str, ...]
    external_evidence_expectation: str | None
    external_status: GateStatus
    external_evidence_reference: str | None
    external_reviewer_role: str | None
    external_reviewed_on: str | None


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

    Missing or malformed evidence remains pending. Each non-pending assessment
    requires its own nonblank evidence reference, reviewer role, and valid ISO
    review date. A repository PASS also requires a repository evidence locator
    on the criterion. Repository status is not applicable when the criterion
    has no repository evidence locator. Aggregate PASS requires PASS from each
    applicable assessment: both repository and external where both are
    expected, or only external for external-only rows. Rows without a
    repository locator report repository status as not applicable (`None`),
    and that non-applicable assessment does not block an external-only row.
    Repository locators identify code or synthetic
    test evidence only; they do not satisfy deployed proof expectations.
    Synthetic fixtures cannot satisfy actual export verification.
    This pure evaluator does not dereference or validate external evidence. It
    never authorizes personal-data processing or a pilot. SLO targets are not
    inputs and are not treated as measured outcomes here.
    """
    if not isinstance(evidence, Mapping):
        raise TypeError("M3_EVIDENCE_MAPPING_REQUIRED")

    results: list[CriterionResult] = []
    for criterion in REQUIRED_M3_CRITERIA:
        name = criterion.key
        item = evidence.get(name)
        if not isinstance(item, CriterionEvidence):
            repository_status = (
                GateStatus.PENDING if criterion.repository_evidence else None
            )
            results.append(
                CriterionResult(
                    name=name,
                    evidence_expectation=criterion.evidence_expectation,
                    status=GateStatus.PENDING,
                    repository_status=repository_status,
                    repository_evidence_reference=None,
                    repository_reviewer_role=None,
                    repository_reviewed_on=None,
                    repository_evidence=criterion.repository_evidence,
                    external_evidence_expectation=criterion.external_evidence_expectation,
                    external_status=GateStatus.PENDING,
                    external_evidence_reference=None,
                    external_reviewer_role=None,
                    external_reviewed_on=None,
                )
            )
            continue

        repository_status, repository_reference, repository_reviewer, repository_date = (
            _reviewed_status(
                item.repository_status,
                item.repository_evidence_reference,
                item.repository_reviewer_role,
                item.repository_reviewed_on,
            )
        )
        if not criterion.repository_evidence:
            repository_status = None
            repository_reference = None
            repository_reviewer = None
            repository_date = None

        external_status, external_reference, external_reviewer, external_date = (
            _reviewed_status(
                item.external_status,
                item.external_evidence_reference,
                item.external_reviewer_role,
                item.external_reviewed_on,
            )
        )
        if criterion.external_evidence_expectation is None:
            external_status = GateStatus.PENDING
            external_reference = None
            external_reviewer = None
            external_date = None

        required_statuses: list[GateStatus] = []
        if criterion.repository_evidence:
            required_statuses.append(repository_status)
        if criterion.external_evidence_expectation is not None:
            required_statuses.append(external_status)
        if GateStatus.FAIL in required_statuses:
            status = GateStatus.FAIL
        elif required_statuses and all(
            required == GateStatus.PASS for required in required_statuses
        ):
            status = GateStatus.PASS
        else:
            status = GateStatus.PENDING

        results.append(
            CriterionResult(
                name,
                criterion.evidence_expectation,
                status,
                repository_status,
                repository_reference,
                repository_reviewer,
                repository_date,
                criterion.repository_evidence,
                criterion.external_evidence_expectation,
                external_status,
                external_reference,
                external_reviewer,
                external_date,
            )
        )

    complete = all(result.status == GateStatus.PASS for result in results)
    return M3ExitGateReport(tuple(results), complete)


def _reviewed_status(
    status: GateStatus | None,
    reference: str | None,
    reviewer_role: str | None,
    reviewed_on: str | None,
) -> tuple[GateStatus, str | None, str | None, str | None]:
    if status in (None, GateStatus.PENDING):
        return GateStatus.PENDING, None, None, None

    clean_reference = reference.strip() if isinstance(reference, str) else ""
    clean_reviewer = reviewer_role.strip() if isinstance(reviewer_role, str) else ""
    valid_date = isinstance(reviewed_on, str) and _is_iso_date(reviewed_on)
    if status not in (GateStatus.PASS, GateStatus.FAIL) or not (
        clean_reference and clean_reviewer and valid_date
    ):
        return GateStatus.PENDING, None, None, None
    return status, clean_reference, clean_reviewer, reviewed_on


def _is_iso_date(value: str) -> bool:
    try:
        return date.fromisoformat(value).isoformat() == value
    except ValueError:
        return False
