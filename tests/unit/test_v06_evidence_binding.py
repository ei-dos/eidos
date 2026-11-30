"""Focused checks for local synthetic v0.6 response evidence binding."""

from __future__ import annotations

from dataclasses import replace
import hashlib
import unittest

from eidos.dataset.contracts import SourceLocator
from eidos.retrieval.v06_corpus import (
    CORPUS_RECORD_SCHEMA_VERSION,
    CorpusRecord,
    CorpusSourceSpan,
)
from eidos.retrieval.v06_evidence_binding import (
    EvidenceBindingError,
    bind_response_evidence,
)


SOURCE_TEXT = "I enjoy 산책🙂."
SOURCE_TIME = "2025-02-03T09:15:00+09:00"


def _record(*, role: str = "user", source_time: str | None = SOURCE_TIME) -> CorpusRecord:
    digest = hashlib.sha256(SOURCE_TEXT.encode("utf-8")).hexdigest()
    return CorpusRecord(
        corpus_record_id="v06c_synthetic_record",
        schema_version=CORPUS_RECORD_SCHEMA_VERSION,
        candidate_status="synthetic_conditional",
        source_locator=SourceLocator(
            source_record_id="source-record-1",
            conversation_group_id="group-1",
            message_id="message-1",
            content_part_id="part-1",
            message_ordinal=0,
            role=role,
            source_time=source_time,
        ),
        source_time_status="provided" if source_time is not None else "unknown",
        text=SOURCE_TEXT,
        source_span=CorpusSourceSpan(0, len(SOURCE_TEXT), digest),
    )


def _response(
    *,
    source_record_id: str = "source-record-1",
    message_id: str = "message-1",
    content_part_id: str = "part-1",
    start: int = 0,
    end: int = len(SOURCE_TEXT),
    exact_text: str = SOURCE_TEXT,
    source_time: str | None = SOURCE_TIME,
    requires_source_time: bool = False,
) -> dict[str, object]:
    return {
        "status": "answered",
        "claims": [{
            "claim": "Synthetic claim",
            "evidence": {
            "source_import_id": "import-unverified",
            "observation_candidate_id": "candidate-unverified",
            "message_id": message_id,
            "source_record_id": source_record_id,
            "content_part_id": content_part_id,
            "evidence_span_id": "span-unverified",
            "start_offset": start,
            "end_offset": end,
            "exact_text": exact_text,
            "source_time": source_time,
            },
        }],
        "requires_source_time": requires_source_time,
    }


