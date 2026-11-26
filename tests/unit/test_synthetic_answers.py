from __future__ import annotations

import unittest

from eidos.retrieval.synthetic_answers import answer_synthetic_fixture


def record(
    claim: str = "Enjoys morning walks",
    *,
    import_id: str = "import-1",
    candidate_id: str = "candidate-1",
    dimension: str = "preferences",
    event_time: dict | None = None,
    role: str = "user",
    validation_status: str = "valid",
    attribution_status: str = "direct_evidence",
) -> dict:
    text = "I enjoy morning walks."
    return {
        "candidate": {
            "observation_candidate_id": candidate_id,
            "source_import_id": import_id,
            "dimension_id": dimension,
            "claim": claim,
            "candidate_status": "evidence_validated",
        },
        "evidence_spans": [
            {
                "evidence_span_id": f"evidence-{candidate_id}",
                "observation_candidate_id": candidate_id,
                "message_id": "message-1",
                "source_import_id": import_id,
                "content_part_id": "part-1",
                "start_offset": 0,
                "end_offset": len(text),
                "validation_status": validation_status,
                "attribution_status": attribution_status,
                "label_verification": "verified",
            }
        ],
        "source_messages": [
            {
                "message_id": "message-1",
                "source_message_id": "source-message-1",
                "source_import_id": import_id,
                "role": role,
                "event_time": event_time or {"kind": "unknown", "start": None},
                "content_parts": [
                    {"content_part_id": "part-1", "type": "text", "text": text}
                ],
            }
        ],
    }


class FakeRepository:
    def __init__(self, records: list[dict]) -> None:
        self.records = records

    def list_candidate_exploration_records_for_import(
        self, _user_id: str, source_import_id: str
    ) -> list[dict]:
        return [
            item for item in self.records
            if item["candidate"]["source_import_id"] == source_import_id
        ]


class SyntheticAnswerTests(unittest.TestCase):
    def test_supported_answer_returns_exact_trace_and_filters_to_one_import(self):
        repository = FakeRepository([record(), record(import_id="other-import", candidate_id="other")])

        result = answer_synthetic_fixture(
            repository, "tenant-1", "import-1", "What do I enjoy?",
            dimension_id="preferences",
            source_message_id="source-message-1",
        )

        self.assertEqual(result["status"], "answered")
        self.assertEqual(result["answer"], "Enjoys morning walks")
        self.assertEqual(result["evidence"]["exact_text"], "I enjoy morning walks.")
        self.assertEqual(result["evidence"]["source_message_id"], "source-message-1")
        self.assertEqual(result["source_import_id"], "import-1")

    def test_unknown_time_and_unsupported_query_abstain(self):
        repository = FakeRepository([
            record(event_time={"kind": "date", "start": "2026-01-01"}),
        ])

        timed = answer_synthetic_fixture(
            repository, "tenant-1", "import-1", "When did I enjoy morning walks?"
        )
        unsupported = answer_synthetic_fixture(
            repository, "tenant-1", "import-1", "What do I dislike?"
        )

        self.assertEqual((timed["status"], timed["reason"]), ("abstained", "unknown_time"))
        self.assertEqual(unsupported["status"], "abstained")
        self.assertIsNone(unsupported["answer"])

    def test_conflicting_claims_abstain_and_filters_are_honored(self):
        repository = FakeRepository([
            record("Enjoys morning walks", candidate_id="one"),
            record("Avoids morning walks", candidate_id="two"),
            record("Enjoys morning walks", import_id="other-import", candidate_id="outside"),
            record("Enjoys morning walks", dimension="goals", candidate_id="other-dimension"),
        ])

        conflicting = answer_synthetic_fixture(
            repository, "tenant-1", "import-1", "morning walks"
        )
        filtered = answer_synthetic_fixture(
            repository, "tenant-1", "import-1", "morning walks",
            dimension_id="goals",
        )

        self.assertEqual((conflicting["status"], conflicting["reason"]), ("abstained", "conflicting_evidence"))
        self.assertEqual(filtered["status"], "answered")
        self.assertEqual(filtered["answer"], "Enjoys morning walks")

    def test_invalid_attribution_is_not_displayed_and_repeat_reads_fresh_state(self):
        repository = FakeRepository([record(attribution_status="context_only")])
        first = answer_synthetic_fixture(repository, "tenant-1", "import-1", "morning walks")
        repository.records = [record()]
        second = answer_synthetic_fixture(repository, "tenant-1", "import-1", "morning walks")

        self.assertEqual(first["status"], "abstained")
        self.assertEqual(second["status"], "answered")


if __name__ == "__main__":
    unittest.main()
