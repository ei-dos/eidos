"""EIDOS-94 profile identity and one-snapshot ordering contract."""

from datetime import datetime, timezone

import pytest

from eidos.moonphase.domain import CellState, FORMULA_VERSION, Snapshot
from eidos.moonphase.geometry import load_approved_geometry
from eidos.moonphase.profiles import EGO_PROFILES, ordered_profiles
from eidos.paths import ONTOLOGY_CATALOG_ROOT
from eidos.pdm.meaning_catalog import EXPECTED_AXES, load_approved_catalog


UTC = timezone.utc


def _snapshot(active_ids=(), brightness_by_id=None):
    brightness_by_id = brightness_by_id or {}
    catalog = load_approved_catalog(ONTOLOGY_CATALOG_ROOT)
    geometry = load_approved_geometry(catalog)
    slots = {slot.production_id: slot for slot in geometry.slots}
    cells = tuple(sorted((CellState(
        slot_id=slot_id,
        coordinates=slots[slot_id].coordinates,
        frequency=1.0,
        brightness=brightness_by_id.get(slot_id, 0.5),
        observation_count=1,
        observation_ids=(f"observation:{slot_id}",),
        evidence_ids=(f"evidence:{slot_id}",),
        selection_version="selection:synthetic:1",
        snapshot_id="snapshot:synthetic:1",
        map_version=catalog.map_version,
        crosswalk_version="crosswalk:synthetic:1",
        formula_version=FORMULA_VERSION,
        geometry_version=geometry.geometry_version,
    ) for slot_id in active_ids), key=lambda cell: cell.slot_id))
    return Snapshot(
        snapshot_id="snapshot:synthetic:1",
        selection_version="selection:synthetic:1",
        map_version=catalog.map_version,
        crosswalk_version="crosswalk:synthetic:1",
        formula_version=FORMULA_VERSION,
        geometry_version=geometry.geometry_version,
        start_utc=datetime(2026, 1, 1, tzinfo=UTC),
        end_utc=datetime(2026, 1, 2, tzinfo=UTC),
        timezone_name="UTC",
        observation_rule_versions=(),
        cell_states=cells,
        unassigned=(),
        unknown_time_observation_count=0,
    )


def test_twelve_profiles_have_one_unique_approved_axis_and_existing_animal():
    assert len(EGO_PROFILES) == 12
    assert {profile.axis_id for profile in EGO_PROFILES} == set(EXPECTED_AXES)
    assert len({profile.axis_id for profile in EGO_PROFILES}) == 12
    assert len({profile.animal for profile in EGO_PROFILES}) == 12
    assert next(profile.animal for profile in EGO_PROFILES
                if profile.axis_id == "preferences") == "Cat"
    assert tuple((profile.name, profile.animal) for profile in EGO_PROFILES) == (
        ("Collector", "Raven"), ("Explorer", "Fox"),
        ("Connoisseur", "Cat"), ("Creator", "Peacock"),
        ("Guardian", "Lion"), ("Balancer", "Elephant"),
        ("Navigator", "Sea turtle"), ("Driver", "Horse"),
        ("Thinker", "Owl"), ("Resonator", "Deer"),
        ("Shaper", "Squirrel"), ("Connector", "Wolf"),
    )


def test_snapshot_order_is_active_first_inactive_last_with_map_ties():
    snapshot = _snapshot(("pdm:v0.7-m4/preferences/r01/m001",))
    ordered = ordered_profiles(snapshot)

    assert len(ordered) == 12
    assert ordered[0].profile.axis_id == "preferences"
    assert ordered[0].active_cell_count == 1
    assert ordered[0].snapshot_id == snapshot.snapshot_id
    assert all(item.active_cell_count == 0 for item in ordered[1:])
    assert all(item.snapshot_id == snapshot.snapshot_id for item in ordered)
    assert tuple(item.profile.axis_id for item in ordered[1:]) == tuple(
        axis_id for axis_id in EXPECTED_AXES if axis_id != "preferences"
    )
    assert tuple(item.profile.axis_id for item in ordered_profiles(_snapshot())) == EXPECTED_AXES


