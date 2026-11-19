from __future__ import annotations

import hashlib
import json
import re
import unittest
from pathlib import Path

from jsonschema import Draft202012Validator, FormatChecker, ValidationError

ROOT = Path(__file__).resolve().parents[2]
SCHEMA = json.loads((ROOT / "contracts/schemas/eidos-contracts-v1.schema.json").read_text(encoding="utf-8"))
FIXTURE = json.loads((ROOT / "evals/fixtures/vertical-slice-synthetic-v1.json").read_text(encoding="utf-8"))
UUID_V7 = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-7[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$")


class ContractV1Tests(unittest.TestCase):
    def setUp(self) -> None:
        self.records = FIXTURE["expected_records"]
        self.validator = Draft202012Validator(SCHEMA, format_checker=FormatChecker())

    def test_schema_and_all_golden_entities_validate(self) -> None:
        Draft202012Validator.check_schema(SCHEMA)
        entities = [
            self.records["source_import"],
            *self.records["messages"],
            self.records["extraction_run"],
            *self.records["observation_candidates"],
            *self.records["evidence_spans"],
            *self.records["user_annotations"],
        ]
        for entity in entities:
            self.validator.validate(entity)

    def test_raw_source_hash_matches_exact_file_bytes(self) -> None:
        source_path = ROOT / "evals/fixtures" / FIXTURE["source_file"]
        expected = "sha256:raw-v1:" + hashlib.sha256(source_path.read_bytes()).hexdigest()
        self.assertEqual(self.records["source_import"]["source_content_hash"], expected)

    def test_message_digests_match_jcs_subset_for_fixture_payloads(self) -> None:
        source_path = ROOT / "evals/fixtures" / FIXTURE["source_file"]
        source = json.loads(source_path.read_text(encoding="utf-8"))
        for source_message, message in zip(source["messages"], self.records["messages"], strict=True):
            payload = {
                "original_role": source_message["role"],
                "sequence": source_message["sequence"],
                "content_parts": [{key: value for key, value in part.items() if key != "content_part_id"} for part in source_message["content_parts"]],
            }
            canonical_bytes = json.dumps(
                payload,
                ensure_ascii=False,
                sort_keys=True,
                separators=(",", ":"),
                allow_nan=False,
            ).encode("utf-8")
            expected = "sha256:jcs-rfc8785-message-v1:" + hashlib.sha256(canonical_bytes).hexdigest()
            self.assertEqual(message["content_digest"], expected)

    def test_all_internal_entity_ids_are_uuidv7(self) -> None:
        fields = {
            "source_import": ["source_import_id", "consent_record_id"],
            "messages": ["message_id"],
            "extraction_run": ["extraction_run_id"],
            "observation_candidates": ["observation_candidate_id"],
            "evidence_spans": ["evidence_span_id"],
            "user_annotations": ["user_annotation_id"],
        }
        for group, names in fields.items():
            records = [self.records[group]] if isinstance(self.records[group], dict) else self.records[group]
            for record in records:
                for name in names:
                    self.assertRegex(record[name], UUID_V7)

    def test_missing_source_message_id_has_import_scoped_locator(self) -> None:
        message = self.records["messages"][1]
        self.assertIsNone(message["source_message_id"])
        self.assertEqual(message["source_record_locator"]["conversation_id"], message["conversation_id"])
        self.assertEqual(message["source_record_locator"]["record_index"], 1)

    def test_dimensions_split_emotion_and_intention_into_separate_candidates(self) -> None:
        candidates = self.records["observation_candidates"]
        self.assertEqual([item["dimension_id"] for item in candidates], ["emotional_responses", "goals_aspirations"])
        self.assertTrue(all(item["dimension_registry_version"] == "1" for item in candidates))

    def test_unverified_consent_cannot_authorize_completed_import(self) -> None:
        source_import = dict(self.records["source_import"])
        source_import["consent_status"] = "revoked"
        with self.assertRaises(ValidationError):
            self.validator.validate(source_import)

    def test_evidence_is_clause_specific_and_only_uses_user_message(self) -> None:
        messages = self.records["messages"]
        spans = self.records["evidence_spans"]
        self.assertTrue(all(messages[0]["role"] == "user" and span["message_id"] == messages[0]["message_id"] for span in spans))
        content = messages[0]["content_parts"][0]["text"]
        slices = [content[span["start_offset"]:span["end_offset"]] for span in spans]
        self.assertEqual(slices, ["After my morning walk, I felt energized", "morning walk", "want to do it again tomorrow"])


if __name__ == "__main__":
    unittest.main()
