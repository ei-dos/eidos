from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import pytest

from eidos.hlm import resolve_fixture_candidate
from eidos.hlm import CATALOG_VERSION, RESOLVER_VERSION
from eidos.ingestion import parse_document
from eidos.pdm import Observation, observation_from_evidence, validate_memberships
from eidos.pdm.crosswalk import (
    ALTERNATE_CROSSWALK_VERSION,
    ALTERNATE_MAP_VERSION,
    ALTERNATE_MUSIC_SLOT,
    CAREER_DATA_ENGINEERING_SLOT,
    CROSSWALK_VERSION,
    MAP_VERSION,
    MUSIC_PREFERENCE_SLOT,
    OBSERVATION_RULE_VERSION,
    project_fixture_crosswalk,
)

FIXTURE = Path(__file__).parents[1] / "fixtures" / "m1_synthetic.json"


def _fixture_observations() -> tuple[Observation, ...]:
    conversation = parse_document(FIXTURE.read_bytes())
    messages = {message.source_message_id: message for message in conversation.messages}
    observations: list[Observation] = []
    for span in conversation.evidence_spans:
        observation = observation_from_evidence(
            messages[span.source_message_id],
            span,
            resolver=resolve_fixture_candidate, observation_id=f"pdm-observation:{span.evidence_id}",
            observation_type="direct_user",
            observation_version=OBSERVATION_RULE_VERSION,
            source_id=conversation.provenance.source_id,
            source_revision=conversation.provenance.source_revision,
        )
        if observation is not None:
            observations.append(observation)
    return tuple(observations)


def test_fixed_fixture_maps_only_reviewed_direct_support_and_preserves_observations():
    observations = _fixture_observations()
    projection = project_fixture_crosswalk(observations)

    assert projection.observations == observations
    assert all(actual is original for actual, original in zip(projection.observations, observations))
    assert [item.observation_version for item in projection.observations] == [
        OBSERVATION_RULE_VERSION
    ] * len(observations)
    assert {item.evidence_id for item in projection.observations} == {"E1", "E2", "E3", "E4", "E5"}

    slots = {item.observation_id: item.slot_id for item in projection.memberships}
    by_evidence = {item.evidence_id: item.observation_id for item in observations}
    assert slots == {
        by_evidence["E1"]: MUSIC_PREFERENCE_SLOT,
        by_evidence["E2"]: CAREER_DATA_ENGINEERING_SLOT,
        by_evidence["E3"]: MUSIC_PREFERENCE_SLOT,
        by_evidence["E5"]: MUSIC_PREFERENCE_SLOT,
    }
    assert all(item.reason == "fixture_direct_support" and item.weight == 1.0 for item in projection.memberships)
    assert all(item.map_version == MAP_VERSION for item in projection.memberships)
    assert all(item.crosswalk_version == CROSSWALK_VERSION for item in projection.memberships)
    e4_id = by_evidence["E4"]
    assert [(item.observation_id, item.reason) for item in projection.unassigned] == [(e4_id, "ambiguous")]
    validate_memberships(projection.memberships, unassigned=projection.unassigned)


def test_projection_is_deterministic():
    observations = _fixture_observations()
    assert project_fixture_crosswalk(observations) == project_fixture_crosswalk(observations)


def test_explicit_alternate_fixture_remaps_only_music_and_preserves_observations():
    observations = _fixture_observations()
    alternate = project_fixture_crosswalk(observations, fixture_mode="v0.2.0")
    default = project_fixture_crosswalk(observations)

    assert all(actual is original for actual, original in zip(alternate.observations, observations))
    assert {item.evidence_id for item in observations} == {"E1", "E2", "E3", "E4", "E5"}
    assert {item.observation_id: item.slot_id for item in alternate.memberships} == {
        "pdm-observation:E1": ALTERNATE_MUSIC_SLOT,
        "pdm-observation:E2": CAREER_DATA_ENGINEERING_SLOT,
        "pdm-observation:E3": ALTERNATE_MUSIC_SLOT,
        "pdm-observation:E5": ALTERNATE_MUSIC_SLOT,
    }
    assert all(item.map_version == ALTERNATE_MAP_VERSION for item in alternate.memberships)
    assert all(item.crosswalk_version == ALTERNATE_CROSSWALK_VERSION for item in alternate.memberships)
    assert alternate.unassigned == default.unassigned
    assert alternate.unassigned[0].reason == "ambiguous"
    assert project_fixture_crosswalk(observations, fixture_mode="v0.2.0") == alternate


