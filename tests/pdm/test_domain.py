from __future__ import annotations


import pytest

from eidos.pdm import (
    Membership,
    Unassigned,
    observation_from_evidence,
    validate_memberships,
)

OBSERVATION_VERSION = "pdm-observation-rule:m2-fixture:v0.1.0"
from eidos.pdm.meaning_catalog import APPROVED_MAP_VERSION as MAP_VERSION
from eidos.pdm.approved_bridge import BRIDGE_CROSSWALK_VERSION as CROSSWALK_VERSION


def _membership(
    observation_id: str,
    slot_id: str,
    *,
    weight: float = 1.0,
    map_version: str = MAP_VERSION,
    crosswalk_version: str = CROSSWALK_VERSION,
) -> Membership:
    return Membership(
        observation_id=observation_id,
        slot_id=slot_id,
        map_version=map_version,
        crosswalk_version=crosswalk_version,
        reason="supported_hlm_with_similarity_candidate",
        weight=weight,
    )


@pytest.mark.parametrize("reason", ["unsupported", "ambiguous", "unreviewed"])
def test_unassigned_accepts_only_approved_reasons(reason: str):
    assert Unassigned("observation-1", reason).reason == reason


@pytest.mark.parametrize("reason", ["conflicting", "assistant_authored", "", "unsupported "])
def test_unassigned_rejects_noncanonical_reasons(reason: str):
    with pytest.raises(ValueError, match="unassigned reason"):
        Unassigned("observation-1", reason)


def test_membership_requires_stable_ids_versions_reason_and_valid_weight():
    membership = _membership("observation-1", "slot-a", weight=0.5)
    assert membership.weight == 0.5
    assert membership.map_version == MAP_VERSION
    assert membership.crosswalk_version == CROSSWALK_VERSION

    for invalid in (float("nan"), float("inf"), -0.01, 1.01, True):
        with pytest.raises(ValueError, match="weight"):
            _membership("observation-1", "slot-a", weight=invalid)


def test_memberships_are_unique_and_per_observation_sum_cannot_exceed_one():
    first = _membership("observation-1", "slot-a", weight=0.6)
    second = _membership("observation-1", "slot-b", weight=0.4)
    validate_memberships((first, second))

    with pytest.raises(ValueError, match="duplicate membership"):
        validate_memberships((first, first))
    with pytest.raises(ValueError, match="overlap exceeds 1"):
        validate_memberships((first, _membership("observation-1", "slot-b", weight=0.41)))


def test_membership_overlap_is_scoped_to_observation_and_version_pair():
    v1_c1 = _membership(
        "observation-1", "slot-a", weight=0.7, map_version="map-v1", crosswalk_version="crosswalk-v1"
    )
    same_pair = _membership(
        "observation-1", "slot-b", weight=0.31, map_version="map-v1", crosswalk_version="crosswalk-v1"
    )
    with pytest.raises(ValueError, match="overlap exceeds 1"):
        validate_memberships((v1_c1, same_pair))

    v2_c1 = _membership(
        "observation-1", "slot-a", weight=0.7, map_version="map-v2", crosswalk_version="crosswalk-v1"
    )
    v2_c2 = _membership(
        "observation-1", "slot-b", weight=0.7, map_version="map-v2", crosswalk_version="crosswalk-v2"
    )
    validate_memberships((v1_c1, v2_c1, v2_c2))

def test_observation_without_explicit_hlm_stays_uninterpreted():
    from native_data import native_payload, native_conversation
    conversation = native_conversation(native_payload())
    message = conversation.messages[0]
    span = conversation.evidence_spans[0]
    observation = observation_from_evidence(message,span,observation_id="uninterpreted",
        observation_type="direct_user",observation_version="current",
        source_id=conversation.provenance.source_id,source_revision=conversation.provenance.source_revision)
    assert observation is not None and observation.hlm_resolution is None
