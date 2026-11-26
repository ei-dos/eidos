"""Separate machine suggestions, human labels, and adjudicated outcomes."""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
import math

from eidos.dataset.contracts import (
    AdjudicationReviewState,
    AnnotationReviewState,
    EvidencePurpose,
    ExpressionType,
    SourceLocator,
    SourceEvidence,
    VerifiedSourceEvidence,
)


class CandidateState(StrEnum):
    SUGGESTED = "suggested"
    ABSTAINED = "abstained"


_MAX_CONCEPT_ID_LENGTH = 512
_MAX_UNKNOWN_REASON_LENGTH = 512


@dataclass(frozen=True, slots=True)
class MachineCandidate:
    """Untrusted model output; never a human or gold annotation."""

    candidate_id: str
    example_id: str
    model_name: str
    model_version: str
    state: CandidateState
    expression_type: ExpressionType | None
    confidence: float | None
    suggested_evidence: SourceEvidence | None = None

    def __post_init__(self) -> None:
        for value in (self.candidate_id, self.example_id, self.model_name, self.model_version):
            if not isinstance(value, str) or not value:
                raise ValueError("MACHINE_CANDIDATE_METADATA_INVALID")
        if not isinstance(self.state, CandidateState):
            raise ValueError("MACHINE_CANDIDATE_STATE_INVALID")
        if self.state is CandidateState.ABSTAINED:
            if self.expression_type is not None or self.confidence is not None:
                raise ValueError("MACHINE_ABSTENTION_INVALID")
        else:
            if not isinstance(self.expression_type, ExpressionType):
                raise ValueError("MACHINE_LABEL_INVALID")
            if (
                not isinstance(self.confidence, (int, float))
                or isinstance(self.confidence, bool)
                or not 0 <= self.confidence <= 1
                or not math.isfinite(self.confidence)
            ):
                raise ValueError("MACHINE_CONFIDENCE_INVALID")
        if self.suggested_evidence is not None and not isinstance(self.suggested_evidence, SourceEvidence):
            raise ValueError("MACHINE_EVIDENCE_INVALID")


@dataclass(frozen=True, slots=True)
class HumanAnnotation:
    """One annotator's independent review record."""

    annotation_id: str
    example_id: str
    annotator_id: str
    protocol_version: str
    review_state: AnnotationReviewState
    source_locator: SourceLocator
    expression_type: ExpressionType | None = None
    evidence: VerifiedSourceEvidence | None = None
    unknown_reason: str | None = None

    def __post_init__(self) -> None:
        for value in (self.annotation_id, self.example_id, self.annotator_id, self.protocol_version):
            if not isinstance(value, str) or not value:
                raise ValueError("ANNOTATION_METADATA_INVALID")
        if not isinstance(self.review_state, AnnotationReviewState):
            raise ValueError("ANNOTATION_REVIEW_STATE_INVALID")
        if not isinstance(self.source_locator, SourceLocator):
            raise ValueError("ANNOTATION_LOCATOR_REQUIRED")
        if self.expression_type is not None and not isinstance(self.expression_type, ExpressionType):
            raise ValueError("ANNOTATION_LABEL_INVALID")
        if self.evidence is not None and not isinstance(self.evidence, VerifiedSourceEvidence):
            raise ValueError("ANNOTATION_EVIDENCE_INVALID")
        _validate_unknown_reason(self.unknown_reason, "ANNOTATION_UNKNOWN_REASON_INVALID")
        if self.evidence is not None and self.evidence.evidence.locator != self.source_locator:
            raise ValueError("ANNOTATION_EVIDENCE_LOCATOR_MISMATCH")
        if self.review_state is AnnotationReviewState.SUBMITTED:
            _validate_labeled_outcome(
                self.expression_type, self.source_locator, self.evidence, self.unknown_reason,
                "SUBMITTED_ANNOTATION_INCOMPLETE",
            )