class V06EvidenceBindingTests(unittest.TestCase):
    def test_binds_unique_user_locator_and_exact_unicode_codepoint_span(self) -> None:
        result = bind_response_evidence(_response(), (_record(),))

        self.assertEqual(result.source_binding, "verified")
        self.assertEqual(result.response["claims"][0]["evidence"]["exact_text"], SOURCE_TEXT)
        self.assertEqual(result.claim_bindings, ("verified",))
        self.assertEqual(result.claim_atomicity, "not_evaluated")
        self.assertEqual(result.semantic_support, "not_evaluated")
        self.assertEqual(result.source_import_id_verification, "unverified")
        self.assertEqual(result.observation_candidate_id_verification, "unverified")
        self.assertEqual(result.evidence_span_id_verification, "unverified")

    def test_duplicate_locator_match_is_rejected(self) -> None:
        with self.assertRaisesRegex(EvidenceBindingError, "SOURCE_LOCATOR_NOT_UNIQUE"):
            bind_response_evidence(_response(), (_record(), _record()))

    def test_non_user_source_is_rejected(self) -> None:
        with self.assertRaisesRegex(EvidenceBindingError, "SOURCE_ROLE_NOT_USER"):
            bind_response_evidence(_response(), (_record(role="assistant"),))

    def test_noncanonical_or_nonconditional_record_is_rejected(self) -> None:
        for record in (
            replace(_record(), schema_version="other-schema"),
            replace(_record(), candidate_status="reviewed"),
        ):
            with self.subTest(record=record), self.assertRaisesRegex(
                EvidenceBindingError, "CORPUS_RECORD_STATUS_INVALID"
            ):
                bind_response_evidence(_response(), (record,))

    def test_source_time_status_must_match_nullable_locator_time(self) -> None:
        record = replace(_record(source_time=None), source_time_status="provided")
        with self.assertRaisesRegex(
            EvidenceBindingError, "CORPUS_SOURCE_TIME_STATUS_MISMATCH"
        ):
            bind_response_evidence(_response(source_time=None), (record,))

    def test_corpus_source_span_bounds_and_digest_are_verified(self) -> None:
        record = _record()
        invalid_bounds = replace(
            record,
            source_span=replace(record.source_span, end_offset=len(SOURCE_TEXT) + 1),
        )
        invalid_digest = replace(
            record,
            source_span=replace(record.source_span, text_sha256="0" * 64),
        )
        for malformed in (invalid_bounds, invalid_digest):
            with self.subTest(record=malformed), self.assertRaisesRegex(
                EvidenceBindingError, "CORPUS_SOURCE_SPAN_INVALID"
            ):
                bind_response_evidence(_response(), (malformed,))

    def test_evidence_span_must_be_within_declared_corpus_source_span(self) -> None:
        record = _record()
        bounded_record = replace(
            record,
            source_span=replace(
                record.source_span,
                start_offset=1,
                end_offset=len(SOURCE_TEXT),
            ),
        )
        with self.assertRaisesRegex(EvidenceBindingError, "SOURCE_SPAN_OUT_OF_BOUNDS"):
            bind_response_evidence(_response(), (bounded_record,))

    def test_source_message_and_content_part_must_match(self) -> None:
        for response in (
            _response(source_record_id="other-source"),
            _response(message_id="other-message"),
            _response(content_part_id="other-part"),
        ):
            with self.subTest(response=response), self.assertRaisesRegex(
                EvidenceBindingError, "SOURCE_LOCATOR_NOT_UNIQUE"
            ):
                bind_response_evidence(response, (_record(),))

    def test_offsets_must_be_within_source_text(self) -> None:
        with self.assertRaisesRegex(EvidenceBindingError, "SOURCE_SPAN_OUT_OF_BOUNDS"):
            bind_response_evidence(
                _response(start=0, end=len(SOURCE_TEXT) + 1, exact_text=SOURCE_TEXT + "x"),
                (_record(),),
            )

    def test_exact_text_must_match_source_slice(self) -> None:
        with self.assertRaisesRegex(EvidenceBindingError, "SOURCE_SPAN_TEXT_MISMATCH"):
            bind_response_evidence(
                _response(start=0, end=len(SOURCE_TEXT), exact_text="X" + SOURCE_TEXT[1:]),
                (_record(),),
            )

    def test_source_time_is_compared_exactly_and_null_is_preserved(self) -> None:
        record = _record(source_time=None)
        response = _response(source_time=None)
        result = bind_response_evidence(response, (record,))
        self.assertEqual(result.source_binding, "verified")
        self.assertIsNone(result.response["claims"][0]["evidence"]["source_time"])

        with self.assertRaisesRegex(EvidenceBindingError, "SOURCE_TIME_MISMATCH"):
            bind_response_evidence(_response(source_time=SOURCE_TIME), (record,))

        with self.assertRaisesRegex(EvidenceBindingError, "SOURCE_TIME_MISMATCH"):
            bind_response_evidence(
                _response(source_time="2025-02-03T00:15:00Z"), (_record(),)
            )

    def test_required_unknown_time_is_rejected_by_envelope_contract(self) -> None:
        with self.assertRaisesRegex(EvidenceBindingError, "REQUIRED_SOURCE_TIME_UNKNOWN"):
            bind_response_evidence(
                _response(source_time=None, requires_source_time=True),
                (_record(source_time=None),),
            )

    def test_abstention_remains_without_evidence_or_claimed_binding(self) -> None:
        result = bind_response_evidence(
            {
                "status": "abstained",
                "reason": "unknown_time",
                "evidence": [],
                "requires_source_time": True,
            },
            (),
        )

        self.assertEqual(result.source_binding, "not_applicable")
        self.assertEqual(result.response["evidence"], [])
        self.assertEqual(result.semantic_support, "not_evaluated")

    def test_each_claim_is_bound_to_its_own_exact_span(self) -> None:
        first_start = SOURCE_TEXT.index("I enjoy")
        first_end = first_start + len("I enjoy")
        second_start = SOURCE_TEXT.index("산책")
        second_end = second_start + len("산책")
        response = _response(
            start=first_start,
            end=first_end,
            exact_text=SOURCE_TEXT[first_start:first_end],
        )
        first_evidence = response["claims"][0]["evidence"]
        second_evidence = {
            **first_evidence,
            "start_offset": second_start,
            "end_offset": second_end,
            "exact_text": SOURCE_TEXT[second_start:second_end],
            "evidence_span_id": "span-second-unverified",
        }
        response["claims"].append(
            {"claim": "A second synthetic claim", "evidence": second_evidence}
        )

        result = bind_response_evidence(response, (_record(),))

        self.assertEqual(result.claim_bindings, ("verified", "verified"))
        self.assertEqual(
            [item["evidence"]["exact_text"] for item in result.response["claims"]],
            ["I enjoy", "산책"],
        )

    def test_rejects_non_corpus_inputs(self) -> None:
        with self.assertRaisesRegex(EvidenceBindingError, "CORPUS_RECORD_INVALID"):
            bind_response_evidence(_response(), (replace(_record(), text=""), object()))


if __name__ == "__main__":
    unittest.main()
