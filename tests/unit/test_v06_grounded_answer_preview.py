"""Checks for the local synthetic v0.6 preview data generator."""

from __future__ import annotations

import unittest

from scripts.v06.build_grounded_answer_preview_data import (
    OUTPUT_PATH,
    build_preview_data,
    render_preview_javascript,
)


class GroundedAnswerPreviewDataTests(unittest.TestCase):
    def test_adapter_candidate_and_miss_are_not_semantic_answers(self) -> None:
        data = build_preview_data()
        candidate = data["candidate_envelope"]
        miss = data["miss_envelope"]

        self.assertEqual(candidate["status"], "candidate_evidence")
        self.assertEqual(candidate["semantic_support"], "NOT_EVALUATED")
        self.assertFalse(candidate["final_answer_produced"])
        self.assertEqual(len(candidate["candidates"]), 1)
        self.assertEqual(candidate["candidates"][0]["source_time"], None)
        self.assertEqual(candidate["candidates"][0]["source_time_status"], "unknown")
        self.assertEqual(candidate["candidates"][0]["exact_text"], data["exact_phrase"])
        self.assertEqual(miss["status"], "abstained")
        self.assertEqual(miss["abstention_reason"], "NO_EXACT_HIT")
        self.assertEqual(miss["candidates"], [])
        self.assertEqual(miss["semantic_support"], "NOT_EVALUATED")

    def test_fixture_and_index_provenance_are_labeled_unverified(self) -> None:
        data = build_preview_data()
        self.assertEqual(data["source_origin"]["fixture_status"], "synthetic_only")
        self.assertEqual(data["source_origin"]["source_time_status"], "unknown")
        self.assertEqual(data["source_origin"]["provenance_status"], "NOT_INDEPENDENTLY_VERIFIED")
        self.assertEqual(data["index_origin"]["preparation_status"], "PREPARATION_ONLY")
        self.assertFalse(data["index_origin"]["runnable"])
        self.assertEqual(data["index_origin"]["provenance_status"], "NOT_INDEPENDENTLY_VERIFIED")

    def test_candidate_locators_match_fixture_derived_expectations(self) -> None:
        data = build_preview_data()
        expected = data["source_origin"]["locator_expectations"]
        candidate = data["candidate_envelope"]["candidates"][0]

        self.assertEqual(
            expected,
            {
                "corpus_record_id": candidate["corpus_record_id"],
                "source_record_id": candidate["source_record_id"],
                "conversation_group_id": candidate["conversation_group_id"],
                "message_id": candidate["message_id"],
                "content_part_id": candidate["content_part_id"],
                "message_ordinal": candidate["message_ordinal"],
            },
        )

    def test_checked_in_javascript_matches_deterministic_generation(self) -> None:
        self.assertEqual(OUTPUT_PATH.read_text(encoding="utf-8"), render_preview_javascript(build_preview_data()))


if __name__ == "__main__":
    unittest.main()