@dataclass(frozen=True, slots=True)
class Adjudication:
    """A separate resolution that references, but does not overwrite, reviews."""

    adjudication_id: str
    example_id: str
    annotation_ids: tuple[str, str]
    adjudicator_id: str
    protocol_version: str
    review_state: AdjudicationReviewState
    source_locator: SourceLocator
    expression_type: ExpressionType | None = None
    evidence: VerifiedSourceEvidence | None = None
    unknown_reason: str | None = None

    def __post_init__(self) -> None:
        for value in (self.adjudication_id, self.example_id, self.adjudicator_id, self.protocol_version):
            if not isinstance(value, str) or not value:
                raise ValueError("ADJUDICATION_METADATA_INVALID")
        if (
            not isinstance(self.annotation_ids, tuple)
            or len(self.annotation_ids) != 2
            or any(not isinstance(value, str) or not value for value in self.annotation_ids)
            or self.annotation_ids[0] == self.annotation_ids[1]
        ):
            raise ValueError("ADJUDICATION_ANNOTATIONS_INVALID")
        if not isinstance(self.review_state, AdjudicationReviewState):
            raise ValueError("ADJUDICATION_REVIEW_STATE_INVALID")
        if not isinstance(self.source_locator, SourceLocator):
            raise ValueError("ADJUDICATION_LOCATOR_REQUIRED")
        if self.expression_type is not None and not isinstance(self.expression_type, ExpressionType):
            raise ValueError("ADJUDICATION_LABEL_INVALID")
        if self.evidence is not None and not isinstance(self.evidence, VerifiedSourceEvidence):
            raise ValueError("ADJUDICATION_EVIDENCE_INVALID")
        _validate_unknown_reason(self.unknown_reason, "ADJUDICATION_UNKNOWN_REASON_INVALID")
        if self.evidence is not None and self.evidence.evidence.locator != self.source_locator:
            raise ValueError("ADJUDICATION_EVIDENCE_LOCATOR_MISMATCH")
        if self.review_state is AdjudicationReviewState.PENDING:
            if self.expression_type is not None or self.evidence is not None or self.unknown_reason is not None:
                raise ValueError("PENDING_ADJUDICATION_HAS_OUTCOME")
        else:
            _validate_labeled_outcome(
                self.expression_type, self.source_locator, self.evidence, self.unknown_reason,
                "RESOLVED_ADJUDICATION_INCOMPLETE",
            )


@dataclass(frozen=True, slots=True)
class MappingJudgment:
    """One annotator's independent expected-concept judgment."""

    mapping_judgment_id: str
    example_id: str
    annotator_id: str
    review_state: AnnotationReviewState
    source_locator: SourceLocator
    registry_version: str
    guideline_version: str
    expected_concept_id: str | None
    evidence: VerifiedSourceEvidence | None = None
    unknown_reason: str | None = None

    def __post_init__(self) -> None:
        _validate_mapping_metadata(
            self.mapping_judgment_id, self.example_id, self.annotator_id,
            self.source_locator, self.registry_version, self.guideline_version,
            self.review_state, AnnotationReviewState,
        )
        _validate_mapping_outcome(
            self.expected_concept_id, self.source_locator, self.evidence, self.unknown_reason,
            required=self.review_state is AnnotationReviewState.SUBMITTED,
        )


