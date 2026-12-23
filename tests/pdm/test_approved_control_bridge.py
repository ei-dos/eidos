"""E92 single-meaning synthetic HLM/PDM bridge safety boundary."""

from dataclasses import replace
from hashlib import sha256
from pathlib import Path

import pytest

from eidos.hlm.embedding import MODEL_REVISION
from eidos.hlm.resolver import EvidenceContext, resolve_control_preference
from eidos.ingestion.parser import EvidenceSpan, IngestedMessage
from eidos.pdm.approved_bridge import (
    APPROVED_MEANING_ID,
    ApprovedMeaningHit,
    VerifiedEvidenceEligibility,
    project_approved_control_preference,
)
from eidos.pdm.domain import observation_from_evidence
from eidos.pdm.meaning_catalog import load_approved_catalog


ROOT = Path(__file__).parents[2] / "docs/ontology/base-meanings"
POSITIVE = "저는 음량을 조절할 수 있어서 이 환경이 좋아요."


def _source(text=POSITIVE, *, context=None):
    context = context or EvidenceContext(speaker="user", observation_type="direct_user")
    span = EvidenceSpan("synthetic-control-e1", "synthetic-message-1", "part-1", 0, len(text),
                        text, sha256(text.encode("utf-8")).hexdigest())
    message = IngestedMessage("synthetic-message-1", 0, "user",
                              ({"content_part_id": "part-1", "type": "text", "text": text},),
                              "synthetic://control-preference/message-1", None, None, None)
    resolution = resolve_control_preference(span.evidence_id, text, context)
    if context.attributed_speaker is not None and not context.user_adopted:
        assert resolution.decision == "abstain"
        resolution = None  # Existing Observation fence does not attach HLM to an unadopted quote.
    observation = observation_from_evidence(
        message, span, observation_id="synthetic-observation-1",
        observation_type=context.observation_type,
        observation_version="pdm-observation-rule:v0.7-m5-control-preference:v1",
        source_id="synthetic-source", source_revision="r1", resolver=None,
        precomputed_resolution=resolution,
        attributed_speaker=context.attributed_speaker,
        user_adopted=context.user_adopted,
        adoption_context=context.adoption_context,
    )
    return observation


def _inputs(observation):
    approved = load_approved_catalog(ROOT)
    meaning = next(item for item in approved.meanings if item.production_id == APPROVED_MEANING_ID)
    hit = ApprovedMeaningHit(observation.observation_id, observation.evidence_id,
                             meaning.production_id, meaning.definition_sha256,
                             approved.map_version, MODEL_REVISION, 0.87, "candidate")
    eligible = VerifiedEvidenceEligibility(observation.observation_id, observation.evidence_id,
                                           observation.source_id, observation.source_revision,
                                           observation.source_message_id, observation.content_part_id,
                                           observation.evidence_start, observation.evidence_end,
                                           observation.evidence_sha256_utf8,
                                           rights_current=True, selection_current=True)
    return approved, hit, eligible


def _project(observation, hit=None, eligible=None):
    approved, default_hit, default_eligible = _inputs(observation)
    return project_approved_control_preference(
        (observation,), approved,
        candidates={observation.observation_id: default_hit if hit is None else hit},
        eligibility={observation.observation_id: default_eligible if eligible is None else eligible},
    )


def test_direct_preference_with_rationale_and_matching_candidate_assigns_one_approved_slot():
    observation = _source()
    projection = _project(observation)

    assert observation.hlm_resolution.evidence_id == observation.evidence_id
    assert projection.observations == (observation,)
    assert projection.observations[0] is observation
    assert len(projection.memberships) == 1
    membership = projection.memberships[0]
    assert (membership.observation_id, membership.slot_id) == (observation.observation_id,
                                                               APPROVED_MEANING_ID)
    assert membership.map_version == load_approved_catalog(ROOT).map_version
    assert membership.reason == "supported_hlm_with_similarity_candidate"
    assert projection.unassigned == ()


@pytest.mark.parametrize("text,context", [
    ("저는 음량을 조절할 수 있어요.", None),
    ("저는 시간을 조절할 수 있어서 이 환경이 좋아요.", None),
    ("저는 음량을 조절할 수 있지만 이 환경이 좋아요.", None),
    ("저는 음량을 조절할 수 있어서 이 환경이 안 좋아요.", None),
    ("저는 음량을 조절할 수 있어서 이 환경이 좋을지도 몰라요.", None),
    ('"저는 음량을 조절할 수 있어서 이 환경이 좋아요."', None),
    (POSITIVE, EvidenceContext(speaker="user", observation_type="quoted_context",
                               attributed_speaker="synthetic other")),
    (POSITIVE, EvidenceContext(speaker="user", observation_type="direct_user", negated=True)),
    (POSITIVE, EvidenceContext(speaker="user", observation_type="direct_user", uncertain=True)),
    (POSITIVE, EvidenceContext(speaker="user", observation_type="direct_user", conflicting=True)),
])
def test_high_similarity_cannot_overrule_missing_direct_support(text, context):
    observation = _source(text, context=context)
    projection = _project(observation)
    assert projection.memberships == ()
    assert projection.unassigned[0].observation_id == observation.observation_id


