"""Separate machine suggestions, human labels, and adjudicated outcomes."""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
import math

from eidos.dataset.contracts import (
    AdjudicationReviewState,
    AnnotationReviewState,
    ExpressionType,
    SourceEvidence,
)


class CandidateState(StrEnum):
    SUGGESTED = "suggested"
    ABSTAINED = "abstained"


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
    expression_type: ExpressionType | None = None
    evidence: SourceEvidence | None = None

    def __post_init__(self) -> None:
        for value in (self.annotation_id, self.example_id, self.annotator_id, self.protocol_version):
            if not isinstance(value, str) or not value:
                raise ValueError("ANNOTATION_METADATA_INVALID")
        if not isinstance(self.review_state, AnnotationReviewState):
            raise ValueError("ANNOTATION_REVIEW_STATE_INVALID")
        if self.expression_type is not None and not isinstance(self.expression_type, ExpressionType):
            raise ValueError("ANNOTATION_LABEL_INVALID")
        if self.evidence is not None and not isinstance(self.evidence, SourceEvidence):
            raise ValueError("ANNOTATION_EVIDENCE_INVALID")
        if self.review_state is AnnotationReviewState.SUBMITTED and (
            self.expression_type is None or self.evidence is None
        ):
            raise ValueError("SUBMITTED_ANNOTATION_INCOMPLETE")


@dataclass(frozen=True, slots=True)
class Adjudication:
    """A separate resolution that references, but does not overwrite, reviews."""

    adjudication_id: str
    example_id: str
    annotation_ids: tuple[str, str]
    adjudicator_id: str
    protocol_version: str
    review_state: AdjudicationReviewState
    expression_type: ExpressionType | None = None
    evidence: SourceEvidence | None = None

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
        if self.expression_type is not None and not isinstance(self.expression_type, ExpressionType):
            raise ValueError("ADJUDICATION_LABEL_INVALID")
        if self.evidence is not None and not isinstance(self.evidence, SourceEvidence):
            raise ValueError("ADJUDICATION_EVIDENCE_INVALID")
        if self.review_state is AdjudicationReviewState.PENDING:
            if self.expression_type is not None or self.evidence is not None:
                raise ValueError("PENDING_ADJUDICATION_HAS_OUTCOME")
        elif self.expression_type is None or self.evidence is None:
            raise ValueError("RESOLVED_ADJUDICATION_INCOMPLETE")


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
        or first.annotation_id == second.annotation_id
        or first.annotator_id == second.annotator_id
        or first.protocol_version != second.protocol_version
        or adjudication.protocol_version != first.protocol_version
        or adjudication.annotation_ids != (first.annotation_id, second.annotation_id)
    ):
        raise ValueError("ADJUDICATION_REVIEW_MISMATCH")
