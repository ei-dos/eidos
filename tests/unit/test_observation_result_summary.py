from __future__ import annotations

import json
from pathlib import Path
import unittest

from eidos.ingestion.synthetic import parse_synthetic_input
from eidos.observations.fixture_extractor import DeterministicFixtureGenerator
from eidos.observations.result_summary import summarize_observation_result


ROOT = Path(__file__).resolve().parents[2]
FIXTURE_PATH = ROOT / "evals/fixtures/vertical-slice-synthetic-v1.json"


def synthetic_result():
    fixture = json.loads(FIXTURE_PATH.read_text(encoding="utf-8"))
    source_bytes = (FIXTURE_PATH.parent / fixture["source_file"]).read_bytes()
    source_import, messages = parse_synthetic_input(
        json.loads(source_bytes),
        fixture["import_context"],
        source_bytes,
        fixture["parser"],
        fixture["synthetic_id_plan"],
    )
    _, candidates, spans, holds = DeterministicFixtureGenerator().generate(
        source_import, messages, fixture
    )
    return candidates, spans, holds


class ObservationResultSummaryTests(unittest.TestCase):
    def test_unverified_synthetic_candidates_are_summarized_as_held(self):
        candidates, spans, holds = synthetic_result()

        summary = summarize_observation_result(candidates, spans, holds)

        self.assertEqual(summary.status, "held")
        self.assertEqual((summary.candidate_count, summary.reviewable_count, summary.held_count), (2, 0, 2))
        self.assertEqual(
            summary.hold_reason_counts,
            (("EVIDENCE_ATTRIBUTION_UNVERIFIED_OR_INSUFFICIENT", 2),),
        )
        rendered = repr(summary)
        self.assertNotIn(candidates[0]["claim"], rendered)
        self.assertNotIn(candidates[0]["observation_candidate_id"], rendered)
        self.assertNotIn(spans[0]["message_id"], rendered)

    def test_summary_requires_all_evidence_valid_for_reviewability(self):
        candidates = [
            {"observation_candidate_id": "a", "candidate_status": "evidence_validated", "displayable": True},
            {"observation_candidate_id": "b", "candidate_status": "quarantined", "displayable": False},
        ]
        spans = [
            {
                "observation_candidate_id": "a",
                "validation_status": "valid",
                "attribution_status": "direct_evidence",
                "label_verification": "verified",
            },
            {"observation_candidate_id": "b", "validation_status": "valid"},
            {"observation_candidate_id": "b", "validation_status": "invalid"},
        ]
        summary = summarize_observation_result(
            candidates, spans, [{"reason": "raw sensitive diagnostic"}]
        )

        self.assertEqual(summary.status, "partial")
        self.assertEqual((summary.reviewable_count, summary.held_count), (1, 1))
        self.assertEqual(summary.hold_reason_counts, (("INSUFFICIENT_VALID_EVIDENCE", 1),))

        spans[0]["label_verification"] = "unverified"
        summary = summarize_observation_result(candidates[:1], spans[:1])
        self.assertEqual(summary.status, "held")

    def test_empty_result_is_explicit(self):
        self.assertEqual(summarize_observation_result([], []).status, "empty")
        abstained = summarize_observation_result(
            [], [], [{"reason": "NO_DETERMINISTIC_RULE_MATCH"}]
        )
        self.assertEqual(abstained.status, "abstained")


if __name__ == "__main__":
    unittest.main()
