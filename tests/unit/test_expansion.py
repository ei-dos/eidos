from __future__ import annotations

import unittest

from eidos.ops.expansion import (
    ExpansionKind,
    ExpansionProposal,
    evaluate_expansion_proposal,
)
from eidos.ops.readiness import ReadinessResult


PASSED_M6 = ReadinessResult(True, (), (), ())
BLOCKED_M6 = ReadinessResult(False, ("explicit_pilot_consent",), (), ())


class ExpansionGateTests(unittest.TestCase):
    def test_source_proposal_requires_all_evidence_and_designs(self) -> None:
        proposal = ExpansionProposal(
            "proposal-1", ExpansionKind.SOURCE, "value://1", "ops://1", "metric://1", "pilot://1",
            "calendar_export", "consent://1", "deletion://1", "eval://1",
        )
        decision = evaluate_expansion_proposal(proposal, m6_readiness=PASSED_M6)
        self.assertTrue(decision.eligible_for_prioritization)
        self.assertEqual(decision.unmet_requirements, ())

    def test_source_proposal_reports_missing_data_lifecycle_designs(self) -> None:
        proposal = ExpansionProposal(
            "proposal-2", ExpansionKind.SOURCE, "value://1", "ops://1", "metric://1", "pilot://1",
            "calendar_export",
        )
        decision = evaluate_expansion_proposal(proposal, m6_readiness=PASSED_M6)
        self.assertFalse(decision.eligible_for_prioritization)
        self.assertEqual(
            decision.unmet_requirements,
            ("consent_design_evidence", "deletion_design_evidence", "evaluation_design_evidence"),
        )

    def test_unmeasured_need_and_incomplete_m6_block_proposal(self) -> None:
        proposal = ExpansionProposal("proposal-3", ExpansionKind.RETRIEVAL, "value://1", "ops://1", None, None)
        decision = evaluate_expansion_proposal(proposal, m6_readiness=BLOCKED_M6)
        self.assertFalse(decision.eligible_for_prioritization)
        self.assertEqual(decision.unmet_requirements, ("measured_need_evidence", "m6_pilot_evidence", "m6_readiness_gate"))

    def test_inconsistent_m6_result_does_not_open_gate(self) -> None:
        inconsistent = ReadinessResult(True, (), ("security_review",), ())
        proposal = ExpansionProposal("proposal-4", ExpansionKind.DIMENSION, "value://1", "ops://1", "metric://1", "pilot://1")
        decision = evaluate_expansion_proposal(proposal, m6_readiness=inconsistent)
        self.assertFalse(decision.eligible_for_prioritization)
        self.assertEqual(decision.unmet_requirements, ("m6_readiness_gate",))


if __name__ == "__main__":
    unittest.main()
