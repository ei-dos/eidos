"""Typed, versioned contracts for synthetic evaluation examples."""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
import hashlib
import re


ANNOTATION_SCHEMA_VERSION = "v05-annotation-v3"
_SHA256 = re.compile(r"[0-9a-f]{64}\Z")


class ExpressionType(StrEnum):
    """Mutually exclusive synthetic coverage labels for one atomic expression.

    Split separable expressions into distinct examples; no type has priority
    over another. ``FACT`` means a self-reported fact, not verified truth.
    ``UNKNOWN`` means evidence is insufficient; model abstention is separate.
    """

    EMOTION = "emotion"
    INTENT = "intent"
    PREFERENCE = "preference"
    FACT = "fact"
    OTHER = "other"
    UNKNOWN = "unknown"


class AnnotationReviewState(StrEnum):
    DRAFT = "draft"
    SUBMITTED = "submitted"
    WITHDRAWN = "withdrawn"


class AdjudicationReviewState(StrEnum):
    PENDING = "pending"
    RESOLVED = "resolved"


@dataclass(frozen=True, slots=True)
class SourceLocator:
    """Source identity locator; release identity lives in the release manifest."""

    source_record_id: str
    conversation_group_id: str
    message_id: str
    content_part_id: str
    message_ordinal: int
    role: str
    source_time: str | None

    def __post_init__(self) -> None:
        for value in (
            self.source_record_id,
            self.conversation_group_id,
            self.message_id,
            self.content_part_id,
            self.role,
        ):
            if not isinstance(value, str) or not value:
                raise ValueError("EVIDENCE_LOCATOR_INVALID")
        if not _is_offset(self.message_ordinal):
            raise ValueError("EVIDENCE_MESSAGE_ORDINAL_INVALID")
        if self.source_time is not None and not isinstance(self.source_time, str):
            raise ValueError("EVIDENCE_TIME_INVALID")


class EvidencePurpose(StrEnum):
    SUPPORTING = "supporting"
    CONTEXT_ONLY = "context_only"


class UnknownReason(StrEnum):
    INSUFFICIENT_EVIDENCE = "insufficient_evidence"
    AMBIGUOUS_EXPRESSION = "ambiguous_expression"


@dataclass(frozen=True, slots=True)
class SourceEvidence:
    """Exact half-open span associated with a locator.

    Offsets count Unicode code points in the exact unnormalized content part.
    Ambiguous text attached to an unknown label must be ``CONTEXT_ONLY``.
    """

    locator: SourceLocator
    start_offset: int
    end_offset: int
    source_text_sha256: str
    span_sha256: str
    purpose: EvidencePurpose = EvidencePurpose.SUPPORTING

    def __post_init__(self) -> None:
        if not isinstance(self.locator, SourceLocator):
            raise ValueError("EVIDENCE_LOCATOR_INVALID")
        if (
            not _is_offset(self.start_offset)
            or not _is_offset(self.end_offset)
            or self.end_offset <= self.start_offset
        ):
            raise ValueError("EVIDENCE_SPAN_INVALID")
        if not _valid_sha256(self.source_text_sha256) or not _valid_sha256(self.span_sha256):
            raise ValueError("EVIDENCE_CHECKSUM_INVALID")
        if not isinstance(self.purpose, EvidencePurpose):
            raise ValueError("EVIDENCE_PURPOSE_INVALID")

    def validate_against(self, source_text: str) -> str:
        """Verify offsets and both checksums against exact unnormalized text."""
        if not isinstance(source_text, str):
            raise ValueError("EVIDENCE_SOURCE_INVALID")
        span = source_text[self.start_offset:self.end_offset]
        if (
            self.end_offset > len(source_text)
            or _hash(source_text) != self.source_text_sha256
            or _hash(span) != self.span_sha256
        ):
            raise ValueError("EVIDENCE_SOURCE_MISMATCH")
        return span

    def verified_against(self, source_text: str) -> VerifiedSourceEvidence:
        """Return an evidence marker only after exact source text validation."""
        self.validate_against(source_text)
        return VerifiedSourceEvidence._from_validated(self)


@dataclass(frozen=True, slots=True, init=False)
class VerifiedSourceEvidence:
    """Evidence that has been round-tripped against its exact source text."""

    evidence: SourceEvidence

    @classmethod
    def _from_validated(cls, evidence: SourceEvidence) -> VerifiedSourceEvidence:
        if not isinstance(evidence, SourceEvidence):
            raise ValueError("VERIFIED_EVIDENCE_INVALID")
        instance = object.__new__(cls)
        object.__setattr__(instance, "evidence", evidence)
        return instance


@dataclass(frozen=True, slots=True)
class ModelInput:
    """Only information visible to a model; contains no gold label or locator."""

    example_id: str
    source_text: str
    role: str
    locale: str | None
    source_time: str | None

    def __post_init__(self) -> None:
        if not isinstance(self.example_id, str) or not self.example_id:
            raise ValueError("MODEL_INPUT_ID_INVALID")
        if not isinstance(self.source_text, str) or not self.source_text:
            raise ValueError("MODEL_INPUT_TEXT_INVALID")
        if not isinstance(self.role, str) or not self.role:
            raise ValueError("MODEL_INPUT_ROLE_INVALID")
        if self.locale is not None and not isinstance(self.locale, str):
            raise ValueError("MODEL_INPUT_LOCALE_INVALID")
        if self.source_time is not None and not isinstance(self.source_time, str):
            raise ValueError("MODEL_INPUT_TIME_INVALID")


def _is_offset(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


def _valid_sha256(value: object) -> bool:
    return isinstance(value, str) and _SHA256.fullmatch(value) is not None


def _hash(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()
