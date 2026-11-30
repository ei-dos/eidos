"""In-memory checks for the conditional v0.6 response envelope."""

from __future__ import annotations

import unittest

from eidos.retrieval.v06_response_contract import (
    ResponseContractError,
    validate_response_envelope,
)


def _evidence(
    source_time: str | None = "2026-01-02T03:04:05Z",
    *,
    source_record_id: str = "record-x",
) -> dict[str, object]:
    return {
        "source_import_id": "import-x",
        "observation_candidate_id": "candidate-x",
        "message_id": "message-x",
        "source_record_id": source_record_id,
        "content_part_id": "part-x",
        "evidence_span_id": "span-x",
        "start_offset": 4,
        "end_offset": 20,
        "exact_text": "synthetic phrase",
        "source_time": source_time,
    }


def _answer(
    source_time: str | None = "2026-01-02T03:04:05Z",
    *,
    requires_source_time: bool = False,
) -> dict[str, object]:
    return {
        "status": "answered",
        "claims": [{"claim": "synthetic claim", "evidence": _evidence(source_time)}],
        "requires_source_time": requires_source_time,
    }


class V06ResponseContractTests(unittest.TestCase):
    def test_answered_requires_exact_single_evidence_reference(self) -> None:
        result = validate_response_envelope(_answer())
        self.assertEqual(result["status"], "answered")
        self.assertEqual(result["claims"][0]["evidence"]["evidence_span_id"], "span-x")

    def test_unknown_source_time_is_preserved_as_null(self) -> None:
        result = validate_response_envelope(_answer(source_time=None))
        self.assertIsNone(result["claims"][0]["evidence"]["source_time"])
        self.assertFalse(result["requires_source_time"])

    def test_time_required_answer_rejects_unknown_source_time(self) -> None:
        with self.assertRaisesRegex(ResponseContractError, "REQUIRED_SOURCE_TIME_UNKNOWN"):
            validate_response_envelope(_answer(source_time=None, requires_source_time=True))

    def test_time_required_request_can_abstain_for_unknown_time(self) -> None:
        result = validate_response_envelope(
            {
                "status": "abstained",
                "reason": "unknown_time",
                "evidence": [],
                "requires_source_time": True,
            }
        )
        self.assertTrue(result["requires_source_time"])

    def test_answer_cannot_substitute_event_or_import_time(self) -> None:
        response = _answer(source_time=None)
        response["claims"][0]["evidence"]["event_time"] = "2026-01-02"
        with self.assertRaisesRegex(ResponseContractError, "EVIDENCE_REFERENCE_KEYS_INVALID"):
            validate_response_envelope(response)

    def test_each_claim_has_its_own_exact_evidence_reference(self) -> None:
        response = _answer()
        response["claims"].append(
            {
                "claim": "second synthetic claim",
                "evidence": _evidence(source_record_id="record-y"),
            }
        )
        result = validate_response_envelope(response)
        self.assertEqual(len(result["claims"]), 2)
        self.assertEqual(
            result["claims"][1]["evidence"]["source_record_id"], "record-y"
        )

    def test_claim_requires_its_own_evidence(self) -> None:
        response = _answer()
        response["claims"].append({"claim": "unsupported extra claim"})
        with self.assertRaisesRegex(ResponseContractError, "CLAIM_ENVELOPE_INVALID"):
            validate_response_envelope(response)

    def test_abstention_supports_approved_reasons_without_evidence(self) -> None:
        for reason in ("unsupported", "unknown_time", "conflict", "ambiguity"):
            with self.subTest(reason=reason):
                result = validate_response_envelope(
                    {
                        "status": "abstained",
                        "reason": reason,
                        "evidence": [],
                        "requires_source_time": False,
                    }
                )
                self.assertEqual(result["reason"], reason)

    def test_abstention_rejects_unapproved_reason_or_evidence(self) -> None:
        for response in (
            {
                "status": "abstained",
                "reason": "other",
                "evidence": [],
                "requires_source_time": False,
            },
            {
                "status": "abstained",
                "reason": "unknown_time",
                "evidence": {"id": "x"},
                "requires_source_time": False,
            },
            {
                "status": "abstained",
                "reason": ["unknown_time"],
                "evidence": [],
                "requires_source_time": False,
            },
        ):
            with self.subTest(response=response), self.assertRaises(ResponseContractError):
                validate_response_envelope(response)

    def test_answer_rejects_missing_or_invalid_exact_reference(self) -> None:
        response = _answer()
        del response["claims"][0]["evidence"]["evidence_span_id"]
        with self.assertRaises(ResponseContractError):
            validate_response_envelope(response)

        response = _answer()
        response["claims"][0]["evidence"]["end_offset"] = response["claims"][0]["evidence"]["start_offset"]
        with self.assertRaisesRegex(ResponseContractError, "EVIDENCE_OFFSETS_INVALID"):
            validate_response_envelope(response)

        response = _answer()
        response["claims"][0]["evidence"]["end_offset"] = 19
        with self.assertRaisesRegex(ResponseContractError, "EVIDENCE_SPAN_LENGTH_MISMATCH"):
            validate_response_envelope(response)


if __name__ == "__main__":
    unittest.main()