@dataclass(frozen=True, slots=True)
class MappingAdjudication:
    """Separate expected-concept resolution linking two independent judgments."""

    mapping_adjudication_id: str
    example_id: str
    mapping_judgment_ids: tuple[str, str]
    adjudicator_id: str
    review_state: AdjudicationReviewState
    source_locator: SourceLocator
    registry_version: str
    guideline_version: str
    expected_concept_id: str | None = None
    evidence: VerifiedSourceEvidence | None = None
    unknown_reason: str | None = None

    def __post_init__(self) -> None:
        if (
            not isinstance(self.mapping_judgment_ids, tuple)
            or len(self.mapping_judgment_ids) != 2
            or any(not isinstance(value, str) or not value for value in self.mapping_judgment_ids)
            or self.mapping_judgment_ids[0] == self.mapping_judgment_ids[1]
        ):
            raise ValueError("MAPPING_ADJUDICATION_JUDGMENTS_INVALID")
        _validate_mapping_metadata(
            self.mapping_adjudication_id, self.example_id, self.adjudicator_id,
            self.source_locator, self.registry_version, self.guideline_version,
            self.review_state, AdjudicationReviewState,
        )
        if self.review_state is AdjudicationReviewState.PENDING:
            if self.expected_concept_id is not None or self.evidence is not None or self.unknown_reason is not None:
                raise ValueError("PENDING_MAPPING_ADJUDICATION_HAS_OUTCOME")
        else:
            _validate_mapping_outcome(
                self.expected_concept_id, self.source_locator, self.evidence, self.unknown_reason,
                required=True,
            )


def validate_independent_mapping_adjudication(
    judgments: tuple[MappingJudgment, MappingJudgment],
    adjudication: MappingAdjudication,
) -> None:
    """Bind adjudication to two submitted, independent judgments of one item."""
    if (
        not isinstance(adjudication, MappingAdjudication)
        or not isinstance(judgments, tuple)
        or len(judgments) != 2
        or not all(isinstance(item, MappingJudgment) for item in judgments)
    ):
        raise ValueError("MAPPING_ADJUDICATION_INPUT_INVALID")
    first, second = judgments
    if (
        first.review_state is not AnnotationReviewState.SUBMITTED
        or second.review_state is not AnnotationReviewState.SUBMITTED
        or first.example_id != second.example_id
        or first.example_id != adjudication.example_id
        or first.source_locator != second.source_locator
        or first.source_locator != adjudication.source_locator
        or first.registry_version != second.registry_version
        or first.registry_version != adjudication.registry_version
        or first.guideline_version != second.guideline_version
        or first.guideline_version != adjudication.guideline_version
        or first.mapping_judgment_id == second.mapping_judgment_id
        or first.annotator_id == second.annotator_id
        or adjudication.mapping_judgment_ids != (first.mapping_judgment_id, second.mapping_judgment_id)
    ):
        raise ValueError("MAPPING_ADJUDICATION_REVIEW_MISMATCH")


def validate_independent_adjudication(
    annotations: tuple[HumanAnnotation, HumanAnnotation],
    adjudication: Adjudication,
) -> None:
    """Check that a resolution references two submitted, independent reviews."""
    if not isinstance(adjudication, Adjudication) or not isinstance(annotations, tuple) or len(annotations) != 2:
        raise ValueError("ADJUDICATION_INPUT_INVALID")
    first, second = annotations
    if not isinstance(first, HumanAnnotation) or not isinstance(second, HumanAnnotation):
        raise ValueError("ADJUDICATION_INPUT_INVALID")
    if (
        first.review_state is not AnnotationReviewState.SUBMITTED
        or second.review_state is not AnnotationReviewState.SUBMITTED
        or first.example_id != second.example_id
        or first.example_id != adjudication.example_id
        or first.source_locator != second.source_locator
        or first.source_locator != adjudication.source_locator
        or first.annotation_id == second.annotation_id
        or first.annotator_id == second.annotator_id
        or first.protocol_version != second.protocol_version
        or adjudication.protocol_version != first.protocol_version
        or adjudication.annotation_ids != (first.annotation_id, second.annotation_id)
    ):
        raise ValueError("ADJUDICATION_REVIEW_MISMATCH")


