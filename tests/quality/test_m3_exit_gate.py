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

        empty_report = evaluate_m3_exit_gate({})
        self.assertFalse(empty_report.m3_exit_complete)
        self.assertEqual(
            tuple(item.status for item in empty_report.criteria),
            (GateStatus.PENDING,) * len(REQUIRED_M3_CRITERIA),
        )

        synthetic_evidence = {
            "synthetic_timestamp_provenance_and_unknowns": CriterionEvidence(
                GateStatus.PASS,
                "synthetic-evidence://timestamp-fixture",
                reviewer_role="synthetic_fixture_reviewer",
                reviewed_on="2026-11-25",
            ),
            "synthetic_adapter_role_locator_and_order": CriterionEvidence(
                GateStatus.PASS,
                "synthetic-evidence://adapter-fixture",
                reviewer_role=" ",
                reviewed_on="not-a-date",
            ),
            "upload_bounds_and_preflight_safety": CriterionEvidence(
                GateStatus.FAIL,
                "synthetic-evidence://unsafe-archive-case",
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
        self.assertEqual(timestamp_row.reviewer_role, "synthetic_fixture_reviewer")
        self.assertEqual(timestamp_row.reviewed_on, "2026-11-25")
        adapter_row = next(
            row
            for row in incomplete_report.criteria
            if row.name == "synthetic_adapter_role_locator_and_order"
        )
        self.assertIsNone(adapter_row.reviewer_role)
        self.assertIsNone(adapter_row.reviewed_on)
        self.assertFalse(incomplete_report.personal_data_processing_authorized)
        self.assertFalse(incomplete_report.pilot_authorized)

    def test_external_rows_need_a_separately_reviewed_external_reference(self) -> None:
        criterion = next(
            item for item in REQUIRED_M3_CRITERIA if item.key == "provider_copy_purge"
        )
        evidence = {
            criterion.key: CriterionEvidence(
                GateStatus.PASS,
                "tests/quality/test_harness.py",
                reviewer_role="reviewer",
                reviewed_on="2026-11-25",
            )
        }
        report = evaluate_m3_exit_gate(evidence)
        row = next(item for item in report.criteria if item.name == criterion.key)
        self.assertEqual(row.status, GateStatus.PENDING)
        self.assertEqual(row.repository_evidence, ())
        self.assertIsNone(row.external_evidence_reference)

        evidence[criterion.key] = CriterionEvidence(
            GateStatus.PASS,
            "provider-purge-review.md",
            reviewer_role="privacy_reviewer",
            reviewed_on="2026-11-25",
            external_evidence_reference="evidence://provider/purge-receipt-001",
        )
        # The evaluator records a caller-reviewed reference; it does not dereference it.
        row = next(
            item
            for item in evaluate_m3_exit_gate(evidence).criteria
            if item.name == criterion.key
        )
        self.assertEqual(row.status, GateStatus.PASS)
        self.assertEqual(row.external_evidence_reference, "evidence://provider/purge-receipt-001")


if __name__ == "__main__":
    unittest.main()