def test_multiple_active_axes_use_map_ties_and_same_snapshot_counts():
    snapshot = _snapshot(("pdm:v0.7-m4/preferences/r01/m001",
                          "pdm:v0.7-m4/interest_topics/r01/m001"))
    states = ordered_profiles(snapshot)
    assert tuple(item.profile.axis_id for item in states[:2]) == ("interest_topics", "preferences")
    assert [(item.active_cell_count, item.observation_count) for item in states[:2]] == [
        (1, 1), (1, 1)
    ]
    assert all(not item.active for item in states[2:])


def test_unequal_display_brightness_sums_reorder_active_axes():
    low = "pdm:v0.7-m4/interest_topics/r01/m001"
    high_one = "pdm:v0.7-m4/preferences/r01/m001"
    high_two = "pdm:v0.7-m4/preferences/r01/m002"
    snapshot = _snapshot((low, high_one, high_two),
                         brightness_by_id={low: 0.6667, high_one: 0.5, high_two: 0.5})
    states = ordered_profiles(snapshot)
    assert tuple(item.profile.axis_id for item in states[:2]) == (
        "preferences", "interest_topics"
    )
    assert [(item.active_cell_count, item.observation_count) for item in states[:2]] == [
        (2, 2), (1, 1)
    ]


def test_display_cap_tie_uses_approved_map_order_not_raw_brightness_or_ui_order():
    first = "pdm:v0.7-m4/aesthetics_expression/r01/m001"
    second = "pdm:v0.7-m4/inquiry_depth/r01/m001"
    snapshot = _snapshot((first, second), brightness_by_id={first: 0.99, second: 0.9999})
    assert tuple(item.profile.axis_id for item in ordered_profiles(snapshot)[:2]) == (
        "aesthetics_expression", "inquiry_depth"
    )


def test_duplicate_approved_cell_cannot_be_counted_twice_for_profile_order():
    slot_id = "pdm:v0.7-m4/preferences/r01/m001"
    with pytest.raises(ValueError, match="duplicate"):
        ordered_profiles(_snapshot((slot_id, slot_id)))


def test_all_profiles_pin_approved_perspective_tone_and_expansion_topic():
    expected = {
        "interest_topics": ("발견·축적", "흩어진 관심을 담담히 연결", "반복해서 관심을 기울인 주제"),
        "inquiry_depth": ("호기심·탐색", "새로운 탐구의 맥락을 연결", "깊이 탐구한 문제와 맥락"),
        "preferences": ("취향·선택", "섬세하고 절제된 표현", "편안함·선호가 드러난 선택"),
        "aesthetics_expression": ("아름다움·표현", "감각적이고 상상력 있는 설명", "아름다움과 표현에 대한 관찰"),
        "core_values": ("신념·보호", "침착하고 단단한 말투", "지키고자 한 신념과 가치"),
        "decision_criteria": ("숙고·균형", "판단의 양면을 차분히 살핌", "결정에 사용한 기준과 맥락"),
        "goals_aspirations": ("방향·지속", "긴 시간의 변화에 주목", "시간에 따라 이어진 목표와 방향"),
        "motivation_drivers": ("열망·추진", "생동감 있지만 강요하지 않음", "행동을 움직인 동기와 욕구"),
        "thinking_style": ("사고·성찰", "논리적이고 성찰 중심", "생각을 풀어간 방식과 변화"),
        "emotional_responses": ("감응·섬세함", "부드럽고 비단정적인 언어", "감정의 울림과 그 맥락"),
        "behavior_patterns": ("반복·준비", "일상의 작은 습관을 구체화", "반복된 행동과 습관 변화"),
        "relationship_style": ("연결·공동체", "관계와 거리의 맥락을 살핌", "관계의 연결과 거리의 맥락"),
    }
    assert {profile.axis_id: (profile.perspective, profile.tone, profile.expansion_topic)
            for profile in EGO_PROFILES} == expected


def test_profile_order_rejects_a_nonapproved_snapshot():
    from dataclasses import replace

    with pytest.raises(ValueError, match="approved map and geometry"):
        ordered_profiles(replace(_snapshot(), map_version="pdm-map:fixture"))
