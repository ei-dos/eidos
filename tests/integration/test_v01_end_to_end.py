from __future__ import annotations

import json
from pathlib import Path
import unittest
from typing import Any

from eidos.api.grounded_answers import GroundedAnswerApplication
from eidos.ingestion.synthetic_import_coordinator import TrustedPrincipal
from eidos.worker.m4_synthetic_path import process_m4_synthetic_journey


ROOT = Path(__file__).resolve().parents[2]
SYNTHETIC_IMPORT_ID = "synthetic-import-m8-v01"


def load_fixture(name: str) -> dict[str, Any]:
    return json.loads((ROOT / "evals" / "fixtures" / name).read_text(encoding="utf-8"))


class SyntheticEvidenceRepository:
    """Test-only repository adapter populated exclusively from M4 synthetic output."""

    def __init__(self, journey: dict[str, Any], source: dict[str, Any]) -> None:
        observation = journey["pdm_observation"]
        message = source["message"]
        evidence = observation["evidence"]
        self._rows: list[dict[str, Any]] = [
            {
                "candidate": {
                    "observation_candidate_id": observation["id"],
                    "source_import_id": SYNTHETIC_IMPORT_ID,
                    "dimension_id": observation["dimension_id"],
                    "candidate_status": "evidence_validated",
                    "claim": observation["claim"],
                },
                "evidence_spans": [
                    {
                        "evidence_span_id": evidence["id"],
                        "observation_candidate_id": observation["id"],
                        "source_import_id": SYNTHETIC_IMPORT_ID,
                        "message_id": message["id"],
                        "content_part_id": evidence["content_part_id"],
                        "start_offset": evidence["start_offset"],
                        "end_offset": evidence["end_offset"],
                        "validation_status": "valid",
                        "attribution_status": "direct_evidence",
                        "label_verification": "verified",
                    }
                ],
                "source_messages": [
                    {
                        "message_id": message["id"],
                        "source_message_id": message["id"],
                        "source_import_id": SYNTHETIC_IMPORT_ID,
                        "role": observation["source_role"],
                        "event_time": observation["event_time"],
                        "content_parts": [
                            {
                                "content_part_id": message["content_part_id"],
                                "type": "text",
                                "text": message["text"],
                            }
                        ],
                    }
                ],
            }
        ]

    def list_candidate_exploration_records_for_import(
        self, user_id: str, source_import_id: str
    ) -> list[dict[str, Any]]:
        if user_id != "user_synthetic_m4" or source_import_id != SYNTHETIC_IMPORT_ID:
            return []
        return list(self._rows)

    def reset(self) -> None:
        """Model result clearing in this test adapter; no production storage is used."""
        self._rows.clear()


class V01EndToEndTests(unittest.TestCase):
    def test_synthetic_evidence_grounding_reset_and_replay(self) -> None:
        source = load_fixture("m4-synthetic-journey-v1.json")
        registry = load_fixture("ulm-synthetic-v1.json")
        journey = process_m4_synthetic_journey(source, registry)

        observation = journey["pdm_observation"]
        evidence = observation["evidence"]
        message = source["message"]
        self.assertEqual(observation["source_role"], "user")
        self.assertEqual(evidence["exact_text"], message["text"])
        self.assertEqual(
            message["text"][evidence["start_offset"] : evidence["end_offset"]],
            evidence["exact_text"],
        )
        self.assertEqual(journey["ulm_mapping"]["status"], "mapped")
        self.assertEqual(journey["ulm_mapping"]["concept_id"], "synthetic:morning-walk")
        self.assertEqual(observation["event_time"]["kind"], "unknown")
        self.assertIsNone(observation["observation_confidence"])
        self.assertIsNone(observation["salience"])

        repository = SyntheticEvidenceRepository(journey, source)
        application = GroundedAnswerApplication(repository=repository)
        principal = TrustedPrincipal(source["user_id"], True)

        supported = application.answer(
            "What do I enjoy about morning walks?",
            principal=principal,
            source_import_id=SYNTHETIC_IMPORT_ID,
        )
        self.assertEqual(supported.status_code, 200)
        self.assertEqual(supported.body["status"], "answered")
        self.assertEqual(supported.body["answer"], observation["claim"])
        self.assertEqual(supported.body["evidence"]["exact_text"], evidence["exact_text"])
        self.assertEqual(supported.body["evidence"]["event_time"]["kind"], "unknown")

        unsupported = application.answer(
            "Tell me about kayaking.",
            principal=principal,
            source_import_id=SYNTHETIC_IMPORT_ID,
        )
        self.assertEqual(unsupported.body["status"], "abstained")
        self.assertEqual(unsupported.body["reason"], "unsupported_or_no_matching_evidence")

        unknown_time = application.answer(
            "When do I enjoy morning walks?",
            principal=principal,
            source_import_id=SYNTHETIC_IMPORT_ID,
        )
        self.assertEqual(unknown_time.body["status"], "abstained")
        self.assertEqual(unknown_time.body["reason"], "unknown_time")

        repository.reset()
        after_reset = application.answer(
            "What do I enjoy about morning walks?",
            principal=principal,
            source_import_id=SYNTHETIC_IMPORT_ID,
        )
        self.assertEqual(after_reset.body["status"], "abstained")

        replay_repository = SyntheticEvidenceRepository(journey, source)
        replay = GroundedAnswerApplication(repository=replay_repository).answer(
            "What do I enjoy about morning walks?",
            principal=principal,
            source_import_id=SYNTHETIC_IMPORT_ID,
        )
        self.assertEqual(replay.body, supported.body)


if __name__ == "__main__":
    unittest.main()
