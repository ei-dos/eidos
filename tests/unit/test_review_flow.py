from __future__ import annotations

from collections.abc import Mapping
from copy import deepcopy
import unittest
from typing import Any

from eidos.review import ReviewFlowError, ReviewFlowService

USER_ID = "user_synthetic_review"
CANDIDATE_ID = "0196f456-789a-7123-8123-456789abc001"
EVIDENCE_ID = "0196f456-789a-7123-8123-456789abc002"
OTHER_EVIDENCE_ID = "0196f456-789a-7123-8123-456789abc003"


class FakeReviewRepository:
    def __init__(self) -> None:
        self.candidate = {
            "observation_candidate_id": CANDIDATE_ID,
            "user_id": USER_ID,
            "claim": "Synthetic candidate claim",
        }
        self.evidence = {
            EVIDENCE_ID: {
                "evidence_span_id": EVIDENCE_ID,
                "user_id": USER_ID,
                "observation_candidate_id": CANDIDATE_ID,
                "validation_status": "valid",
            },
            OTHER_EVIDENCE_ID: {
                "evidence_span_id": OTHER_EVIDENCE_ID,
                "user_id": USER_ID,
                "observation_candidate_id": "0196f456-789a-7123-8123-456789abc004",
                "validation_status": "valid",
            },
        }
        self.annotations: list[dict[str, Any]] = []
        self.intents: list[dict[str, Any]] = []

    def get_observation_candidate(self, user_id: str, observation_candidate_id: str):
        if user_id != USER_ID or observation_candidate_id != CANDIDATE_ID:
            return None
        return deepcopy(self.candidate)

    def get_evidence_span(self, user_id: str, evidence_span_id: str):
        if user_id != USER_ID:
            return None
        record = self.evidence.get(evidence_span_id)
        return deepcopy(record) if record else None

    def append_review_intent(self, user_id: str, intent: Mapping[str, Any]) -> Mapping[str, Any]:
        self.intents.append(deepcopy(dict(intent)))
        prior = self.annotations[-1] if self.annotations else None
        record = {
            "user_annotation_id": intent["user_annotation_id"],
            "user_id": user_id,
            "observation_candidate_id": intent["candidate_id"],
            "revision": len(self.annotations) + 1,
            "action": intent["action"],
            "edited_claim": intent["edited_claim"],
            "interpretation": intent["interpretation"],
            "recorded_at": intent["recorded_at"],
            "supersedes_annotation_id": prior["user_annotation_id"] if prior else None,
            "evidence_span_ids": list(intent["evidence_span_ids"]),
            "schema_version": "1",
        }
        self.annotations.append(record)
        return deepcopy(record)


class ReviewFlowTests(unittest.TestCase):
    def setUp(self) -> None:
        self.repository = FakeReviewRepository()
        self.ids = iter(f"synthetic-annotation-{index}" for index in range(1, 6))
        self.service = ReviewFlowService(
            self.repository,
            id_factory=lambda: next(self.ids),
            clock=lambda: "2026-11-24T01:00:00Z",
        )

    def test_all_review_actions_append_without_mutating_candidate(self):
        original_candidate = deepcopy(self.repository.candidate)
        decisions = [
            ("accept", None, [EVIDENCE_ID]),
            ("edit", "User-authored edited claim", [EVIDENCE_ID]),
            ("hold", None, []),
            ("reject", None, []),
        ]
        results = [
            self.service.review(
                USER_ID,
                CANDIDATE_ID,
                action,
                edited_claim=claim,
                evidence_span_ids=evidence_ids,
            )
            for action, claim, evidence_ids in decisions
        ]

        self.assertEqual([record["action"] for record in results], ["accept", "edit", "hold", "reject"])
        self.assertEqual([record["revision"] for record in results], [1, 2, 3, 4])
        self.assertEqual(results[0]["supersedes_annotation_id"], None)
        self.assertEqual(results[1]["supersedes_annotation_id"], results[0]["user_annotation_id"])
        self.assertEqual(results[0]["evidence_span_ids"], [EVIDENCE_ID])
        self.assertEqual(results[1]["evidence_span_ids"], [EVIDENCE_ID])
        self.assertEqual(results[2]["evidence_span_ids"], [])
        self.assertEqual(self.repository.candidate, original_candidate)
        self.assertEqual(len(self.repository.annotations), 4)
        self.assertEqual(
            set(self.repository.intents[0]),
            {
                "user_annotation_id",
                "candidate_id",
                "action",
                "edited_claim",
                "interpretation",
                "recorded_at",
                "evidence_span_ids",
            },
        )
        self.assertEqual(self.repository.intents[0]["candidate_id"], CANDIDATE_ID)
        self.assertIsInstance(self.repository.intents[0]["evidence_span_ids"], list)

    def test_edit_without_evidence_does_not_inherit_candidate_evidence(self):
        annotation = self.service.review(
            USER_ID,
            CANDIDATE_ID,
            "edit",
            edited_claim="A revised claim",
        )
        self.assertEqual(annotation["edited_claim"], "A revised claim")
        self.assertEqual(annotation["evidence_span_ids"], [])
        self.assertEqual(self.repository.annotations, [annotation])

    def test_edit_rejects_evidence_from_another_candidate(self):
        with self.assertRaisesRegex(ReviewFlowError, "^ANNOTATION_EVIDENCE_CANDIDATE_MISMATCH$"):
            self.service.review(
                USER_ID,
                CANDIDATE_ID,
                "edit",
                edited_claim="A revised claim",
                evidence_span_ids=[OTHER_EVIDENCE_ID],
            )
        self.assertEqual(self.repository.annotations, [])

    def test_edit_rejects_unvalidated_evidence(self):
        self.repository.evidence[EVIDENCE_ID]["validation_status"] = "pending"
        with self.assertRaisesRegex(ReviewFlowError, "^ANNOTATION_EVIDENCE_NOT_VALIDATED$"):
            self.service.review(
                USER_ID,
                CANDIDATE_ID,
                "edit",
                edited_claim="A revised claim",
                evidence_span_ids=[EVIDENCE_ID],
            )
        self.assertEqual(self.repository.annotations, [])

    def test_candidate_lookup_is_tenant_scoped(self):
        with self.assertRaisesRegex(ReviewFlowError, "^OBSERVATION_CANDIDATE_NOT_FOUND$"):
            self.service.review("other-synthetic-user", CANDIDATE_ID, "hold")
        self.assertEqual(self.repository.annotations, [])


if __name__ == "__main__":
    unittest.main()
