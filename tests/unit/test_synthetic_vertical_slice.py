from __future__ import annotations

import json
import unittest
from copy import deepcopy
from pathlib import Path

from jsonschema import Draft202012Validator

from eidos.observations.evidence import validate_evidence_span
from eidos.ingestion.synthetic import ImportFormatError, parse_synthetic_input
from eidos.worker.synthetic_pipeline import SyntheticReplayCache, process_synthetic_fixture

ROOT = Path(__file__).resolve().parents[2]
SCHEMA = json.loads((ROOT / "contracts/schemas/eidos-contracts-v1.schema.json").read_text(encoding="utf-8"))
FIXTURE = json.loads((ROOT / "evals/fixtures/vertical-slice-synthetic-v1.json").read_text(encoding="utf-8"))


class SyntheticVerticalSliceTests(unittest.TestCase):
    def setUp(self) -> None:
        self.result = process_synthetic_fixture(deepcopy(FIXTURE))

    def test_pipeline_matches_v1_golden_records(self) -> None:
        expected = {
            "source_import": FIXTURE["source_import"],
            "messages": FIXTURE["messages"],
            "extraction_run": FIXTURE["extraction_run"],
            "observation_candidates": FIXTURE["expected_observation_candidates"],
            "evidence_spans": FIXTURE["expected_evidence_spans"],
            "user_annotations": FIXTURE["expected_user_annotations"],
        }
        self.assertEqual(self.result, expected)

    def test_every_output_record_validates_against_contract(self) -> None:
        validator = Draft202012Validator(SCHEMA)
        records = [
            self.result["source_import"],
            *self.result["messages"],
            self.result["extraction_run"],
            *self.result["observation_candidates"],
            *self.result["evidence_spans"],
            *self.result["user_annotations"],
        ]
        for record in records:
            validator.validate(record)

    def test_assistant_message_is_never_direct_evidence(self) -> None:
        message = self.result["messages"][1]
        candidate = self.result["observation_candidates"][0]
        span = {
            **self.result["evidence_spans"][0],
            "message_id": message["message_id"],
            "content_part_id": message["content_parts"][0]["content_part_id"],
        }
        invalid = validate_evidence_span(span, candidate, self.result["messages"])
        self.assertEqual(invalid["validation_status"], "invalid")

    def test_unicode_code_point_offsets_select_one_emoji(self) -> None:
        candidate = deepcopy(self.result["observation_candidates"][0])
        messages = deepcopy(self.result["messages"])
        messages[0]["content_parts"][0]["text"] = "A🙂B"
        span = {
            **self.result["evidence_spans"][0],
            "message_id": messages[0]["message_id"],
            "content_part_id": messages[0]["content_parts"][0]["content_part_id"],
            "start_offset": 1,
            "end_offset": 2,
        }
        valid = validate_evidence_span(span, candidate, messages)
        self.assertEqual(valid["validation_status"], "valid")
        self.assertEqual(messages[0]["content_parts"][0]["text"][1:2], "🙂")

    def test_unknown_role_is_preserved_without_becoming_user(self) -> None:
        source = deepcopy(FIXTURE["source_input"])
        source["messages"][0]["role"] = "custom_agent"
        _, messages = parse_synthetic_input(source)
        self.assertEqual(messages[0]["role"], "unknown")
        self.assertEqual(messages[0]["original_role"], "custom_agent")

    def test_duplicate_source_message_id_is_rejected(self) -> None:
        source = deepcopy(FIXTURE["source_input"])
        source["messages"][1]["source_message_id"] = source["messages"][0]["source_message_id"]
        with self.assertRaisesRegex(ImportFormatError, "DUPLICATE_SOURCE_MESSAGE_ID"):
            parse_synthetic_input(source)

    def test_replay_returns_same_result_and_rejects_key_reuse(self) -> None:
        cache = SyntheticReplayCache()
        first = cache.execute(deepcopy(FIXTURE))
        second = cache.execute(deepcopy(FIXTURE))
        self.assertEqual(first, second)
        self.assertIsNot(first, second)

        conflicting = deepcopy(FIXTURE)
        conflicting["source_input"]["messages"][0]["content_parts"][0]["text"] = "Different synthetic input."
        with self.assertRaisesRegex(ValueError, "IDEMPOTENCY_KEY_REUSED_WITH_DIFFERENT_INPUT"):
            cache.execute(conflicting)

    def test_new_extractor_version_creates_a_separate_run(self) -> None:
        cache = SyntheticReplayCache()
        first = cache.execute(deepcopy(FIXTURE))
        changed = deepcopy(FIXTURE)
        changed["run_config"]["extractor_version"] = "0.2.0"
        changed["run_config"]["extraction_run_id"] = "run_synthetic_002"
        changed["run_config"]["idempotency_key"] = "fixture-extractor-v2:si_synthetic_001"
        changed["run_config"]["candidate_ids"] = ["oc_synthetic_002"]
        changed["run_config"]["evidence_span_ids"] = ["ev_synthetic_002"]
        second = cache.execute(changed)
        self.assertNotEqual(first["extraction_run"]["extraction_run_id"], second["extraction_run"]["extraction_run_id"])
        self.assertNotEqual(first["observation_candidates"][0]["observation_candidate_id"], second["observation_candidates"][0]["observation_candidate_id"])

    def test_annotation_is_separate_and_append_only(self) -> None:
        candidate = self.result["observation_candidates"][0]
        original_claim = candidate["claim"]
        first_annotation = self.result["user_annotations"][0]
        second_input = {
            "user_annotation_id": "ua_synthetic_002",
            "action": "accept",
            "edited_claim": None,
            "interpretation": "Reviewed again in the synthetic fixture.",
            "recorded_at": "2026-01-10T10:06:00Z",
        }
        from eidos.worker.synthetic_pipeline import append_annotation

        second_annotation = append_annotation(candidate, second_input, [first_annotation])
        self.assertEqual(second_annotation["revision"], 2)
        self.assertEqual(second_annotation["supersedes_annotation_id"], first_annotation["user_annotation_id"])
        self.assertEqual(candidate["claim"], original_claim)
        self.assertEqual(first_annotation["action"], "hold")


if __name__ == "__main__":
    unittest.main()
