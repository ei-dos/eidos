"""Compatibility context-aware interpretation using approved predecessor concepts."""
from __future__ import annotations

from eidos.hlm.embedding import EMBEDDING_VERSION, EmbeddingModel, cosine_similarity
from eidos.hlm.resolver import (
    EvidenceContext,
    HLMResolution,
    resolve_contextual_candidate,
)
from eidos.ingestion.parser import EvidenceSpan, IngestedMessage
from eidos.pdm.crosswalk import (
    CAREER_DATA_ENGINEERING_SLOT,
    MUSIC_PREFERENCE_SLOT,
    PDM_CANDIDATE_MIN_MARGIN,
    PDM_CANDIDATE_MIN_SIMILARITY,
    CrosswalkProjection,
    MeaningCandidate,
    project_fixture_crosswalk,
)
from eidos.pdm.domain import observation_from_evidence, validated_user_evidence_text

APPROVED_PREDECESSOR_PROTOTYPES = {
    MUSIC_PREFERENCE_SLOT: "음악을 좋아해.",
    CAREER_DATA_ENGINEERING_SLOT: "데이터 엔지니어가 되고 싶어.",
}

def _match_approved_meaning(
    observation_id: str, text: str, embedding: EmbeddingModel,
) -> MeaningCandidate:
    """Compare only existing approved predecessor slots with the shared embedder."""
    source_vector = embedding.embed(text)
    ranked = sorted(
        (
            (cosine_similarity(source_vector, embedding.embed(prototype)), slot_id)
            for slot_id, prototype in APPROVED_PREDECESSOR_PROTOTYPES.items()
        ),
        reverse=True,
    )
    best_similarity, best_slot = ranked[0]
    runner_up_similarity = ranked[1][0]
    matched = (
        best_similarity >= PDM_CANDIDATE_MIN_SIMILARITY
        and best_similarity - runner_up_similarity >= PDM_CANDIDATE_MIN_MARGIN
    )
    return MeaningCandidate(
        observation_id, best_slot if matched else None,
        best_similarity, "matched" if matched else "abstain", EMBEDDING_VERSION,
        runner_up_similarity,
    )

def project_contextual_evidence(
    message: IngestedMessage,
    span: EvidenceSpan,
    *,
    observation_id: str,
    observation_type: str,
    observation_version: str,
    source_id: str,
    source_revision: str,
    embedding: EmbeddingModel,
    attributed_speaker: str | None = None,
    user_adopted: bool = False,
    adoption_context: str | None = None,
    negated: bool = False,
    uncertain: bool = False,
    conflicting: bool = False,
) -> CrosswalkProjection:
    """Pass precomputed HLM and meaning-candidate decisions into pure PDM.

    The fixed pipeline retains its signature. This explicit local use case
    handles only validated synthetic evidence and the approved predecessor
    catalog; it does not activate a general parser or meaning map.
    """
    empty = CrosswalkProjection((), (), ())
    if message.role != "user":
        return empty
    for value, label in (
        (observation_id, "observation_id"), (observation_type, "observation_type"),
        (observation_version, "observation_version"), (source_id, "source_id"),
        (source_revision, "source_revision"),
    ):
        if not isinstance(value, str) or not value.strip():
            raise ValueError(f"{label} must be a non-empty string")
    if any(not isinstance(flag, bool) for flag in (user_adopted, negated, uncertain, conflicting)):
        raise ValueError("context flags must be boolean")
    text = validated_user_evidence_text(message, span)
    unadopted_quote = attributed_speaker is not None and not user_adopted
    context = EvidenceContext(
        speaker=message.role,
        observation_type="quoted_context" if unadopted_quote else observation_type,
        attributed_speaker=attributed_speaker,
        user_adopted=user_adopted,
        adoption_context=adoption_context,
        negated=negated,
        uncertain=uncertain,
        conflicting=conflicting,
        source_time_utc=message.source_time_utc,
    )
    hlm_result = None if unadopted_quote else resolve_contextual_candidate(
        span.evidence_id, text, context, embedding,
    )
    meaning_candidate = (
        _match_approved_meaning(observation_id, text, embedding)
        if isinstance(hlm_result, HLMResolution) and hlm_result.decision == "mapped"
        else None
    )
    observation = observation_from_evidence(
        message, span, observation_id=observation_id,
        observation_type=observation_type, observation_version=observation_version,
        source_id=source_id, source_revision=source_revision,
        resolver=None, precomputed_resolution=hlm_result,
        attributed_speaker=attributed_speaker, user_adopted=user_adopted,
        adoption_context=adoption_context,
    )
    if observation is None:
        return empty
    return project_fixture_crosswalk(
        (observation,),
        meaning_candidates=({observation_id: meaning_candidate} if meaning_candidate is not None else None),
    )
