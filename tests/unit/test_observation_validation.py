from __future__ import annotations

import json
from copy import deepcopy
from pathlib import Path
import unittest

from eidos.ingestion.synthetic import parse_synthetic_input
from eidos.observations.evidence import validate_evidence_span
from eidos.observations.fixture_extractor import DeterministicFixtureGenerator

ROOT = Path(__file__).resolve().parents[2]
FIXTURE_PATH = ROOT / "evals/fixtures/vertical-slice-synthetic-v1.json"


def parsed_fixture():
    fixture = json.loads(FIXTURE_PATH.read_text(encoding="utf-8"))
    source_bytes = (FIXTURE_PATH.parent / fixture["source_file"]).read_bytes()
    source_import, messages = parse_synthetic_input(
        json.loads(source_bytes),
        fixture["import_context"],
        source_bytes,
        fixture["parser"],
        fixture["synthetic_id_plan"],
    )
    return fixture, source_import, messages


def evidence_pair(message, start: int, end: int):
    candidate = {
        "observation_candidate_id": "candidate-test",
        "user_id": message["user_id"],
        "source_import_id": message["source_import_id"],
    }
    span = {
        "observation_candidate_id": candidate["observation_candidate_id"],
        "user_id": message["user_id"],
        "source_import_id": message["source_import_id"],
        "message_id": message["message_id"],
        "content_part_id": message["content_parts"][0]["content_part_id"],
        "start_offset": start,
        "end_offset": end,
        "offset_unit": "unicode_code_point",
        "validation_status": "pending",
    }
    return candidate, span


class ObservationValidationTests(unittest.TestCase):
    def test_unicode_code_point_offsets_validate_at_exact_text_bounds(self):
        _, _, messages = parsed_fixture()
        message = deepcopy(messages[0])
        message["content_parts"][0]["text"] = "🙂é walk"
        candidate, span = evidence_pair(message, 0, 2)

        validated = validate_evidence_span(span, candidate, [message])
        self.assertEqual(validated["validation_status"], "valid")
        self.assertEqual(message["content_parts"][0]["text"][span["start_offset"]:span["end_offset"]], "🙂é")

        span["end_offset"] = 8
        self.assertEqual(validate_evidence_span(span, candidate, [message])["validation_status"], "invalid")

    def test_duplicate_message_and_content_part_references_are_invalid(self):
        _, _, messages = parsed_fixture()
        message = deepcopy(messages[0])
        candidate, span = evidence_pair(message, 0, 5)

        self.assertEqual(validate_evidence_span(span, candidate, [message, deepcopy(message)])["validation_status"], "invalid")

        message["content_parts"].append(deepcopy(message["content_parts"][0]))
        self.assertEqual(validate_evidence_span(span, candidate, [message])["validation_status"], "invalid")

    def test_non_user_message_cannot_support_evidence(self):
        _, _, messages = parsed_fixture()
        assistant = deepcopy(messages[1])
        candidate, span = evidence_pair(assistant, 0, 4)
        self.assertEqual(validate_evidence_span(span, candidate, [assistant])["validation_status"], "invalid")

    def test_id_plan_exhaustion_raises_stable_value_error(self):
        fixture, source_import, messages = parsed_fixture()
        second_user = deepcopy(messages[0])
        second_user["message_id"] = "synthetic-extra-message"
        second_user["content_parts"][0]["content_part_id"] = "synthetic-extra-part"

        with self.assertRaisesRegex(ValueError, "^SYNTHETIC_ID_PLAN_EXHAUSTED$"):
            DeterministicFixtureGenerator().generate(source_import, [messages[0], second_user], fixture)

    def test_nonmatching_user_text_abstains_deterministically(self):
        fixture, source_import, messages = parsed_fixture()
        user_message = deepcopy(messages[0])
        user_message["content_parts"][0]["text"] = "Maybe I liked something."
        generator = DeterministicFixtureGenerator()

        first = generator.generate(source_import, [user_message], fixture)
        second = generator.generate(source_import, [user_message], fixture)
        self.assertEqual(first, second)
        _, candidates, spans, holds = first
        self.assertEqual(candidates, [])
        self.assertEqual(spans, [])
        self.assertEqual(holds, [{"message_id": user_message["message_id"], "reason": "NO_DETERMINISTIC_RULE_MATCH"}])


if __name__ == "__main__":
    unittest.main()