@pytest.mark.parametrize("mutation", [
    lambda hit, eligibility, approved: (replace(hit, meaning_id=approved.meanings[1].production_id), eligibility),
    lambda hit, eligibility, approved: (replace(hit, meaning_id="pdm:v0.7-m4/preferences/r01/m002"), eligibility),
    lambda hit, eligibility, approved: (replace(hit, definition_sha256="0" * 64), eligibility),
    lambda hit, eligibility, approved: (replace(hit, map_version="pdm-map:review-candidate"), eligibility),
    lambda hit, eligibility, approved: (replace(hit, model_revision="wrong-model"), eligibility),
    lambda hit, eligibility, approved: (replace(hit, cosine_similarity=0.59), eligibility),
    lambda hit, eligibility, approved: (replace(hit, evidence_id="other-evidence"), eligibility),
    lambda hit, eligibility, approved: (hit, replace(eligibility, rights_current=False)),
    lambda hit, eligibility, approved: (hit, replace(eligibility, selection_current=False)),
    lambda hit, eligibility, approved: (hit, replace(eligibility, source_revision="other-revision")),
    lambda hit, eligibility, approved: (hit, replace(eligibility, evidence_sha256_utf8="0" * 64)),
])
def test_mismatched_candidate_or_current_eligibility_abstains(mutation):
    observation = _source()
    approved, hit, eligible = _inputs(observation)
    changed_hit, changed_eligible = mutation(hit, eligible, approved)
    projection = _project(observation, changed_hit, changed_eligible)
    assert projection.memberships == ()
    assert projection.unassigned[0].observation_id == observation.observation_id


def test_candidate_only_cannot_light_a_cell():
    observation = replace(_source(), hlm_resolution=None)
    projection = _project(observation)
    assert projection.memberships == ()
    assert projection.unassigned[0].observation_id == observation.observation_id


def test_mismatched_hlm_concept_cannot_assign_even_with_exact_candidate():
    original = _source()
    changed = replace(original, hlm_resolution=replace(
        original.hlm_resolution, concept_id="hlm:concept:preference:other",
    ))
    assert _project(changed).memberships == ()


def test_mismatched_hlm_resolution_identity_cannot_assign():
    original = _source()
    changed = replace(original, hlm_resolution=replace(
        original.hlm_resolution, resolution_id="hlm-resolution:other-evidence",
    ))
    assert _project(changed).memberships == ()


def test_non_target_catalog_change_is_rejected():
    observation = _source()
    approved, hit, eligible = _inputs(observation)
    other = replace(approved.meanings[1], label="altered non-target meaning")
    changed = replace(approved, meanings=(approved.meanings[0], other,
                                         *approved.meanings[2:]))
    with pytest.raises(ValueError, match="exact approved M4 catalog"):
        project_approved_control_preference(
            (observation,), changed,
            candidates={observation.observation_id: hit},
            eligibility={observation.observation_id: eligible},
        )


@pytest.mark.parametrize("control", ["강도를", "음량을", "순서를"])
def test_exact_approved_control_rationale_accepts_inclusive_cutoff(control):
    observation = _source(f"저는 {control} 조절할 수 있어서 이 환경이 좋아요.")
    approved, hit, eligible = _inputs(observation)
    cutoff_hit = replace(hit, cosine_similarity=0.60)
    projection = project_approved_control_preference(
        (observation,), approved,
        candidates={observation.observation_id: cutoff_hit},
        eligibility={observation.observation_id: eligible},
    )
    assert cutoff_hit.match_kind == "candidate"
    assert len(projection.memberships) == 1


def test_missing_current_eligibility_or_vector_candidate_abstains():
    observation = _source()
    approved, hit, eligible = _inputs(observation)
    for candidates, eligibility in (({}, {observation.observation_id: eligible}),
                                    ({observation.observation_id: hit}, {})):
        projection = project_approved_control_preference(
            (observation,), approved, candidates=candidates, eligibility=eligibility,
        )
        assert projection.memberships == ()


def test_other_speaker_is_excluded_before_pdm():
    from eidos.hlm.resolver import HLMExclusion

    result = resolve_control_preference(
        "synthetic-control-e1", POSITIVE,
        EvidenceContext(speaker="assistant", observation_type="direct_user"),
    )
    assert isinstance(result, HLMExclusion)
