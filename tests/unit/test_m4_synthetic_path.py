from __future__ import annotations

import json
from pathlib import Path
import unittest

from eidos.memory.moonphase import project_moonphase
from eidos.worker.m4_synthetic_path import process_m4_synthetic_journey


ROOT = Path(__file__).resolve().parents[2]


def load_fixture(name: str) -> dict:
    return json.loads((ROOT / "evals" / "fixtures" / name).read_text(encoding="utf-8"))


class M4SyntheticPathTests(unittest.TestCase):
    def test_synthetic_journey_preserves_evidence_time_and_separate_confidences(self):
        result = process_m4_synthetic_journey(
            load_fixture("m4-synthetic-journey-v1.json"),
            load_fixture("ulm-synthetic-v1.json"),
        )

        observation = result["pdm_observation"]
        mapping = result["ulm_mapping"]
        moonphase = result["moonphase"]
        self.assertEqual(observation["event_time"]["kind"], "unknown")
        self.assertEqual(observation["claim"], "Enjoys morning walks")
        self.assertEqual(observation["source_role"], "user")
        self.assertTrue(observation["evidence"]["id"].startswith("evidence:pdm:"))
        self.assertEqual(observation["evidence"]["exact_text"], "I enjoy morning walks.")
        self.assertEqual(observation["evidence"]["attribution_status"], "direct_user_authored")
        self.assertIsNone(observation["observation_confidence"])
        self.assertIsNone(observation["salience"])
        self.assertEqual(observation["evidence"]["evidence_confidence"], 1.0)
        self.assertEqual(mapping["status"], "mapped")
        self.assertEqual(mapping["mapping_type"], "synthetic_exact_alias")
        self.assertEqual(mapping["mapping_confidence"], 1.0)
        self.assertIsNone(moonphase["observation"]["salience"])
        self.assertEqual(mapping["registry_version"], "ulm-synthetic-v1")
        self.assertEqual(moonphase["evidence"]["exact_text"], "I enjoy morning walks.")
        self.assertEqual(moonphase["ulm"]["concept_id"], "synthetic:morning-walk")
        self.assertNotIn("user_id", moonphase["ulm"])

    def test_mapping_is_deterministic_and_unknown_concepts_stay_unmapped(self):
        source = load_fixture("m4-synthetic-journey-v1.json")
        registry = load_fixture("ulm-synthetic-v1.json")
        first = process_m4_synthetic_journey(source, registry)
        self.assertEqual(process_m4_synthetic_journey(source, registry), first)

        source["message"]["text"] = "I enjoy unlisted activity."
        result = process_m4_synthetic_journey(source, registry)
        self.assertEqual(result["ulm_mapping"]["status"], "unmapped")
        self.assertIsNone(result["ulm_mapping"]["concept_id"])
        self.assertEqual(result["ulm_mapping"]["registry_version"], "ulm-synthetic-v1")

    def test_invalid_role_or_scope_never_reaches_moonphase(self):
        source = load_fixture("m4-synthetic-journey-v1.json")
        registry = load_fixture("ulm-synthetic-v1.json")
        source["message"]["role"] = "assistant"
        with self.assertRaisesRegex(ValueError, "USER_SOURCE_MESSAGE_REQUIRED"):
            process_m4_synthetic_journey(source, registry)

        source = load_fixture("m4-synthetic-journey-v1.json")
        source["message"]["text"] = "A sentence outside the synthetic rule."
        with self.assertRaisesRegex(ValueError, "SYNTHETIC_RULE_NO_MATCH"):
            process_m4_synthetic_journey(source, registry)

        source = load_fixture("m4-synthetic-journey-v1.json")
        source["fixture_status"] = "imported_user_data"
        with self.assertRaisesRegex(ValueError, "SYNTHETIC_FIXTURE_REQUIRED"):
            process_m4_synthetic_journey(source, registry)

    def test_projection_rejects_wrong_attribution_role_and_evidence_span(self):
        source = load_fixture("m4-synthetic-journey-v1.json")
        registry = load_fixture("ulm-synthetic-v1.json")
        result = process_m4_synthetic_journey(source, registry)
        observation = result["pdm_observation"]
        mapping = result["ulm_mapping"]

        invalid_observation = json.loads(json.dumps(observation))
        invalid_observation["evidence"]["exact_text"] = "wrong span"
        with self.assertRaisesRegex(ValueError, "DISPLAYABLE_EVIDENCE_REQUIRED"):
            project_moonphase(invalid_observation, mapping, source["message"])

        invalid_message = dict(source["message"], role="assistant")
        with self.assertRaisesRegex(ValueError, "DISPLAYABLE_EVIDENCE_REQUIRED"):
            project_moonphase(observation, mapping, invalid_message)


if __name__ == "__main__":
    unittest.main()
