"""Bounded fixture and local-context HLM resolution over the existing catalog."""

from dataclasses import dataclass
import re
from typing import Literal, TypeAlias

from eidos.hlm.embedding import EmbeddingModel, cosine_similarity

CATALOG_VERSION = "hlm-catalog:m2-fixture:v0.1.0"
RESOLVER_VERSION = "hlm-resolver:m2-fixture:v0.1.0"
CONTEXTUAL_RESOLVER_VERSION = "hlm-resolver:v0.7-m2-local-context:v1"
CONTROL_PREFERENCE_CATALOG_VERSION = "hlm-catalog:v0.7-m5-control-preference:v1"
CONTROL_PREFERENCE_RESOLVER_VERSION = "hlm-resolver:v0.7-m5-control-preference:v1"
CONTROL_PREFERENCE_CONCEPT = "hlm:concept:preference:controllable-environment"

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


_SUPPORTED_MUSIC = re.compile(
    r"^(?:나는 |저는 )?음악(?:을|이| 감상을| 듣는 것을| 듣는 걸)?\s*"
    r"(?:좋아해(?:요)?|좋아요|즐겨(?:요)?|즐긴다|듣는 것을 좋아해(?:요)?|듣는 걸 좋아해(?:요)?)\.?$"
)
_NEGATION = re.compile(r"안\s*좋아|좋아하지\s*않|싫어|관심\s*없|아니|\bnot\b|\bdon't\b", re.I)
_QUOTE = re.compile(r'["“”]|(?:라고|이라고)\s*(?:말|했|한)')
_CONTROL_PREFERENCE = re.compile(
    r"^(?:저는|나는) (?:강도를|음량을|볼륨을|순서를) 조절할 수 있어서 "
    r"이 (?:환경이|방식이) (?:좋아요|선호해요)\.$"
)
_HYPOTHETICAL = re.compile(r"지도 몰라|것 같|아마|만약|(?:할|면) 수도")


def resolve_control_preference(
    evidence_id: str, utterance: str, context: EvidenceContext,
) -> ResolverResult:
    """Resolve only the PM01-approved synthetic preference/control rationale."""
    if not isinstance(evidence_id, str) or not evidence_id.strip():
        raise ValueError("evidence_id must be non-empty")
    if not isinstance(utterance, str) or not utterance.strip():
        raise ValueError("utterance must be non-empty")
    if not isinstance(context, EvidenceContext):
        raise TypeError("context must be EvidenceContext")
    if context.speaker != "user":
        return HLMExclusion(
            evidence_id, CONTROL_PREFERENCE_CATALOG_VERSION,
            CONTROL_PREFERENCE_RESOLVER_VERSION, "non_user_authored",
        )
    if context.conflicting:
        reason = "conflicting"
    elif context.uncertain or _HYPOTHETICAL.search(utterance):
        reason = "ambiguous"
    elif context.negated or context.observation_type == "negated_user" or _NEGATION.search(utterance):
        reason = "negated"
    elif (context.observation_type != "direct_user" or context.attributed_speaker is not None
          or context.user_adopted or _QUOTE.search(utterance)):
        reason = "quoted"
    elif _CONTROL_PREFERENCE.fullmatch(utterance.strip()):
        return HLMResolution(
            f"hlm-resolution:{CONTROL_PREFERENCE_RESOLVER_VERSION}:{evidence_id}",
            evidence_id, CONTROL_PREFERENCE_CATALOG_VERSION,
            CONTROL_PREFERENCE_RESOLVER_VERSION, "mapped",
            CONTROL_PREFERENCE_CONCEPT, (CONTROL_PREFERENCE_CONCEPT,), "direct_support", None,
        )
    else:
        reason = "unsupported"
    return HLMResolution(
        f"hlm-resolution:{CONTROL_PREFERENCE_RESOLVER_VERSION}:{evidence_id}",
        evidence_id, CONTROL_PREFERENCE_CATALOG_VERSION,
        CONTROL_PREFERENCE_RESOLVER_VERSION, "abstain", None, (), reason, None,
    )


def resolve_contextual_candidate(
    evidence_id: str, utterance: str, context: EvidenceContext,
    embedding: EmbeddingModel,
) -> ResolverResult:
    """Resolve only direct, explicit synthetic support within the existing catalog.

    Semantic similarity is a bounded dissimilarity check after explicit source
    support. This is neither a general Korean interpreter nor an ontology map.
    The existing PDM crosswalk independently checks the supported resolution.
    """
    if not isinstance(evidence_id, str) or not evidence_id:
        raise ValueError("evidence_id must be a non-empty string")
    if not isinstance(utterance, str) or not utterance.strip():
        raise ValueError("utterance must be non-empty text")
    if not isinstance(context, EvidenceContext):
        raise TypeError("context must be EvidenceContext")
    if context.speaker != "user":
        return HLMExclusion(evidence_id, CATALOG_VERSION, CONTEXTUAL_RESOLVER_VERSION, "non_user_authored")

    reason = "unsupported"
    if context.uncertain:
        reason = "ambiguous"
    elif context.conflicting:
        reason = "conflicting"
    elif context.negated or context.observation_type == "negated_user" or _NEGATION.search(utterance):
        reason = "negated"
    elif (context.observation_type != "direct_user"
          or (context.attributed_speaker is not None and not context.user_adopted)
          or (_QUOTE.search(utterance) and not context.user_adopted)):
        reason = "quoted" if context.attributed_speaker or _QUOTE.search(utterance) else "unsupported"
    else:
        supported_text = utterance.strip()
        if context.user_adopted and supported_text.startswith(('"', '“')) and supported_text.endswith(('"', '”')):
            supported_text = supported_text[1:-1]
        if not _SUPPORTED_MUSIC.fullmatch(supported_text):
            return HLMResolution(
                f"hlm-resolution:{CONTEXTUAL_RESOLVER_VERSION}:{evidence_id}",
                evidence_id, CATALOG_VERSION, CONTEXTUAL_RESOLVER_VERSION,
                "abstain", None, (), "unsupported", None,
            )
        similarity = cosine_similarity(embedding.embed(supported_text), embedding.embed("음악을 좋아해."))
        if similarity >= 0.60:
            return HLMResolution(
                f"hlm-resolution:{CONTEXTUAL_RESOLVER_VERSION}:{evidence_id}",
                evidence_id, CATALOG_VERSION, CONTEXTUAL_RESOLVER_VERSION,
                "mapped", MUSIC_PREFERENCE, (MUSIC_PREFERENCE,), "direct_support", None,
            )
        reason = "dissimilar"
    return HLMResolution(
        f"hlm-resolution:{CONTEXTUAL_RESOLVER_VERSION}:{evidence_id}",
        evidence_id, CATALOG_VERSION, CONTEXTUAL_RESOLVER_VERSION,
        "abstain", None, (), reason, None,
    )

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