def _validate_labeled_outcome(
    expression_type: ExpressionType | None,
    source_locator: SourceLocator,
    evidence: VerifiedSourceEvidence | None,
    unknown_reason: str | None,
    incomplete_error: str,
) -> None:
    if expression_type is None:
        raise ValueError(incomplete_error)
    if expression_type is ExpressionType.UNKNOWN:
        if unknown_reason is None:
            raise ValueError("UNKNOWN_REASON_REQUIRED")
        if evidence is not None and evidence.evidence.purpose is not EvidencePurpose.CONTEXT_ONLY:
            raise ValueError("UNKNOWN_EVIDENCE_MUST_BE_CONTEXT_ONLY")
        return
    if unknown_reason is not None:
        raise ValueError("UNKNOWN_REASON_ON_POSITIVE_LABEL")
    if evidence is None:
        raise ValueError(incomplete_error)
    if evidence.evidence.purpose is not EvidencePurpose.SUPPORTING:
        raise ValueError("POSITIVE_EVIDENCE_MUST_SUPPORT_LABEL")
    if source_locator.role != "user":
        raise ValueError("POSITIVE_EVIDENCE_MUST_BE_USER_AUTHORED")


def _validate_mapping_metadata(
    record_id: str,
    example_id: str,
    reviewer_id: str,
    source_locator: SourceLocator,
    registry_version: str,
    guideline_version: str,
    review_state: AnnotationReviewState | AdjudicationReviewState,
    review_state_type: type[AnnotationReviewState] | type[AdjudicationReviewState],
) -> None:
    for value in (record_id, example_id, reviewer_id, registry_version, guideline_version):
        if not isinstance(value, str) or not value:
            raise ValueError("MAPPING_JUDGMENT_METADATA_INVALID")
    if not isinstance(source_locator, SourceLocator):
        raise ValueError("MAPPING_JUDGMENT_LOCATOR_REQUIRED")
    if not isinstance(review_state, review_state_type):
        raise ValueError("MAPPING_JUDGMENT_REVIEW_STATE_INVALID")


def _validate_mapping_outcome(
    expected_concept_id: str | None,
    source_locator: SourceLocator,
    evidence: VerifiedSourceEvidence | None,
    unknown_reason: str | None,
    *,
    required: bool,
) -> None:
    if evidence is not None and not isinstance(evidence, VerifiedSourceEvidence):
        raise ValueError("MAPPING_JUDGMENT_EVIDENCE_INVALID")
    if evidence is not None and evidence.evidence.locator != source_locator:
        raise ValueError("MAPPING_JUDGMENT_EVIDENCE_LOCATOR_MISMATCH")
    _validate_unknown_reason(unknown_reason, "MAPPING_JUDGMENT_UNKNOWN_REASON_INVALID")
    if expected_concept_id is None:
        if not required and unknown_reason is None and evidence is None:
            return
        if unknown_reason is None:
            raise ValueError("MAPPING_UNKNOWN_REASON_REQUIRED")
        if evidence is not None and evidence.evidence.purpose is not EvidencePurpose.CONTEXT_ONLY:
            raise ValueError("MAPPING_UNKNOWN_EVIDENCE_MUST_BE_CONTEXT_ONLY")
        return
    if (
        not isinstance(expected_concept_id, str)
        or not expected_concept_id
        or len(expected_concept_id) > _MAX_CONCEPT_ID_LENGTH
    ):
        raise ValueError("MAPPING_CONCEPT_ID_INVALID")
    if unknown_reason is not None:
        raise ValueError("MAPPING_UNKNOWN_REASON_ON_POSITIVE")
    if evidence is None:
        if required:
            raise ValueError("MAPPING_POSITIVE_EVIDENCE_REQUIRED")
        return
    if evidence.evidence.purpose is not EvidencePurpose.SUPPORTING:
        raise ValueError("MAPPING_POSITIVE_EVIDENCE_MUST_SUPPORT")
    if source_locator.role != "user":
        raise ValueError("MAPPING_POSITIVE_EVIDENCE_MUST_BE_USER_AUTHORED")


def _validate_unknown_reason(reason: str | None, error_code: str) -> None:
    if reason is not None and (
        not isinstance(reason, str)
        or not reason.strip()
        or len(reason) > _MAX_UNKNOWN_REASON_LENGTH
    ):
        raise ValueError(error_code)
