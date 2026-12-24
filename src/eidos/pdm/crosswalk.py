"""Projection result contract and persisted historical map identifiers."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from eidos.pdm.domain import (
    Membership,
    Observation,
    Unassigned,
)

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
PDM_CANDIDATE_MIN_SIMILARITY = 0.60
PDM_CANDIDATE_MIN_MARGIN = 0.05



@dataclass(frozen=True, slots=True)
class CrosswalkProjection:
    """Projection outputs while retaining each source Observation unchanged."""

    observations: tuple[Observation, ...]
    memberships: tuple[Membership, ...]
    unassigned: tuple[Unassigned, ...]
