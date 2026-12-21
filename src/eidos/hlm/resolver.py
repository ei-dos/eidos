"""Bounded, deterministic resolver for the registered E1-E6 fixture."""

from dataclasses import dataclass
from typing import Literal, TypeAlias

CATALOG_VERSION = "hlm-catalog:m2-fixture:v0.1.0"
RESOLVER_VERSION = "hlm-resolver:m2-fixture:v0.1.0"

MUSIC_PREFERENCE = "hlm:concept:preference:music"
CAREER_DATA_ENGINEERING = "hlm:concept:goal:career:data-engineering"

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

_USER_FIXTURE_RESULTS: dict[
    str, tuple[Decision, str | None, tuple[str, ...], str]
] = {
    "E1": ("mapped", MUSIC_PREFERENCE, (MUSIC_PREFERENCE,), "direct_support"),
    "E2": (
        "mapped",
        CAREER_DATA_ENGINEERING,
        (CAREER_DATA_ENGINEERING,),
        "direct_support",
    ),
    "E3": ("mapped", MUSIC_PREFERENCE, (MUSIC_PREFERENCE,), "direct_support"),
    "E4": ("abstain", None, (), "ambiguous"),
    "E5": ("mapped", MUSIC_PREFERENCE, (MUSIC_PREFERENCE,), "direct_support"),
}


def _resolution(
    evidence_id: str,
    decision: Decision,
    concept_id: str | None,
    candidate_ids: tuple[str, ...],
    reason_code: str,
) -> HLMResolution:
    return HLMResolution(
        resolution_id=f"hlm-resolution:{RESOLVER_VERSION}:{evidence_id}",
        evidence_id=evidence_id,
        catalog_version=CATALOG_VERSION,
        resolver_version=RESOLVER_VERSION,
        decision=decision,
        concept_id=concept_id,
        candidate_ids=candidate_ids,
        reason_code=reason_code,
        confidence=None,
    )


def resolve_fixture_candidate(evidence_id: str, source_role: str) -> ResolverResult:
    """Resolve only the fixed synthetic fixture; exclude non-user evidence first."""
    if not isinstance(evidence_id, str) or not evidence_id:
        raise ValueError("evidence_id must be a non-empty string")

    if evidence_id == "E6":
        reason_code = "assistant_authored" if source_role == "assistant" else "source_role_mismatch"
        return HLMExclusion(
            evidence_id=evidence_id,
            catalog_version=CATALOG_VERSION,
            resolver_version=RESOLVER_VERSION,
            reason_code=reason_code,
        )

    if source_role != "user":
        return HLMExclusion(
            evidence_id=evidence_id,
            catalog_version=CATALOG_VERSION,
            resolver_version=RESOLVER_VERSION,
            reason_code="non_user_authored",
        )

    fixture_result = _USER_FIXTURE_RESULTS.get(evidence_id)
    if fixture_result is None:
        return _resolution(evidence_id, "abstain", None, (), "unsupported")

    decision, concept_id, candidate_ids, reason_code = fixture_result
    return _resolution(
        evidence_id,
        decision,
        concept_id,
        candidate_ids,
        reason_code,
    )


def resolve_native_catalog_utterance(
    evidence_id: str, source_role: str, utterance: str
) -> ResolverResult:
    """Resolve the single E77 synthetic utterance against the existing catalog.

    This narrow semantic allowlist keeps the exercise deterministic and does
    not infer a concept from arbitrary native content. It is not a rights check.
    """
    if not isinstance(evidence_id, str) or not evidence_id:
        raise ValueError("evidence_id must be a non-empty string")
    if source_role != "user":
        return HLMExclusion(
            evidence_id=evidence_id,
            catalog_version=CATALOG_VERSION,
            resolver_version=RESOLVER_VERSION,
            reason_code="non_user_authored",
        )
    if utterance == "I enjoy listening to music.":
        return _resolution(
            evidence_id, "mapped", MUSIC_PREFERENCE, (MUSIC_PREFERENCE,), "direct_support"
        )
    return _resolution(evidence_id, "abstain", None, (), "unsupported")