@pytest.mark.parametrize(
    ("mutation", "expected_reason"),
    [
        (lambda item: replace(item, hlm_resolution=None), "unreviewed"),
        (lambda item: replace(item, observation_version="unknown-rule-v9"), "unreviewed"),
        (
            lambda item: replace(
                item,
                hlm_resolution=replace(item.hlm_resolution, catalog_version="unknown-catalog-v9"),
            ),
            "unreviewed",
        ),
        (
            lambda item: replace(
                item,
                hlm_resolution=replace(item.hlm_resolution, resolver_version="unknown-resolver-v9"),
            ),
            "unreviewed",
        ),
        (
            lambda item: replace(
                item,
                hlm_resolution=replace(
                    item.hlm_resolution,
                    decision="broader",
                    concept_id="hlm:concept:broader:music",
                    reason_code="broader_match",
                ),
            ),
            "unreviewed",
        ),
        (
            lambda item: replace(
                item,
                hlm_resolution=replace(item.hlm_resolution, concept_id="hlm:concept:unknown"),
            ),
            "unreviewed",
        ),
        (
            lambda item: replace(
                item,
                hlm_resolution=replace(
                    item.hlm_resolution,
                    decision="abstain",
                    concept_id=None,
                    reason_code="unsupported",
                ),
            ),
            "unsupported",
        ),
        (
            lambda item: replace(
                item,
                hlm_resolution=replace(
                    item.hlm_resolution,
                    decision="abstain",
                    concept_id=None,
                    reason_code="ambiguous",
                ),
            ),
            "ambiguous",
        ),
    ],
)
def test_unreviewed_unknown_and_explicit_abstention_cases(mutation, expected_reason):
    original = next(item for item in _fixture_observations() if item.evidence_id == "E1")
    changed = mutation(original)

    projection = project_fixture_crosswalk((changed,))

    assert projection.observations == (changed,)
    assert projection.memberships == ()
    assert [(item.observation_id, item.reason) for item in projection.unassigned] == [
        (changed.observation_id, expected_reason)
    ]


def test_noncanonical_ambiguous_reason_does_not_become_ambiguous():
    original = next(item for item in _fixture_observations() if item.evidence_id == "E1")
    changed = replace(
        original,
        hlm_resolution=replace(original.hlm_resolution, reason_code="ambiguous"),
    )

    projection = project_fixture_crosswalk((changed,))

    assert projection.memberships == ()
    assert projection.unassigned[0].reason == "unreviewed"


@pytest.mark.parametrize(
    ("observation_type", "attributed_speaker"),
    [
        ("quoted_context", "synthetic quoted speaker"),
        ("negated_user", None),
    ],
)
def test_embedding_similar_quote_or_negation_cannot_assign_without_supported_hlm(
    observation_type, attributed_speaker
):
    # The E1 fixture carries a mapped music concept, as a maximally similar
    # embedding candidate might. Source context must still prevent PDM assignment.
    original = next(item for item in _fixture_observations() if item.evidence_id == "E1")
    contextual = replace(
        original,
        observation_type=observation_type,
        attributed_speaker=attributed_speaker,
        user_adopted=False,
    )

    projection = project_fixture_crosswalk((contextual,))

    assert projection.memberships == ()
    assert [(item.observation_id, item.reason) for item in projection.unassigned] == [
        (contextual.observation_id, "unreviewed")
    ]


def test_explicitly_adopted_quote_with_supported_hlm_can_still_assign():
    original = next(item for item in _fixture_observations() if item.evidence_id == "E1")
    adopted = replace(
        original,
        attributed_speaker="synthetic quoted speaker",
        user_adopted=True,
        adoption_context="synthetic explicit adoption",
    )

    projection = project_fixture_crosswalk((adopted,))

    assert [item.slot_id for item in projection.memberships] == [MUSIC_PREFERENCE_SLOT]
    assert projection.unassigned == ()


def test_non_observation_input_is_rejected():
    with pytest.raises(TypeError, match="Observation values"):
        project_fixture_crosswalk((object(),))


def test_hlm_fixture_versions_are_the_versions_checked_by_the_crosswalk():
    observation = next(item for item in _fixture_observations() if item.evidence_id == "E1")
    assert observation.hlm_resolution.catalog_version == CATALOG_VERSION
    assert observation.hlm_resolution.resolver_version == RESOLVER_VERSION
