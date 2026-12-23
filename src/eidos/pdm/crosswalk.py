"""Deterministic crosswalk from supported HLM evidence to approved predecessor slots."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from typing import Literal

from eidos.hlm import CATALOG_VERSION, RESOLVER_VERSION
from eidos.hlm.resolver import CONTEXTUAL_RESOLVER_VERSION
from eidos.hlm.resolver import CAREER_DATA_ENGINEERING, MUSIC_PREFERENCE
from eidos.pdm.domain import Membership, Observation, Unassigned, validate_memberships


OBSERVATION_RULE_VERSION = "pdm-observation-rule:m2-fixture:v0.1.0"
MAP_VERSION = "pdm-map:m2-fixture:v0.1.0"
CROSSWALK_VERSION = "pdm-crosswalk:m2-fixture:v0.1.0"
ALTERNATE_MAP_VERSION = "pdm-map:m2-fixture:v0.2.0"
ALTERNATE_CROSSWALK_VERSION = "pdm-crosswalk:m2-fixture:v0.2.0"
CONTEXTUAL_MAP_VERSION = "pdm-map:v0.7-m2-approved-predecessor:v1"
CONTEXTUAL_CROSSWALK_VERSION = "pdm-crosswalk:v0.7-m2-local-context:v1"
FixtureMode = Literal["v0.1.0", "v0.2.0"]

MUSIC_PREFERENCE_SLOT = "pdm:slot:fixture:preferences:music"
CAREER_DATA_ENGINEERING_SLOT = "pdm:slot:fixture:goals_aspirations:career:data-engineering"
ALTERNATE_MUSIC_SLOT = "pdm:slot:fixture:alternate:music"

@dataclass(frozen=True, slots=True)
class CrosswalkProjection:
    """Projection outputs while retaining each source Observation unchanged."""

    observations: tuple[Observation, ...]
    memberships: tuple[Membership, ...]
    unassigned: tuple[Unassigned, ...]


def _unassigned_reason(observation: Observation) -> str:
    resolution = observation.hlm_resolution
    if resolution is None:
        return "unreviewed"
    if (
        observation.observation_version != OBSERVATION_RULE_VERSION
        or resolution.catalog_version != CATALOG_VERSION
        or resolution.resolver_version not in (RESOLVER_VERSION, CONTEXTUAL_RESOLVER_VERSION)
    ):
        return "unreviewed"
    if resolution.reason_code in ("unsupported", "dissimilar", "negated", "quoted"):
        return "unsupported"
    if resolution.decision == "abstain" and resolution.reason_code in ("ambiguous", "conflicting"):
        return "ambiguous"
    return "unreviewed"


def project_fixture_crosswalk(
    observations: Iterable[Observation], *, fixture_mode: FixtureMode = "v0.1.0"
) -> CrosswalkProjection:
    """Project validated observations through the versioned predecessor crosswalk.

    This function is deterministic and pure. It never changes an Observation;
    its observation-rule version remains on the original value in the result.
    """
    retained = tuple(observations)
    if fixture_mode not in ("v0.1.0", "v0.2.0"):
        raise ValueError("unsupported fixture_mode")
    alternate = fixture_mode == "v0.2.0"
    slots = {
        MUSIC_PREFERENCE: ALTERNATE_MUSIC_SLOT if alternate else MUSIC_PREFERENCE_SLOT,
        CAREER_DATA_ENGINEERING: CAREER_DATA_ENGINEERING_SLOT,
    }
    if any(not isinstance(item, Observation) for item in retained):
        raise TypeError("crosswalk inputs must be Observation values")

    seen_observation_ids: set[str] = set()
    for observation in retained:
        if observation.observation_id in seen_observation_ids:
            raise ValueError(f"duplicate observation_id in crosswalk input: {observation.observation_id}")
        seen_observation_ids.add(observation.observation_id)

    memberships: list[Membership] = []
    unassigned: list[Unassigned] = []
    for observation in retained:
        resolution = observation.hlm_resolution
        if (
            resolution is not None
            and observation.observation_type == "direct_user"
            and (observation.attributed_speaker is None or observation.user_adopted)
            and observation.observation_version == OBSERVATION_RULE_VERSION
            and resolution.catalog_version == CATALOG_VERSION
            and resolution.resolver_version in (RESOLVER_VERSION, CONTEXTUAL_RESOLVER_VERSION)
            and (not alternate or resolution.resolver_version == RESOLVER_VERSION)
            and resolution.decision == "mapped"
            and resolution.reason_code == "direct_support"
            and resolution.concept_id in slots
        ):
            contextual = resolution.resolver_version == CONTEXTUAL_RESOLVER_VERSION
            memberships.append(
                Membership(
                    observation_id=observation.observation_id,
                    slot_id=slots[resolution.concept_id],
                    map_version=(CONTEXTUAL_MAP_VERSION if contextual else
                                 ALTERNATE_MAP_VERSION if alternate else MAP_VERSION),
                    crosswalk_version=(CONTEXTUAL_CROSSWALK_VERSION if contextual else
                                       ALTERNATE_CROSSWALK_VERSION if alternate else CROSSWALK_VERSION),
                    reason="contextual_direct_support" if contextual else "fixture_direct_support",
                    weight=1.0,
                )
            )
            continue

        unassigned.append(
            Unassigned(
                observation_id=observation.observation_id,
                reason=_unassigned_reason(observation),
            )
        )

    validate_memberships(memberships, unassigned=unassigned)
    return CrosswalkProjection(retained, tuple(memberships), tuple(unassigned))
