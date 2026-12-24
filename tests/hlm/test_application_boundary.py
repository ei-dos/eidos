"""EIDOS-88 application orchestration boundaries over synthetic evidence."""

from dataclasses import replace
from pathlib import Path

import pytest

from eidos.application.diagnostics.context import (
    APPROVED_PREDECESSOR_PROTOTYPES,
    project_contextual_evidence,
)
from eidos.hlm.embedding import EMBEDDING_VERSION
from eidos.hlm.resolver import CONTEXTUAL_RESOLVER_VERSION
from eidos.ingestion import parse_document
from eidos.pdm.crosswalk import (
    CAREER_DATA_ENGINEERING_SLOT,
    MUSIC_PREFERENCE_SLOT,
    OBSERVATION_RULE_VERSION,
    MeaningCandidate,
    project_fixture_crosswalk,
)


def _fixture_source():
    conversation = parse_document((Path(__file__).parents[1] / "fixtures/m1_synthetic.json").read_bytes())
    span = next(item for item in conversation.evidence_spans if item.evidence_id == "E1")
    message = next(item for item in conversation.messages if item.source_message_id == span.source_message_id)
    return conversation, message, span


def _project(message, span, conversation, embedding, **context):
    return project_contextual_evidence(
        message, span, observation_id="contextual-E1", observation_type="direct_user",
        observation_version=OBSERVATION_RULE_VERSION,
        source_id=conversation.provenance.source_id,
        source_revision=conversation.provenance.source_revision,
        embedding=embedding, **context,
    )


def test_application_validates_source_then_passes_precomputed_hlm_to_pdm():
    conversation, message, span = _fixture_source()
    calls = []

    class CandidateEmbedding:
        def embed(self, text):
            calls.append(text)
            if "데이터 엔지니어" in text:
                return (0.0, 1.0) + (0.0,) * 1022
            return (1.0,) + (0.0,) * 1023

    projection = _project(message, span, conversation, CandidateEmbedding())
    observation = projection.observations[0]
    assert observation.hlm_resolution.resolver_version == CONTEXTUAL_RESOLVER_VERSION
    assert [m.slot_id for m in projection.memberships] == [MUSIC_PREFERENCE_SLOT]
    assert observation.source_time_utc == message.source_time_utc
    assert len(calls) == 5  # HLM and PDM candidate comparison share this one embedder

    negated = _project(message, span, conversation, CandidateEmbedding(), negated=True)
    assert negated.observations[0].hlm_resolution.reason_code == "negated"
    assert negated.memberships == ()
    assert negated.unassigned[0].reason == "unsupported"


def test_supported_hlm_cannot_assign_a_mismatched_pdm_meaning_candidate():
    conversation, message, span = _fixture_source()

    class MaxSimilarityEmbedding:
        def embed(self, text):
            return (1.0,) + (0.0,) * 1023

    supported = _project(message, span, conversation, MaxSimilarityEmbedding())
    observation = supported.observations[0]
    assert observation.hlm_resolution.decision == "mapped"
    mismatched = MeaningCandidate(
        observation.observation_id, CAREER_DATA_ENGINEERING_SLOT, 0.99,
        "matched", EMBEDDING_VERSION, 0.10,
    )

    rejected = project_fixture_crosswalk(
        (observation,), meaning_candidates={observation.observation_id: mismatched},
    )
    assert rejected.memberships == ()
    assert rejected.unassigned[0].observation_id == observation.observation_id
    assert project_fixture_crosswalk((observation,)).memberships == ()


def test_pdm_candidate_comparison_abstains_on_equal_scores():
    conversation, message, span = _fixture_source()

    class EqualSimilarityEmbedding:
        def embed(self, text):
            return (1.0,) + (0.0,) * 1023

    projection = _project(message, span, conversation, EqualSimilarityEmbedding())
    assert projection.observations[0].hlm_resolution.decision == "mapped"
    assert projection.memberships == ()
    assert projection.unassigned[0].reason == "unsupported"
    assert set(APPROVED_PREDECESSOR_PROTOTYPES) == {
        MUSIC_PREFERENCE_SLOT, CAREER_DATA_ENGINEERING_SLOT,
    }


def test_matching_pdm_candidate_cannot_override_negated_hlm_evidence():
    conversation, message, span = _fixture_source()

    class CandidateEmbedding:
        def embed(self, text):
            return (1.0,) + (0.0,) * 1023

    negated = _project(message, span, conversation, CandidateEmbedding(), negated=True)
    observation = negated.observations[0]
    candidate = MeaningCandidate(
        observation.observation_id, MUSIC_PREFERENCE_SLOT, 0.99,
        "matched", EMBEDDING_VERSION, 0.10,
    )
    forced = project_fixture_crosswalk(
        (observation,), meaning_candidates={observation.observation_id: candidate},
    )
    assert observation.hlm_resolution.reason_code == "negated"
    assert forced.memberships == ()


def test_application_rejects_invalid_lineage_before_any_model_call():
    conversation, message, span = _fixture_source()

    class FailIfEmbedded:
        def embed(self, text):
            raise AssertionError("invalid evidence reached HLM")

    with pytest.raises(ValueError, match="evidence span"):
        _project(message, replace(span, sha256_utf8="0" * 64), conversation, FailIfEmbedded())
    assert _project(replace(message, role="assistant"), span, conversation, FailIfEmbedded()).observations == ()


def test_unadopted_quote_stays_independent_of_hlm_model():
    conversation, message, span = _fixture_source()

    class FailIfEmbedded:
        def embed(self, text):
            raise AssertionError("unadopted quote reached HLM")

    projection = _project(message, span, conversation, FailIfEmbedded(), attributed_speaker="other")
    assert projection.observations[0].observation_type == "quoted_context"
    assert projection.observations[0].hlm_resolution is None
    assert projection.memberships == ()
