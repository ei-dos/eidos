from __future__ import annotations

import unittest

from eidos.ops.readiness import (
    MANDATORY_PILOT_GATES,
    GateEvidence,
    GateStatus,
    evaluate_pilot_readiness,
)


def passed_gates() -> dict[str, GateEvidence]:
    return {
        name: GateEvidence(GateStatus.PASSED, f"synthetic-evidence://{name}")
        for name in MANDATORY_PILOT_GATES
    }


class PilotReadinessTests(unittest.TestCase):
    def test_all_mandatory_synthetic_evidence_passes(self) -> None:
        result = evaluate_pilot_readiness(passed_gates())
        self.assertTrue(result.pilot_ready)
        self.assertEqual(result.pending_gates, ())
        self.assertEqual(result.failed_gates, ())
        self.assertEqual(result.missing_evidence_gates, ())

    def test_pending_or_evidence_free_gate_blocks_readiness(self) -> None:
        gates = passed_gates()
        gates["restore_drill"] = GateEvidence(GateStatus.PENDING, "synthetic-evidence://restore")
        gates["explicit_pilot_consent"] = GateEvidence(GateStatus.PASSED, " ")
        result = evaluate_pilot_readiness(gates)
        self.assertFalse(result.pilot_ready)
        self.assertEqual(result.pending_gates, ("restore_drill",))
        self.assertEqual(result.missing_evidence_gates, ("explicit_pilot_consent",))

    def test_missing_and_failed_mandatory_gate_block_readiness(self) -> None:
        gates = passed_gates()
        del gates["incident_response"]
        gates["deletion_propagation"] = GateEvidence(GateStatus.FAILED, "synthetic-evidence://delete")
        result = evaluate_pilot_readiness(gates)
        self.assertFalse(result.pilot_ready)
        self.assertEqual(result.pending_gates, ("incident_response",))
        self.assertEqual(result.failed_gates, ("deletion_propagation",))
        self.assertEqual(result.missing_evidence_gates, ("incident_response",))


if __name__ == "__main__":
    unittest.main()
