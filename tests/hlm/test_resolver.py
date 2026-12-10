from dataclasses import FrozenInstanceError

import pytest

from eidos.hlm import (
    CATALOG_VERSION,
    RESOLVER_VERSION,
    HLMExclusion,
    HLMResolution,
    resolve_fixture_candidate,
)

MUSIC_PREFERENCE = "hlm:concept:preference:music"
CAREER_DATA_ENGINEERING = "hlm:concept:goal:career:data-engineering"
REGISTERED_CONCEPTS = {MUSIC_PREFERENCE, CAREER_DATA_ENGINEERING}


@pytest.mark.parametrize(
    ("evidence_id", "concept_id"),
    [
        ("E1", MUSIC_PREFERENCE),
        ("E2", CAREER_DATA_ENGINEERING),
        ("E3", MUSIC_PREFERENCE),
        ("E5", MUSIC_PREFERENCE),
    ],
)
def test_registered_user_evidence_maps_to_exact_concept(evidence_id, concept_id):
    result = resolve_fixture_candidate(evidence_id, "user")

    assert isinstance(result, HLMResolution)
    assert result.evidence_id == evidence_id
    assert result.catalog_version == CATALOG_VERSION
    assert result.resolver_version == RESOLVER_VERSION
    assert result.decision == "mapped"
    assert result.concept_id == concept_id
    assert result.candidate_ids == (concept_id,)
    assert result.reason_code == "direct_support"
    assert result.confidence is None
    assert set(result.candidate_ids) <= REGISTERED_CONCEPTS


def test_ambiguous_evidence_abstains_without_a_concept():
    result = resolve_fixture_candidate("E4", "user")

    assert isinstance(result, HLMResolution)
    assert result.decision == "abstain"
    assert result.concept_id is None
    assert result.candidate_ids == ()
    assert result.reason_code == "ambiguous"
    assert result.confidence is None


def test_assistant_evidence_is_excluded_before_resolution():
    result = resolve_fixture_candidate("E6", "assistant")

    assert isinstance(result, HLMExclusion)
    assert result.evidence_id == "E6"
    assert result.catalog_version == CATALOG_VERSION
    assert result.resolver_version == RESOLVER_VERSION
    assert result.reason_code == "assistant_authored"
    assert not isinstance(result, HLMResolution)
    assert not hasattr(result, "decision")
    assert not hasattr(result, "concept_id")


def test_fixture_role_mismatch_never_maps():
    result = resolve_fixture_candidate("E6", "user")

    assert isinstance(result, HLMExclusion)
    assert result.reason_code == "source_role_mismatch"


def test_other_non_user_speakers_are_excluded():
    result = resolve_fixture_candidate("E1", "tool")

    assert isinstance(result, HLMExclusion)
    assert result.evidence_id == "E1"
    assert result.reason_code == "non_user_authored"


def test_unsupported_user_evidence_abstains_without_new_candidates():
    result = resolve_fixture_candidate("E7", "user")

    assert isinstance(result, HLMResolution)
    assert result.decision == "abstain"
    assert result.concept_id is None
    assert result.candidate_ids == ()
    assert result.reason_code == "unsupported"


def test_repeated_resolution_is_identical_and_immutable():
    first = resolve_fixture_candidate("E1", "user")
    second = resolve_fixture_candidate("E1", "user")

    assert first == second
    assert isinstance(first, HLMResolution)
    assert first.resolution_id == second.resolution_id
    with pytest.raises(FrozenInstanceError):
        first.concept_id = CAREER_DATA_ENGINEERING


def test_invalid_evidence_identifier_is_rejected():
    with pytest.raises(ValueError, match="evidence_id"):
        resolve_fixture_candidate("", "user")
