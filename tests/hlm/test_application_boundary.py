"""EIDOS-88 application orchestration boundaries over synthetic evidence."""

from dataclasses import replace
from pathlib import Path

import pytest

from eidos.application import project_contextual_evidence
from eidos.hlm.resolver import CONTEXTUAL_RESOLVER_VERSION
from eidos.ingestion import parse_document
from eidos.pdm.crosswalk import MUSIC_PREFERENCE_SLOT, OBSERVATION_RULE_VERSION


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
            return (1.0,) + (0.0,) * 1023

    projection = _project(message, span, conversation, CandidateEmbedding())
    observation = projection.observations[0]
    assert observation.hlm_resolution.resolver_version == CONTEXTUAL_RESOLVER_VERSION
    assert [m.slot_id for m in projection.memberships] == [MUSIC_PREFERENCE_SLOT]
    assert observation.source_time_utc == message.source_time_utc
    assert len(calls) == 2  # source and approved predecessor prototype; PDM does not infer

    negated = _project(message, span, conversation, CandidateEmbedding(), negated=True)
    assert negated.observations[0].hlm_resolution.reason_code == "negated"
    assert negated.memberships == ()
    assert negated.unassigned[0].reason == "unsupported"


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
