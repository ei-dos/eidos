from __future__ import annotations

from dataclasses import fields
import hashlib
import unittest

from eidos.dataset.contracts import (
    ANNOTATION_SCHEMA_VERSION,
    AdjudicationReviewState,
    AnnotationReviewState,
    EvidencePurpose,
    ExpressionType,
    ModelInput,
    SourceLocator,
    SourceEvidence,
    UnknownReason,
    VerifiedSourceEvidence,
)
from eidos.dataset.labels import (
    Adjudication,
    CandidateState,
    HumanAnnotation,
    MappingAdjudication,
    MappingJudgment,
    MachineCandidate,
    validate_independent_mapping_adjudication,
    validate_independent_adjudication,
)


def _locator(role: str = "user", message_id: str = "message-1") -> SourceLocator:
    return SourceLocator(
        source_record_id="record-1",
        conversation_group_id="conversation-1",
        message_id=message_id,
        content_part_id="content-1",
        message_ordinal=0,
        role=role,
        source_time=None,
    )


def _evidence(
    text: str = "😀 prefers tea",
    *,
    locator: SourceLocator | None = None,
    purpose: EvidencePurpose = EvidencePurpose.SUPPORTING,
) -> SourceEvidence:
    start, end = 2, 9
    span = text[start:end]
    return SourceEvidence(
        locator=locator or _locator(),
        start_offset=start,
        end_offset=end,
        source_text_sha256=hashlib.sha256(text.encode("utf-8")).hexdigest(),
        span_sha256=hashlib.sha256(span.encode("utf-8")).hexdigest(),
        purpose=purpose,
    )


def _verified_evidence(
    text: str = "😀 prefers tea",
    *,
    locator: SourceLocator | None = None,
    purpose: EvidencePurpose = EvidencePurpose.SUPPORTING,
) -> VerifiedSourceEvidence:
    return _evidence(text, locator=locator, purpose=purpose).verified_against(text)


def _annotation(
    annotation_id: str,
    annotator_id: str,
    *,
    source_locator: SourceLocator | None = None,
) -> HumanAnnotation:
    locator = source_locator or _locator()
    return HumanAnnotation(
        annotation_id=annotation_id,
        example_id="example-1",
        annotator_id=annotator_id,
        protocol_version="protocol-v1",
        review_state=AnnotationReviewState.SUBMITTED,
        source_locator=locator,
        expression_type=ExpressionType.PREFERENCE,
        evidence=_verified_evidence(locator=locator),
    )


def _mapping_judgment(
    judgment_id: str,
    annotator_id: str,
    *,
    source_locator: SourceLocator | None = None,
    registry_version: str = "ulm-synthetic-v1",
    guideline_version: str = "mapping-guideline-v1",
    expected_concept_id: str | None = "synthetic:morning-walk",
    evidence: VerifiedSourceEvidence | None = None,
    unknown_reason: UnknownReason | None = None,
) -> MappingJudgment:
    locator = source_locator or _locator()
    if evidence is None and expected_concept_id is not None:
        evidence = _verified_evidence(locator=locator)
    return MappingJudgment(
        mapping_judgment_id=judgment_id,
        example_id="example-1",
        annotator_id=annotator_id,
        review_state=AnnotationReviewState.SUBMITTED,
        source_locator=locator,
        registry_version=registry_version,
        guideline_version=guideline_version,
        expected_concept_id=expected_concept_id,
        evidence=evidence,
        unknown_reason=unknown_reason,
    )


