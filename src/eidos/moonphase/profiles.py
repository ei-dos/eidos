"""Twelve fixed ego profiles and deterministic ordering for one Moonphase snapshot."""

from __future__ import annotations

from dataclasses import dataclass

from eidos.moonphase.domain import Snapshot
from eidos.moonphase.geometry import APPROVED_GEOMETRY_VERSION
from eidos.pdm.meaning_catalog import APPROVED_MAP_VERSION, EXPECTED_AXES


@dataclass(frozen=True, slots=True)
class EgoProfile:
    axis_id: str
    name: str
    animal: str


# Names and animals match the twelve existing Moonphase navigation profiles.
# This tuple is the stable tie order; activity only moves a profile ahead of
# inactive profiles within the same selected snapshot.
EGO_PROFILES = (
    EgoProfile("interest_topics", "Collector", "Raven"),
    EgoProfile("inquiry_depth", "Explorer", "Fox"),
    EgoProfile("preferences", "Connoisseur", "Cat"),
    EgoProfile("aesthetics_expression", "Creator", "Peacock"),
    EgoProfile("core_values", "Guardian", "Lion"),
    EgoProfile("decision_criteria", "Balancer", "Elephant"),
    EgoProfile("goals_aspirations", "Navigator", "Sea turtle"),
    EgoProfile("motivation_drivers", "Driver", "Horse"),
    EgoProfile("thinking_style", "Thinker", "Owl"),
    EgoProfile("emotional_responses", "Resonator", "Deer"),
    EgoProfile("behavior_patterns", "Shaper", "Squirrel"),
    EgoProfile("relationship_style", "Connector", "Wolf"),
)

if len(EGO_PROFILES) != 12 or {item.axis_id for item in EGO_PROFILES} != set(EXPECTED_AXES):
    raise RuntimeError("ego profile axes differ from the approved twelve-axis map")


@dataclass(frozen=True, slots=True)
class ProfileState:
    profile: EgoProfile
    snapshot_id: str
    active_cell_count: int
    observation_count: int

    @property
    def active(self) -> bool:
        return self.active_cell_count > 0


def ordered_profiles(snapshot: Snapshot) -> tuple[ProfileState, ...]:
    """Return all profiles, active first, with fixed tie order and one-snapshot counts.

    Observations are counted once per profile even if one observation has
    multiple active memberships. Inactive profiles remain present at the end.
    """
    if not isinstance(snapshot, Snapshot):
        raise TypeError("snapshot must be a Moonphase Snapshot")
    if (snapshot.map_version != APPROVED_MAP_VERSION
            or snapshot.geometry_version != APPROVED_GEOMETRY_VERSION):
        raise ValueError("profile order requires one approved map and geometry snapshot")

    cells_by_axis: dict[str, int] = {profile.axis_id: 0 for profile in EGO_PROFILES}
    observations_by_axis: dict[str, set[str]] = {profile.axis_id: set() for profile in EGO_PROFILES}
    for cell in snapshot.cell_states:
        parts = cell.slot_id.split("/")
        if len(parts) != 4 or parts[0] != "pdm:v0.7-m4" or parts[1] not in cells_by_axis:
            raise ValueError("snapshot cell has no approved ego profile axis")
        axis_id = parts[1]
        cells_by_axis[axis_id] += 1
        observations_by_axis[axis_id].update(cell.observation_ids)

    states = tuple(ProfileState(
        profile=profile,
        snapshot_id=snapshot.snapshot_id,
        active_cell_count=cells_by_axis[profile.axis_id],
        observation_count=len(observations_by_axis[profile.axis_id]),
    ) for profile in EGO_PROFILES)
    return tuple(sorted(states, key=lambda item: not item.active))
