from __future__ import annotations

import unittest

from eidos.quality.m3_exit_gate import (
    REQUIRED_M3_CRITERIA,
    CriterionEvidence,
    GateStatus,
    evaluate_m3_exit_gate,
)


class M3ExitGateTests(unittest.TestCase):
    def test_rows_require_review_metadata_and_external_proof_stays_pending(self) -> None:
        expected_keys = (
            "verified_upload_consent_scope",
            "authenticated_principal_tenant_binding",
            "upload_bounds_and_preflight_safety",
            "synthetic_adapter_role_locator_and_order",
            "synthetic_timestamp_provenance_and_unknowns",
            "actual_export_format_and_timestamp_verification",
            "import_request_idempotency",
            "changed_request_conflict_409",
            "import_cancellation_contract",
            "bounded_transient_retry_at_most_five",
            "checkpoint_resume_idempotency",
            "visible_partial_success_and_error_counts",
            "tenant_scoped_read_fence",
            "tenant_scoped_write_fence",
            "retention_expiry_fence",
            "deletion_read_job_provider_dispatch_fence",
            "all_store_and_derived_data_purge",
            "provider_copy_purge",
            "backup_purge_and_restore_non_resurrection",
            "content_free_logs_and_traces",
            "safe_error_content",
            "user_visible_processing_status_and_results",
        )
        self.assertEqual(tuple(item.key for item in REQUIRED_M3_CRITERIA), expected_keys)
        self.assertTrue(all(item.repository_evidence or item.external_evidence_expectation for item in REQUIRED_M3_CRITERIA))
        self.assertTrue(all(item.external_evidence_expectation for item in REQUIRED_M3_CRITERIA if item.key not in {
            "synthetic_adapter_role_locator_and_order",
            "synthetic_timestamp_provenance_and_unknowns",
        }))
        cancellation = next(
            item for item in REQUIRED_M3_CRITERIA if item.key == "import_cancellation_contract"
        )
        cancellation_evidence = "\n".join(cancellation.repository_evidence)
        for locator in (
            "test_cancel_import_is_tenant_scoped_idempotent_and_returns_safe_status",
            "test_cancel_import_maps_authentication_and_key_conflict_safely",
            "test_cancel_import_fences_queued_jobs_and_replays_idempotently",
            "test_cancel_import_fences_running_dispatch_and_commit",
            "test_cancel_import_preserves_terminal_states_and_hides_deletion_fences",
        ):
            self.assertIn(locator, cancellation_evidence)
        self.assertIn("Deployed", cancellation.external_evidence_expectation)

        empty_report = evaluate_m3_exit_gate({})
        self.assertFalse(empty_report.m3_exit_complete)
        self.assertEqual(
            tuple(item.status for item in empty_report.criteria),
            (GateStatus.PENDING,) * len(REQUIRED_M3_CRITERIA),
        )
        actual_export_row = next(
            item
            for item in empty_report.criteria
            if item.name == "actual_export_format_and_timestamp_verification"
        )
        self.assertIsNone(actual_export_row.repository_status)
        self.assertEqual(actual_export_row.external_status, GateStatus.PENDING)

        synthetic_evidence = {
            "synthetic_timestamp_provenance_and_unknowns": CriterionEvidence(
                repository_status=GateStatus.PASS,
                repository_evidence_reference="synthetic-evidence://timestamp-fixture",
                repository_reviewer_role="synthetic_fixture_reviewer",
                repository_reviewed_on="2026-11-25",
            ),
            "synthetic_adapter_role_locator_and_order": CriterionEvidence(
                repository_status=GateStatus.PASS,
                repository_evidence_reference="synthetic-evidence://adapter-fixture",
                repository_reviewer_role=" ",
                repository_reviewed_on="not-a-date",
            ),
            "upload_bounds_and_preflight_safety": CriterionEvidence(
                repository_status=GateStatus.FAIL,
                repository_evidence_reference="synthetic-evidence://unsafe-archive-case",
                repository_reviewer_role="fixture_reviewer",
                repository_reviewed_on="2026-11-25",
            ),
        }
        incomplete_report = evaluate_m3_exit_gate(synthetic_evidence)
        self.assertFalse(incomplete_report.m3_exit_complete)
        statuses = {item.name: item.status for item in incomplete_report.criteria}
        self.assertEqual(
            statuses["actual_export_format_and_timestamp_verification"],
            GateStatus.PENDING,
        )
        self.assertEqual(statuses["verified_upload_consent_scope"], GateStatus.PENDING)
        self.assertEqual(statuses["authenticated_principal_tenant_binding"], GateStatus.PENDING)
        self.assertEqual(statuses["upload_bounds_and_preflight_safety"], GateStatus.FAIL)
        self.assertEqual(
            statuses["synthetic_adapter_role_locator_and_order"],
            GateStatus.PENDING,
        )
        self.assertEqual(
            statuses["synthetic_timestamp_provenance_and_unknowns"],
            GateStatus.PASS,
        )
        self.assertTrue(
            all(
                status == GateStatus.PENDING
                for key, status in statuses.items()
                if key not in {
                    "upload_bounds_and_preflight_safety",
                    "synthetic_adapter_role_locator_and_order",
                    "synthetic_timestamp_provenance_and_unknowns",
                }
            )
        )
        timestamp_row = next(
            row
            for row in incomplete_report.criteria
            if row.name == "synthetic_timestamp_provenance_and_unknowns"
        )
        self.assertEqual(timestamp_row.repository_reviewer_role, "synthetic_fixture_reviewer")
        self.assertEqual(timestamp_row.repository_reviewed_on, "2026-11-25")
        adapter_row = next(
            row
            for row in incomplete_report.criteria
            if row.name == "synthetic_adapter_role_locator_and_order"
        )
        self.assertEqual(adapter_row.repository_status, GateStatus.PENDING)
        self.assertIsNone(adapter_row.repository_reviewer_role)
        self.assertIsNone(adapter_row.repository_reviewed_on)
        self.assertFalse(incomplete_report.personal_data_processing_authorized)
        self.assertFalse(incomplete_report.pilot_authorized)

    def test_repository_pass_with_external_pending_keeps_row_pending(self) -> None:
        key = "import_request_idempotency"
        report = evaluate_m3_exit_gate({
            key: CriterionEvidence(
                repository_status=GateStatus.PASS,
                repository_evidence_reference="tests/storage/test_postgres_storage.py",
                repository_reviewer_role="storage_reviewer",
                repository_reviewed_on="2026-11-25",
            )
        })
        row = next(item for item in report.criteria if item.name == key)
        self.assertEqual(row.repository_status, GateStatus.PASS)
        self.assertEqual(row.external_status, GateStatus.PENDING)
        self.assertEqual(row.status, GateStatus.PENDING)
        self.assertFalse(report.m3_exit_complete)
        self.assertFalse(report.personal_data_processing_authorized)
        self.assertFalse(report.pilot_authorized)

    def test_repository_pass_requires_its_own_reference(self) -> None:
        key = "import_request_idempotency"
        row = next(
            item
            for item in evaluate_m3_exit_gate({
                key: CriterionEvidence(
                    repository_status=GateStatus.PASS,
                    repository_reviewer_role="storage_reviewer",
                    repository_reviewed_on="2026-11-25",
                    external_status=GateStatus.PASS,
                    external_evidence_reference="evidence://service/replay-test",
                    external_reviewer_role="operations_reviewer",
                    external_reviewed_on="2026-11-25",
                )
            }).criteria
            if item.name == key
        )
        self.assertEqual(row.repository_status, GateStatus.PENDING)
        self.assertEqual(row.external_status, GateStatus.PASS)
        self.assertEqual(row.status, GateStatus.PENDING)
        self.assertIsNone(row.repository_evidence_reference)

    def test_external_pass_requires_its_own_reference(self) -> None:
        key = "import_request_idempotency"
        row = next(
            item
            for item in evaluate_m3_exit_gate({
                key: CriterionEvidence(
                    repository_status=GateStatus.PASS,
                    repository_evidence_reference="tests/storage/test_postgres_storage.py",
                    repository_reviewer_role="storage_reviewer",
                    repository_reviewed_on="2026-11-25",
                    external_status=GateStatus.PASS,
                    external_reviewer_role="operations_reviewer",
                    external_reviewed_on="2026-11-25",
                )
            }).criteria
            if item.name == key
        )
        self.assertEqual(row.repository_status, GateStatus.PASS)
        self.assertEqual(row.external_status, GateStatus.PENDING)
        self.assertEqual(row.status, GateStatus.PENDING)

    def test_both_assessments_must_pass_only_when_external_evidence_applies(self) -> None:
        complete_repository = dict(
            repository_status=GateStatus.PASS,
            repository_evidence_reference="tests/storage/test_postgres_storage.py",
            repository_reviewer_role="reviewer",
            repository_reviewed_on="2026-11-25",
        )
        complete_external = dict(
            external_status=GateStatus.PASS,
            external_evidence_reference="evidence://service/replay-test",
            external_reviewer_role="operations_reviewer",
            external_reviewed_on="2026-11-25",
        )
        report = evaluate_m3_exit_gate({
            "import_request_idempotency": CriterionEvidence(
                **complete_repository, **complete_external
            ),
            "synthetic_timestamp_provenance_and_unknowns": CriterionEvidence(
                **complete_repository,
                **complete_external,
            ),
            "actual_export_format_and_timestamp_verification": CriterionEvidence(
                **complete_external,
            ),
            "provider_copy_purge": CriterionEvidence(
                **complete_repository,
                external_status=GateStatus.PENDING,
            ),
        })
        rows = {item.name: item for item in report.criteria}
        self.assertEqual(rows["import_request_idempotency"].status, GateStatus.PASS)
        self.assertEqual(rows["synthetic_timestamp_provenance_and_unknowns"].status, GateStatus.PASS)
        self.assertEqual(
            rows["synthetic_timestamp_provenance_and_unknowns"].external_status,
            GateStatus.PENDING,
        )
        self.assertEqual(
            rows["actual_export_format_and_timestamp_verification"].repository_status,
            None,
        )
        self.assertEqual(
            rows["actual_export_format_and_timestamp_verification"].external_status,
            GateStatus.PASS,
        )
        self.assertEqual(
            rows["actual_export_format_and_timestamp_verification"].status,
            GateStatus.PASS,
        )
        self.assertIsNone(rows["provider_copy_purge"].repository_status)
        self.assertEqual(rows["provider_copy_purge"].external_status, GateStatus.PENDING)
        self.assertEqual(rows["provider_copy_purge"].status, GateStatus.PENDING)
        self.assertFalse(report.m3_exit_complete)

    def test_external_only_row_needs_valid_reviewed_external_receipt(self) -> None:
        key = "actual_export_format_and_timestamp_verification"
        invalid_external_evidence = (
            {
                "external_status": GateStatus.PASS,
                "external_reviewer_role": "export_reviewer",
                "external_reviewed_on": "2026-11-25",
            },
            {
                "external_status": GateStatus.PASS,
                "external_evidence_reference": "evidence://export/metadata-audit",
                "external_reviewer_role": "export_reviewer",
                "external_reviewed_on": "not-a-date",
            },
        )
        for assessment in invalid_external_evidence:
            with self.subTest(assessment=assessment):
                report = evaluate_m3_exit_gate({
                    key: CriterionEvidence(**assessment),
                })
                row = next(item for item in report.criteria if item.name == key)
                self.assertIsNone(row.repository_status)
                self.assertEqual(row.external_status, GateStatus.PENDING)
                self.assertEqual(row.status, GateStatus.PENDING)
                self.assertFalse(report.m3_exit_complete)
                self.assertFalse(report.personal_data_processing_authorized)
                self.assertFalse(report.pilot_authorized)

    def test_non_pending_assessments_require_review_metadata(self) -> None:
        key = "import_request_idempotency"
        row = next(
            item
            for item in evaluate_m3_exit_gate({
                key: CriterionEvidence(
                    repository_status=GateStatus.FAIL,
                    repository_evidence_reference="tests/storage/test_postgres_storage.py",
                    repository_reviewer_role="storage_reviewer",
                    repository_reviewed_on="not-a-date",
                    external_status=GateStatus.FAIL,
                    external_evidence_reference="evidence://service/replay-test",
                    external_reviewer_role="operations_reviewer",
                    external_reviewed_on="not-a-date",
                )
            }).criteria
            if item.name == key
        )
        self.assertEqual(row.repository_status, GateStatus.PENDING)
        self.assertEqual(row.external_status, GateStatus.PENDING)
        self.assertEqual(row.status, GateStatus.PENDING)


if __name__ == "__main__":
    unittest.main()
