from __future__ import annotations

import unittest
from unittest.mock import patch

from eidos.api.grounded_answers import GroundedAnswerApplication
from eidos.ingestion.synthetic_import_coordinator import TrustedPrincipal


class FakeRepository:
    def __init__(self) -> None:
        self.user_ids: list[str] = []

    def list_candidate_exploration_records_for_import(
        self, user_id: str, _source_import_id: str
    ) -> list[dict]:
        self.user_ids.append(user_id)
        return []


class GroundedAnswerApplicationTests(unittest.TestCase):
    def setUp(self) -> None:
        self.repository = FakeRepository()
        self.application = GroundedAnswerApplication(repository=self.repository)
        self.principal = TrustedPrincipal("synthetic-tenant", True)

    def test_authenticated_request_returns_stable_abstention_for_single_import(self) -> None:
        response = self.application.answer(
            "What do I prefer?",
            principal=self.principal,
            source_import_id="synthetic-import",
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.body["status"], "abstained")
        self.assertEqual(response.body["reason"], "unsupported_or_no_matching_evidence")
        self.assertEqual(response.body["source_import_id"], "synthetic-import")
        self.assertEqual(self.repository.user_ids, ["synthetic-tenant"])

    def test_filters_are_forwarded_to_retrieval(self) -> None:
        expected = {"status": "abstained", "reason": "synthetic_test"}
        with patch("eidos.api.grounded_answers.answer_synthetic_fixture", return_value=expected) as retrieval:
            response = self.application.answer(
                "When did I walk?",
                principal=self.principal,
                source_import_id="synthetic-import",
                dimension_id="goals_aspirations",
                source_message_id="source-message-1",
                time_from="2026-01-01",
                time_to="2026-01-31",
            )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.body, expected)
        retrieval.assert_called_once_with(
            self.repository,
            "synthetic-tenant",
            "synthetic-import",
            "When did I walk?",
            dimension_id="goals_aspirations",
            source_message_id="source-message-1",
            time_from="2026-01-01",
            time_to="2026-01-31",
        )

    def test_unauthenticated_request_does_not_query_repository(self) -> None:
        response = self.application.answer(
            "What do I prefer?",
            principal=TrustedPrincipal("", False),
            source_import_id="synthetic-import",
        )

        self.assertEqual(response.status_code, 401)
        self.assertEqual(response.body, {"error": "principal_required"})
        self.assertEqual(self.repository.user_ids, [])

    def test_import_id_and_question_are_required(self) -> None:
        missing_import = self.application.answer(
            "What do I prefer?", principal=self.principal, source_import_id=""
        )
        missing_question = self.application.answer(
            " ", principal=self.principal, source_import_id="synthetic-import"
        )

        self.assertEqual(missing_import.status_code, 400)
        self.assertEqual(missing_question.status_code, 400)
        self.assertEqual(self.repository.user_ids, [])

    def test_retrieval_validation_error_does_not_escape(self) -> None:
        response = self.application.answer(
            "When did I walk?",
            principal=self.principal,
            source_import_id="synthetic-import",
            time_from="not-a-date",
        )

        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.body, {"error": "input_validation"})


if __name__ == "__main__":
    unittest.main()
