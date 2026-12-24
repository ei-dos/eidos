"""Canonical HLM observations and source-context contracts; no resolver logic."""
from dataclasses import dataclass
from typing import Literal, TypeAlias

Decision: TypeAlias = Literal["mapped", "broader", "abstain"]


@dataclass(frozen=True, slots=True)
class HLMResolution:
    """Canonical HLM result for eligible user-authored evidence."""

    resolution_id: str
    evidence_id: str
    catalog_version: str
    resolver_version: str
    decision: Decision
    concept_id: str | None
    candidate_ids: tuple[str, ...]
    reason_code: str
    confidence: None = None


@dataclass(frozen=True, slots=True)
class HLMExclusion:
    """Pre-resolution exclusion; it is not an HLM decision or mapping."""

    evidence_id: str
    catalog_version: str
    resolver_version: str
    reason_code: str


ResolverResult: TypeAlias = HLMResolution | HLMExclusion


@dataclass(frozen=True, slots=True)
class EvidenceContext:
    """Source facts that an embedding cannot establish from similarity.

    Source time is deliberately independent of ingestion time and may be None.
    The caller must derive these facts from validated source evidence; a vector
    search result is never a substitute for this record.
    """

    speaker: str
    observation_type: str
    attributed_speaker: str | None = None
    user_adopted: bool = False
    adoption_context: str | None = None
    negated: bool = False
    uncertain: bool = False
    conflicting: bool = False
    source_time_utc: str | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.speaker, str) or not self.speaker.strip():
            raise ValueError("source speaker is required")
        if not isinstance(self.observation_type, str) or not self.observation_type.strip():
            raise ValueError("observation type is required")
        if self.user_adopted and (
            not self.attributed_speaker or not self.adoption_context
        ):
            raise ValueError("quote adoption requires speaker attribution and explicit context")
        if self.adoption_context is not None and not self.user_adopted:
            raise ValueError("adoption context requires explicit user adoption")
