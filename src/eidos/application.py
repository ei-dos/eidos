"""Bounded application use case joining validated evidence, HLM and PDM."""

from __future__ import annotations

from eidos.hlm.embedding import EmbeddingModel
from eidos.hlm.resolver import EvidenceContext, resolve_contextual_candidate
from eidos.ingestion.parser import EvidenceSpan, IngestedMessage
from eidos.pdm.crosswalk import CrosswalkProjection, project_fixture_crosswalk
from eidos.pdm.domain import observation_from_evidence, validated_user_evidence_text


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
    """Pass one precomputed contextual HLM result into the existing PDM path.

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
    observation = observation_from_evidence(
        message, span, observation_id=observation_id,
        observation_type=observation_type, observation_version=observation_version,
        source_id=source_id, source_revision=source_revision,
        resolver=None, precomputed_resolution=hlm_result,
        attributed_speaker=attributed_speaker, user_adopted=user_adopted,
        adoption_context=adoption_context,
    )
    return project_fixture_crosswalk((observation,)) if observation is not None else empty