class DatasetContractTests(unittest.TestCase):
    def test_expression_types_are_small_exclusive_and_include_unknown_other(self) -> None:
        self.assertEqual(ANNOTATION_SCHEMA_VERSION, "v05-annotation-v3")
        self.assertEqual(
            {item.value for item in ExpressionType},
            {"emotion", "intent", "preference", "fact", "other", "unknown"},
        )

    def test_evidence_locator_checks_exact_unnormalized_codepoint_span(self) -> None:
        text = "😀 prefers tea"
        evidence = _evidence(text)

        self.assertEqual(evidence.validate_against(text), "prefers")
        verified = evidence.verified_against(text)
        self.assertIsInstance(verified, VerifiedSourceEvidence)
        self.assertEqual(verified.evidence, evidence)
        self.assertIsNone(evidence.locator.source_time)
        self.assertEqual(evidence.locator.message_ordinal, 0)
        self.assertNotIn("source_release_id", {item.name for item in fields(SourceLocator)})
        with self.assertRaisesRegex(ValueError, "EVIDENCE_SOURCE_MISMATCH"):
            evidence.validate_against("😀 likes tea")
        with self.assertRaisesRegex(ValueError, "EVIDENCE_SPAN_INVALID"):
            SourceEvidence(
                locator=_locator(),
                start_offset=0, end_offset=0, source_text_sha256="a" * 64,
                span_sha256="b" * 64,
            )
        with self.assertRaisesRegex(ValueError, "EVIDENCE_MESSAGE_ORDINAL_INVALID"):
            SourceLocator(
                source_record_id="r", conversation_group_id="c", message_id="m",
                content_part_id="p", message_ordinal=-1, role="user", source_time=None,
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
        unknown = MachineCandidate(
            candidate_id="candidate-unknown", example_id="example-1", model_name="local-test",
            model_version="v1", state=CandidateState.SUGGESTED,
            expression_type=ExpressionType.UNKNOWN, confidence=0.5,
        )

        self.assertEqual(suggested.expression_type, ExpressionType.PREFERENCE)
        self.assertIsNone(abstained.expression_type)
        self.assertEqual(unknown.expression_type, ExpressionType.UNKNOWN)
        self.assertIs(unknown.state, CandidateState.SUGGESTED)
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
            source_locator=_locator(),
        )
        validate_independent_adjudication((first, second), pending)

        resolved = Adjudication(
            adjudication_id="adjudication-1", example_id="example-1",
            annotation_ids=(first.annotation_id, second.annotation_id),
            adjudicator_id="adjudicator-1", protocol_version="protocol-v1",
            review_state=AdjudicationReviewState.RESOLVED,
            source_locator=_locator(),
            expression_type=ExpressionType.PREFERENCE, evidence=_verified_evidence(),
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
            source_locator=_locator(),
        )

        with self.assertRaisesRegex(ValueError, "ADJUDICATION_REVIEW_MISMATCH"):
            validate_independent_adjudication((first, second), decision)

    def test_adjudication_requires_same_exact_source_locator(self) -> None:
        first = _annotation("annotation-1", "annotator-1")
        second_locator = _locator(message_id="message-2")
        second = _annotation("annotation-2", "annotator-2", source_locator=second_locator)
        decision = Adjudication(
            adjudication_id="adjudication-1", example_id="example-1",
            annotation_ids=(first.annotation_id, second.annotation_id),
            adjudicator_id="adjudicator-1", protocol_version="protocol-v1",
            review_state=AdjudicationReviewState.PENDING, source_locator=_locator(),
        )

        with self.assertRaisesRegex(ValueError, "ADJUDICATION_REVIEW_MISMATCH"):
            validate_independent_adjudication((first, second), decision)

        same_second = _annotation("annotation-2", "annotator-2")
        same_reviews_different_decision = Adjudication(
            adjudication_id="adjudication-2", example_id="example-1",
            annotation_ids=(first.annotation_id, same_second.annotation_id),
            adjudicator_id="adjudicator-1", protocol_version="protocol-v1",
            review_state=AdjudicationReviewState.PENDING,
            source_locator=_locator(message_id="message-3"),
        )
        with self.assertRaisesRegex(ValueError, "ADJUDICATION_REVIEW_MISMATCH"):
            validate_independent_adjudication(
                (first, same_second), same_reviews_different_decision,
            )

    def test_review_states_require_complete_submitted_or_resolved_labels(self) -> None:
        with self.assertRaisesRegex(ValueError, "SUBMITTED_ANNOTATION_INCOMPLETE"):
            HumanAnnotation(
                annotation_id="annotation-1", example_id="example-1", annotator_id="annotator-1",
                protocol_version="protocol-v1", review_state=AnnotationReviewState.SUBMITTED,
                source_locator=_locator(),
            )
        with self.assertRaisesRegex(ValueError, "RESOLVED_ADJUDICATION_INCOMPLETE"):
            Adjudication(
                adjudication_id="adjudication-1", example_id="example-1",
                annotation_ids=("annotation-1", "annotation-2"), adjudicator_id="adjudicator-1",
                protocol_version="protocol-v1", review_state=AdjudicationReviewState.RESOLVED,
                source_locator=_locator(),
            )

    def test_unknown_requires_locator_and_reason_but_not_positive_span(self) -> None:
        unknown = HumanAnnotation(
            annotation_id="annotation-unknown", example_id="example-unknown",
            annotator_id="annotator-1", protocol_version="protocol-v1",
            review_state=AnnotationReviewState.SUBMITTED, source_locator=_locator("assistant"),
            expression_type=ExpressionType.UNKNOWN,
            unknown_reason=UnknownReason.INSUFFICIENT_EVIDENCE,
        )
        self.assertIsNone(unknown.evidence)

        with self.assertRaisesRegex(ValueError, "UNKNOWN_REASON_REQUIRED"):
            HumanAnnotation(
                annotation_id="annotation-no-reason", example_id="example-unknown",
                annotator_id="annotator-1", protocol_version="protocol-v1",
                review_state=AnnotationReviewState.SUBMITTED, source_locator=_locator(),
                expression_type=ExpressionType.UNKNOWN,
            )

        custom_reason = HumanAnnotation(
            annotation_id="annotation-custom-reason", example_id="example-unknown",
            annotator_id="annotator-1", protocol_version="protocol-v1",
            review_state=AnnotationReviewState.SUBMITTED, source_locator=_locator(),
            expression_type=ExpressionType.UNKNOWN,
            unknown_reason="The short message does not identify the subject.",
        )
        self.assertEqual(custom_reason.unknown_reason, "The short message does not identify the subject.")

        for blank_reason in ("", "  \t\n"):
            with self.subTest(reason=repr(blank_reason)):
                with self.assertRaisesRegex(ValueError, "ANNOTATION_UNKNOWN_REASON_INVALID"):
                    HumanAnnotation(
                        annotation_id="annotation-blank-reason", example_id="example-unknown",
                        annotator_id="annotator-1", protocol_version="protocol-v1",
                        review_state=AnnotationReviewState.SUBMITTED, source_locator=_locator(),
                        expression_type=ExpressionType.UNKNOWN, unknown_reason=blank_reason,
                    )

    def test_ambiguous_unknown_text_is_context_only(self) -> None:
        locator = _locator()
        context_only = HumanAnnotation(
            annotation_id="annotation-context", example_id="example-unknown",
            annotator_id="annotator-1", protocol_version="protocol-v1",
            review_state=AnnotationReviewState.SUBMITTED, source_locator=locator,
            expression_type=ExpressionType.UNKNOWN,
            evidence=_verified_evidence(locator=locator, purpose=EvidencePurpose.CONTEXT_ONLY),
            unknown_reason=UnknownReason.AMBIGUOUS_EXPRESSION,
        )
        self.assertIs(context_only.evidence.evidence.purpose, EvidencePurpose.CONTEXT_ONLY)

        with self.assertRaisesRegex(ValueError, "UNKNOWN_EVIDENCE_MUST_BE_CONTEXT_ONLY"):
            HumanAnnotation(
                annotation_id="annotation-supporting", example_id="example-unknown",
                annotator_id="annotator-1", protocol_version="protocol-v1",
                review_state=AnnotationReviewState.SUBMITTED, source_locator=locator,
                expression_type=ExpressionType.UNKNOWN, evidence=_verified_evidence(locator=locator),
                unknown_reason=UnknownReason.AMBIGUOUS_EXPRESSION,
            )

    def test_positive_labels_require_exact_supporting_user_evidence(self) -> None:
        assistant_locator = _locator("assistant")
        with self.assertRaisesRegex(ValueError, "POSITIVE_EVIDENCE_MUST_BE_USER_AUTHORED"):
            HumanAnnotation(
                annotation_id="annotation-assistant", example_id="example-1",
                annotator_id="annotator-1", protocol_version="protocol-v1",
                review_state=AnnotationReviewState.SUBMITTED,
                source_locator=assistant_locator, expression_type=ExpressionType.FACT,
                evidence=_verified_evidence(locator=assistant_locator),
            )

        with self.assertRaisesRegex(ValueError, "ANNOTATION_EVIDENCE_INVALID"):
            HumanAnnotation(
                annotation_id="annotation-unverified", example_id="example-1",
                annotator_id="annotator-1", protocol_version="protocol-v1",
                review_state=AnnotationReviewState.SUBMITTED, source_locator=_locator(),
                expression_type=ExpressionType.FACT, evidence=_evidence(),
            )

        with self.assertRaisesRegex(ValueError, "POSITIVE_EVIDENCE_MUST_SUPPORT_LABEL"):
            HumanAnnotation(
                annotation_id="annotation-context", example_id="example-1",
                annotator_id="annotator-1", protocol_version="protocol-v1",
                review_state=AnnotationReviewState.SUBMITTED, source_locator=_locator(),
                expression_type=ExpressionType.FACT,
                evidence=_verified_evidence(purpose=EvidencePurpose.CONTEXT_ONLY),
            )

    def test_resolved_adjudication_enforces_user_authored_evidence(self) -> None:
        assistant_locator = _locator("assistant")
        with self.assertRaisesRegex(ValueError, "POSITIVE_EVIDENCE_MUST_BE_USER_AUTHORED"):
            Adjudication(
                adjudication_id="adjudication-assistant", example_id="example-1",
                annotation_ids=("annotation-1", "annotation-2"),
                adjudicator_id="adjudicator-1", protocol_version="protocol-v1",
                review_state=AdjudicationReviewState.RESOLVED,
                source_locator=assistant_locator, expression_type=ExpressionType.INTENT,
                evidence=_verified_evidence(locator=assistant_locator),
            )

    def test_unknown_adjudication_uses_reason_and_locator_without_positive_span(self) -> None:
        decision = Adjudication(
            adjudication_id="adjudication-unknown", example_id="example-unknown",
            annotation_ids=("annotation-1", "annotation-2"),
            adjudicator_id="adjudicator-1", protocol_version="protocol-v1",
            review_state=AdjudicationReviewState.RESOLVED,
            source_locator=_locator("assistant"), expression_type=ExpressionType.UNKNOWN,
            unknown_reason=UnknownReason.AMBIGUOUS_EXPRESSION,
        )

        self.assertIsNone(decision.evidence)
        self.assertIs(decision.expression_type, ExpressionType.UNKNOWN)

    def test_mapping_judgments_are_separate_and_preserve_opaque_target_ids(self) -> None:
        judgment = _mapping_judgment("mapping-1", "annotator-1")
        self.assertEqual(judgment.expected_concept_id, "synthetic:morning-walk")
        self.assertNotIsInstance(judgment, HumanAnnotation)

        uri_id = "https://ul.example/concepts/morning-walk?v=1"
        uri_judgment = _mapping_judgment("mapping-uri", "annotator-1", expected_concept_id=uri_id)
        self.assertEqual(uri_judgment.expected_concept_id, uri_id)

        with self.assertRaisesRegex(ValueError, "MAPPING_CONCEPT_ID_INVALID"):
            _mapping_judgment(
                "mapping-empty", "annotator-1", expected_concept_id="",
            )
        with self.assertRaisesRegex(ValueError, "MAPPING_CONCEPT_ID_INVALID"):
            _mapping_judgment(
                "mapping-too-long", "annotator-1", expected_concept_id="x" * 513,
            )
        with self.assertRaisesRegex(ValueError, "MAPPING_POSITIVE_EVIDENCE_MUST_BE_USER_AUTHORED"):
            _mapping_judgment(
                "mapping-assistant", "annotator-1", source_locator=_locator("assistant"),
            )

    def test_unknown_mapping_judgment_requires_reason_and_only_context_citation(self) -> None:
        unknown = _mapping_judgment(
            "mapping-unknown", "annotator-1", expected_concept_id=None,
            unknown_reason=UnknownReason.INSUFFICIENT_EVIDENCE,
        )
        self.assertIsNone(unknown.evidence)

        locator = _locator()
        ambiguous = _mapping_judgment(
            "mapping-ambiguous", "annotator-1", source_locator=locator,
            expected_concept_id=None, unknown_reason=UnknownReason.AMBIGUOUS_EXPRESSION,
            evidence=_verified_evidence(locator=locator, purpose=EvidencePurpose.CONTEXT_ONLY),
        )
        self.assertIs(ambiguous.evidence.evidence.purpose, EvidencePurpose.CONTEXT_ONLY)

        with self.assertRaisesRegex(ValueError, "MAPPING_UNKNOWN_REASON_REQUIRED"):
            _mapping_judgment("mapping-no-reason", "annotator-1", expected_concept_id=None)

        custom_reason = _mapping_judgment(
            "mapping-custom-reason", "annotator-1", expected_concept_id=None,
            unknown_reason="The utterance is too vague to map.",
        )
        self.assertEqual(custom_reason.unknown_reason, "The utterance is too vague to map.")

        for blank_reason in ("", " \t"):
            with self.subTest(reason=repr(blank_reason)):
                with self.assertRaisesRegex(ValueError, "MAPPING_JUDGMENT_UNKNOWN_REASON_INVALID"):
                    _mapping_judgment(
                        "mapping-blank-reason", "annotator-1", expected_concept_id=None,
                        unknown_reason=blank_reason,
                    )

        with self.assertRaisesRegex(ValueError, "MAPPING_UNKNOWN_EVIDENCE_MUST_BE_CONTEXT_ONLY"):
            _mapping_judgment(
                "mapping-supporting", "annotator-1", expected_concept_id=None,
                unknown_reason=UnknownReason.AMBIGUOUS_EXPRESSION,
                evidence=_verified_evidence(),
            )

    def test_mapping_adjudication_binds_two_independent_versioned_judgments(self) -> None:
        first = _mapping_judgment("mapping-1", "annotator-1")
        second = _mapping_judgment("mapping-2", "annotator-2")
        pending = MappingAdjudication(
            mapping_adjudication_id="mapping-adjudication-1", example_id="example-1",
            mapping_judgment_ids=(first.mapping_judgment_id, second.mapping_judgment_id),
            adjudicator_id="adjudicator-1", review_state=AdjudicationReviewState.PENDING,
            source_locator=_locator(), registry_version="ulm-synthetic-v1",
            guideline_version="mapping-guideline-v1",
        )
        validate_independent_mapping_adjudication((first, second), pending)

        resolved = MappingAdjudication(
            mapping_adjudication_id="mapping-adjudication-1", example_id="example-1",
            mapping_judgment_ids=(first.mapping_judgment_id, second.mapping_judgment_id),
            adjudicator_id="adjudicator-1", review_state=AdjudicationReviewState.RESOLVED,
            source_locator=_locator(), registry_version="ulm-synthetic-v1",
            guideline_version="mapping-guideline-v1", expected_concept_id="synthetic:morning-walk",
            evidence=_verified_evidence(),
        )
        validate_independent_mapping_adjudication((first, second), resolved)

        mismatched = MappingAdjudication(
            mapping_adjudication_id="mapping-adjudication-2", example_id="example-1",
            mapping_judgment_ids=(first.mapping_judgment_id, second.mapping_judgment_id),
            adjudicator_id="adjudicator-1", review_state=AdjudicationReviewState.PENDING,
            source_locator=_locator(), registry_version="ulm-synthetic-v2",
            guideline_version="mapping-guideline-v1",
        )
        with self.assertRaisesRegex(ValueError, "MAPPING_ADJUDICATION_REVIEW_MISMATCH"):
            validate_independent_mapping_adjudication((first, second), mismatched)

        unknown_resolution = MappingAdjudication(
            mapping_adjudication_id="mapping-adjudication-unknown", example_id="example-1",
            mapping_judgment_ids=(first.mapping_judgment_id, second.mapping_judgment_id),
            adjudicator_id="adjudicator-1", review_state=AdjudicationReviewState.RESOLVED,
            source_locator=_locator(), registry_version="ulm-synthetic-v1",
            guideline_version="mapping-guideline-v1", expected_concept_id=None,
            unknown_reason=UnknownReason.INSUFFICIENT_EVIDENCE,
        )
        validate_independent_mapping_adjudication((first, second), unknown_resolution)

        mismatched_guideline = MappingAdjudication(
            mapping_adjudication_id="mapping-adjudication-guideline", example_id="example-1",
            mapping_judgment_ids=(first.mapping_judgment_id, second.mapping_judgment_id),
            adjudicator_id="adjudicator-1", review_state=AdjudicationReviewState.PENDING,
            source_locator=_locator(), registry_version="ulm-synthetic-v1",
            guideline_version="mapping-guideline-v2",
        )
        with self.assertRaisesRegex(ValueError, "MAPPING_ADJUDICATION_REVIEW_MISMATCH"):
            validate_independent_mapping_adjudication((first, second), mismatched_guideline)

        mismatched_locator = MappingAdjudication(
            mapping_adjudication_id="mapping-adjudication-locator", example_id="example-1",
            mapping_judgment_ids=(first.mapping_judgment_id, second.mapping_judgment_id),
            adjudicator_id="adjudicator-1", review_state=AdjudicationReviewState.PENDING,
            source_locator=_locator(message_id="message-2"), registry_version="ulm-synthetic-v1",
            guideline_version="mapping-guideline-v1",
        )
        with self.assertRaisesRegex(ValueError, "MAPPING_ADJUDICATION_REVIEW_MISMATCH"):
            validate_independent_mapping_adjudication((first, second), mismatched_locator)


if __name__ == "__main__":
    unittest.main()
