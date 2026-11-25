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


def evidence_pair(message, start: int, end: int, source_import):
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
        "attribution": {
            "start_offset": 0,
            "end_offset": len(message["content_parts"][0]["text"]),
            "role": "user",
            "kind": "user_authored",
            "adoption": "explicit",
            "adoption_scope": "surrounding_user_span",
        },
        "validation_status": "pending",
    }
    return candidate, span


class ObservationValidationTests(unittest.TestCase):
    def test_unicode_code_point_offsets_validate_at_exact_text_bounds(self):
        _, source_import, messages = parsed_fixture()
        message = deepcopy(messages[0])
        message["content_parts"][0]["text"] = "🙂é walk"
        candidate, span = evidence_pair(message, 0, 2, source_import)

        validated = validate_evidence_span(span, candidate, [message], source_import)
        self.assertEqual(validated["validation_status"], "invalid")
        self.assertEqual(validated["attribution_reason"], "UNVERIFIED_ATTRIBUTION_LABELS")
        self.assertEqual(message["content_parts"][0]["text"][span["start_offset"]:span["end_offset"]], "🙂é")

        span["end_offset"] = 8
        self.assertEqual(validate_evidence_span(span, candidate, [message], source_import)["validation_status"], "invalid")

    def test_duplicate_message_and_content_part_references_are_invalid(self):
        _, source_import, messages = parsed_fixture()
        message = deepcopy(messages[0])
        candidate, span = evidence_pair(message, 0, 5, source_import)

        self.assertEqual(validate_evidence_span(span, candidate, [message, deepcopy(message)], source_import)["validation_status"], "invalid")

        message["content_parts"].append(deepcopy(message["content_parts"][0]))
        self.assertEqual(validate_evidence_span(span, candidate, [message], source_import)["validation_status"], "invalid")

    def test_non_user_message_cannot_support_evidence(self):
        _, source_import, messages = parsed_fixture()
        assistant = deepcopy(messages[1])
        candidate, span = evidence_pair(assistant, 0, 4, source_import)
        self.assertEqual(validate_evidence_span(span, candidate, [assistant], source_import)["validation_status"], "invalid")

    def test_id_plan_exhaustion_raises_stable_value_error(self):
        fixture, source_import, messages = parsed_fixture()
        second_user = deepcopy(messages[0])
        second_user["message_id"] = "synthetic-extra-message"
        second_user["content_parts"][0]["content_part_id"] = "synthetic-extra-part"
        fixture["attribution_spans"].append({
            "message_id": second_user["message_id"],
            "content_part_id": second_user["content_parts"][0]["content_part_id"],
            "start_offset": 0,
            "end_offset": len(second_user["content_parts"][0]["text"]),
            "role": "user",
            "kind": "user_authored",
            "adoption": "none",
        })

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

    def test_quote_and_ambiguous_attribution_are_invalid_evidence(self):
        _, source_import, messages = parsed_fixture()
        message = deepcopy(messages[0])
        candidate, span = evidence_pair(message, 0, 5, source_import)
        span["attribution"].update({"kind": "third_party_quote", "adoption": "explicit"})
        quote_result = validate_evidence_span(span, candidate, [message], source_import)
        self.assertEqual(quote_result["attribution_status"], "context_only")
        self.assertEqual(quote_result["attribution_label_verification"], "unverified")
        self.assertEqual(quote_result["validation_status"], "invalid")

        span["attribution"].update({"kind": "user_authored", "adoption": "ambiguous"})
        ambiguous_result = validate_evidence_span(span, candidate, [message], source_import)
        self.assertEqual(ambiguous_result["attribution_status"], "uncertain")
        self.assertEqual(ambiguous_result["validation_status"], "invalid")

    def test_missing_attribution_quarantines_and_holds_candidate(self):
        fixture, source_import, messages = parsed_fixture()
        fixture.pop("attribution_spans", None)
        _, candidates, spans, holds = DeterministicFixtureGenerator().generate(source_import, messages, fixture)
        self.assertTrue(candidates)
        self.assertTrue(all(candidate["candidate_status"] == "quarantined" for candidate in candidates))
        self.assertTrue(all(candidate["displayable"] is False for candidate in candidates))
        self.assertTrue(all(span["validation_status"] == "invalid" for span in spans))
        self.assertTrue(any(item["reason"] == "EVIDENCE_ATTRIBUTION_UNVERIFIED_OR_INSUFFICIENT" for item in holds))

    def test_overlapping_quote_blocks_broader_user_authored_span(self):
        fixture, source_import, messages = parsed_fixture()
        message = messages[0]
        fixture["attribution_spans"] = [
            {
                "message_id": message["message_id"],
                "content_part_id": message["content_parts"][0]["content_part_id"],
                "start_offset": 0,
                "end_offset": len(message["content_parts"][0]["text"]),
                "role": "user",
                "kind": "user_authored",
                "adoption": "explicit",
                "adoption_scope": "surrounding_user_span",
            },
            {
                "message_id": message["message_id"],
                "content_part_id": message["content_parts"][0]["content_part_id"],
                "start_offset": 2,
                "end_offset": 12,
                "role": "user",
                "kind": "third_party_quote",
                "adoption": "explicit",
            },
        ]
        _, candidates, spans, _ = DeterministicFixtureGenerator().generate(source_import, messages, fixture)
        self.assertEqual(spans[0]["attribution_status"], "context_only")
        self.assertEqual(candidates[0]["candidate_status"], "quarantined")
        self.assertFalse(candidates[0]["displayable"])


if __name__ == "__main__":
    unittest.main()
