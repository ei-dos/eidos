from __future__ import annotations

from dataclasses import fields
import hashlib
import unittest

from eidos.dataset.contracts import (
    ANNOTATION_SCHEMA_VERSION,
    AdjudicationReviewState,
    AnnotationReviewState,
    ExpressionType,
    ModelInput,
    SourceEvidence,
)
from eidos.dataset.labels import (
    Adjudication,
    CandidateState,
    HumanAnnotation,
    MachineCandidate,
    validate_independent_adjudication,
)


def _evidence(text: str = "😀 prefers tea") -> SourceEvidence:
    start, end = 2, 9
    span = text[start:end]
    return SourceEvidence(
        source_record_id="record-1",
        conversation_group_id="conversation-1",
        message_id="message-1",
        content_part_id="content-1",
        message_ordinal=0,
        role="user",
        source_time=None,
        start_offset=start,
        end_offset=end,
        source_text_sha256=hashlib.sha256(text.encode("utf-8")).hexdigest(),
        span_sha256=hashlib.sha256(span.encode("utf-8")).hexdigest(),
    )


def _annotation(annotation_id: str, annotator_id: str) -> HumanAnnotation:
    return HumanAnnotation(
        annotation_id=annotation_id,
        example_id="example-1",
        annotator_id=annotator_id,
        protocol_version="protocol-v1",
        review_state=AnnotationReviewState.SUBMITTED,
        expression_type=ExpressionType.PREFERENCE,
        evidence=_evidence(),
    )


class DatasetContractTests(unittest.TestCase):
    def test_expression_types_are_small_exclusive_and_include_unknown_other(self) -> None:
        self.assertEqual(ANNOTATION_SCHEMA_VERSION, "v05-annotation-v1")
        self.assertEqual(
            {item.value for item in ExpressionType},
            {"emotion", "intent", "preference", "fact", "other", "unknown"},
        )

    def test_evidence_locator_checks_exact_unnormalized_codepoint_span(self) -> None:
        text = "😀 prefers tea"
        evidence = _evidence(text)

        self.assertEqual(evidence.validate_against(text), "prefers")
        self.assertIsNone(evidence.source_time)
        self.assertEqual(evidence.message_ordinal, 0)
        self.assertNotIn("source_release_id", {item.name for item in fields(SourceEvidence)})
        with self.assertRaisesRegex(ValueError, "EVIDENCE_SOURCE_MISMATCH"):
            evidence.validate_against("😀 likes tea")
        with self.assertRaisesRegex(ValueError, "EVIDENCE_SPAN_INVALID"):
            SourceEvidence(
                source_record_id="r", conversation_group_id="c", message_id="m",
                content_part_id="p", message_ordinal=0, role="user", source_time=None,
                start_offset=0, end_offset=0, source_text_sha256="a" * 64,
                span_sha256="b" * 64,
            )
        with self.assertRaisesRegex(ValueError, "EVIDENCE_MESSAGE_ORDINAL_INVALID"):
            SourceEvidence(
                source_record_id="r", conversation_group_id="c", message_id="m",
                content_part_id="p", message_ordinal=-1, role="user", source_time=None,
                start_offset=0, end_offset=1, source_text_sha256="a" * 64,
                span_sha256="b" * 64,
            )

    def test_model_input_has_no_label_or_evidence_fields(self) -> None:
        model_input = ModelInput(
            example_id="example-1", source_text="😀 prefers tea", role="user",
            locale=None, source_time=None,
        )

        self.assertEqual(model_input.source_text, "😀 prefers tea")
        self.assertEqual(
            {item.name for item in fields(ModelInput)},
            {"example_id", "source_text", "role", "locale", "source_time"},
        )

    def test_machine_candidate_is_separate_and_supports_abstention(self) -> None:
        suggested = MachineCandidate(
            candidate_id="candidate-1", example_id="example-1", model_name="local-test",
            model_version="v1", state=CandidateState.SUGGESTED,
            expression_type=ExpressionType.PREFERENCE, confidence=0.75,
            suggested_evidence=_evidence(),
        )
        abstained = MachineCandidate(
            candidate_id="candidate-2", example_id="example-1", model_name="local-test",
            model_version="v1", state=CandidateState.ABSTAINED,
            expression_type=None, confidence=None,
        )

        self.assertEqual(suggested.expression_type, ExpressionType.PREFERENCE)
        self.assertIsNone(abstained.expression_type)
        self.assertNotIsInstance(suggested, HumanAnnotation)
        with self.assertRaisesRegex(ValueError, "MACHINE_CONFIDENCE_INVALID"):
            MachineCandidate(
                candidate_id="candidate-3", example_id="example-1", model_name="local-test",
                model_version="v1", state=CandidateState.SUGGESTED,
                expression_type=ExpressionType.FACT, confidence=1.1,
            )

    def test_two_submitted_reviews_stay_independent_until_adjudication(self) -> None:
        first = _annotation("annotation-1", "annotator-1")
        second = _annotation("annotation-2", "annotator-2")
        pending = Adjudication(
            adjudication_id="adjudication-1", example_id="example-1",
            annotation_ids=(first.annotation_id, second.annotation_id),
            adjudicator_id="adjudicator-1", protocol_version="protocol-v1",
            review_state=AdjudicationReviewState.PENDING,
        )
        validate_independent_adjudication((first, second), pending)

        resolved = Adjudication(
            adjudication_id="adjudication-1", example_id="example-1",
            annotation_ids=(first.annotation_id, second.annotation_id),
            adjudicator_id="adjudicator-1", protocol_version="protocol-v1",
            review_state=AdjudicationReviewState.RESOLVED,
            expression_type=ExpressionType.PREFERENCE, evidence=_evidence(),
        )
        validate_independent_adjudication((first, second), resolved)
        self.assertEqual(first.expression_type, ExpressionType.PREFERENCE)
        self.assertEqual(second.expression_type, ExpressionType.PREFERENCE)

    def test_adjudication_rejects_same_annotator_or_changed_protocol(self) -> None:
        first = _annotation("annotation-1", "annotator-1")
        second = _annotation("annotation-2", "annotator-1")
        decision = Adjudication(
            adjudication_id="adjudication-1", example_id="example-1",
            annotation_ids=(first.annotation_id, second.annotation_id),
            adjudicator_id="adjudicator-1", protocol_version="protocol-v1",
            review_state=AdjudicationReviewState.PENDING,
        )

        with self.assertRaisesRegex(ValueError, "ADJUDICATION_REVIEW_MISMATCH"):
            validate_independent_adjudication((first, second), decision)

    def test_review_states_require_complete_submitted_or_resolved_labels(self) -> None:
        with self.assertRaisesRegex(ValueError, "SUBMITTED_ANNOTATION_INCOMPLETE"):
            HumanAnnotation(
                annotation_id="annotation-1", example_id="example-1", annotator_id="annotator-1",
                protocol_version="protocol-v1", review_state=AnnotationReviewState.SUBMITTED,
            )
        with self.assertRaisesRegex(ValueError, "RESOLVED_ADJUDICATION_INCOMPLETE"):
            Adjudication(
                adjudication_id="adjudication-1", example_id="example-1",
                annotation_ids=("annotation-1", "annotation-2"), adjudicator_id="adjudicator-1",
                protocol_version="protocol-v1", review_state=AdjudicationReviewState.RESOLVED,
            )


if __name__ == "__main__":
    unittest.main()
