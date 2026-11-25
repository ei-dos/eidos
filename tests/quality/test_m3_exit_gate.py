from __future__ import annotations

import unittest

from eidos.quality.m3_exit_gate import (
    REQUIRED_M3_CRITERIA,
    CriterionEvidence,
    GateStatus,
    evaluate_m3_exit_gate,
)


class M3ExitGateTests(unittest.TestCase):
    def test_completion_requires_reviewed_evidence_for_every_mandatory_row(self) -> None:
        empty_report = evaluate_m3_exit_gate({})
        self.assertFalse(empty_report.m3_exit_complete)
        self.assertEqual(
            tuple(item.status for item in empty_report.criteria),
            (GateStatus.PENDING,) * len(REQUIRED_M3_CRITERIA),
        )

        synthetic_evidence = {
            name: CriterionEvidence(
                GateStatus.PASS,
                f"synthetic-evidence://{name}",
                reviewer_role="synthetic_reviewer",
                reviewed_on="2026-11-25",
            )
            for name in REQUIRED_M3_CRITERIA
        }
        synthetic_evidence["actual_export_adapter_timestamp_provenance"] = CriterionEvidence(
            GateStatus.PASS,
            "synthetic-evidence://missing-review-metadata",
            reviewer_role=" ",
            reviewed_on="not-a-date",
        )
        synthetic_evidence["content_free_logging"] = CriterionEvidence(
            GateStatus.FAIL, "synthetic-evidence://logging-failure"
        )
        incomplete_report = evaluate_m3_exit_gate(synthetic_evidence)
        self.assertFalse(incomplete_report.m3_exit_complete)
        self.assertEqual(
            tuple(item.status for item in incomplete_report.criteria),
            (
                GateStatus.PASS,
                GateStatus.PASS,
                GateStatus.PENDING,
                GateStatus.PASS,
                GateStatus.PASS,
                GateStatus.PASS,
                GateStatus.FAIL,
                GateStatus.PASS,
            ),
        )
        self.assertIsNone(incomplete_report.criteria[2].reviewer_role)
        self.assertIsNone(incomplete_report.criteria[2].reviewed_on)

        all_pass_report = evaluate_m3_exit_gate(
            {
                name: CriterionEvidence(
                    GateStatus.PASS,
                    f"synthetic-evidence://{name}",
                    reviewer_role="synthetic_reviewer",
                    reviewed_on="2026-11-25",
                )
                for name in REQUIRED_M3_CRITERIA
            }
        )
        self.assertTrue(all_pass_report.m3_exit_complete)
        self.assertFalse(all_pass_report.personal_data_processing_authorized)
        self.assertFalse(all_pass_report.pilot_authorized)


if __name__ == "__main__":
    unittest.main()
