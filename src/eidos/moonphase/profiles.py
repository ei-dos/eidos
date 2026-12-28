"""Twelve fixed ego profiles and deterministic ordering for one Moonphase snapshot."""

from __future__ import annotations

from dataclasses import dataclass

from eidos.moonphase.display import display_brightness
from eidos.moonphase.domain import Snapshot
from eidos.moonphase.geometry import APPROVED_GEOMETRY_VERSION
from eidos.pdm.meaning_catalog import APPROVED_MAP_VERSION, EXPECTED_AXES


@dataclass(frozen=True, slots=True)
class EgoProfile:
    axis_id: str
    name: str
    animal: str
    perspective: str
    tone: str
    expansion_topic: str


# Names and animals match the twelve existing Moonphase navigation profiles.
# Presentation names and approved Korean descriptors are separate from the
# approved map's axis order, which resolves equal internal ordering keys.
EGO_PROFILES = (
    EgoProfile("interest_topics", "Collector", "Raven", "발견·축적",
               "흩어진 관심을 담담히 연결", "반복해서 관심을 기울인 주제"),
    EgoProfile("inquiry_depth", "Explorer", "Fox", "호기심·탐색",
               "새로운 탐구의 맥락을 연결", "깊이 탐구한 문제와 맥락"),
    EgoProfile("preferences", "Connoisseur", "Cat", "취향·선택",
               "섬세하고 절제된 표현", "편안함·선호가 드러난 선택"),
    EgoProfile("aesthetics_expression", "Creator", "Peacock", "아름다움·표현",
               "감각적이고 상상력 있는 설명", "아름다움과 표현에 대한 관찰"),
    EgoProfile("core_values", "Guardian", "Lion", "신념·보호",
               "침착하고 단단한 말투", "지키고자 한 신념과 가치"),
    EgoProfile("decision_criteria", "Balancer", "Elephant", "숙고·균형",
               "판단의 양면을 차분히 살핌", "결정에 사용한 기준과 맥락"),
    EgoProfile("goals_aspirations", "Navigator", "Sea turtle", "방향·지속",
               "긴 시간의 변화에 주목", "시간에 따라 이어진 목표와 방향"),
    EgoProfile("motivation_drivers", "Driver", "Horse", "열망·추진",
               "생동감 있지만 강요하지 않음", "행동을 움직인 동기와 욕구"),
    EgoProfile("thinking_style", "Thinker", "Owl", "사고·성찰",
               "논리적이고 성찰 중심", "생각을 풀어간 방식과 변화"),
    EgoProfile("emotional_responses", "Resonator", "Deer", "감응·섬세함",
               "부드럽고 비단정적인 언어", "감정의 울림과 그 맥락"),
    EgoProfile("behavior_patterns", "Shaper", "Squirrel", "반복·준비",
               "일상의 작은 습관을 구체화", "반복된 행동과 습관 변화"),
    EgoProfile("relationship_style", "Connector", "Wolf", "연결·공동체",
               "관계와 거리의 맥락을 살핌", "관계의 연결과 거리의 맥락"),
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
    """Return all profiles by period display light, with inactive axes last.

    Observations are counted once per profile even if one observation has
    multiple active memberships. Brightness sums only decide navigation order;
    they are not exposed as profile scores. Inactive profiles remain present.
    """
    if not isinstance(snapshot, Snapshot):
        raise TypeError("snapshot must be a Moonphase Snapshot")
    if (snapshot.map_version != APPROVED_MAP_VERSION
            or snapshot.geometry_version != APPROVED_GEOMETRY_VERSION):
        raise ValueError("profile order requires one approved map and geometry snapshot")

    cells_by_axis: dict[str, int] = {profile.axis_id: 0 for profile in EGO_PROFILES}
    observations_by_axis: dict[str, set[str]] = {profile.axis_id: set() for profile in EGO_PROFILES}
    display_light_by_axis: dict[str, int] = {profile.axis_id: 0 for profile in EGO_PROFILES}
    seen_slots: set[str] = set()
    for cell in snapshot.cell_states:
        if cell.slot_id in seen_slots:
            raise ValueError("duplicate approved cell in one snapshot")
        seen_slots.add(cell.slot_id)
        parts = cell.slot_id.split("/")
        if len(parts) != 4 or parts[0] != "pdm:v0.7-m4" or parts[1] not in cells_by_axis:
            raise ValueError("snapshot cell has no approved ego profile axis")
        axis_id = parts[1]
        cells_by_axis[axis_id] += 1
        display_light_by_axis[axis_id] += display_brightness(cell.brightness)
        observations_by_axis[axis_id].update(cell.observation_ids)

    states = tuple(ProfileState(
        profile=profile,
        snapshot_id=snapshot.snapshot_id,
        active_cell_count=cells_by_axis[profile.axis_id],
        observation_count=len(observations_by_axis[profile.axis_id]),
    ) for profile in EGO_PROFILES)
    map_order = {axis_id: index for index, axis_id in enumerate(EXPECTED_AXES)}
    return tuple(sorted(states, key=lambda item: (
        not item.active,
        -display_light_by_axis[item.profile.axis_id],
        map_order[item.profile.axis_id],
    )))
