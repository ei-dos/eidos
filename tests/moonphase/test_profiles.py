"""EIDOS-94 profile identity and one-snapshot ordering contract."""

from datetime import datetime, timezone

import pytest

from eidos.moonphase.domain import CellState, FORMULA_VERSION, Snapshot
from eidos.moonphase.geometry import load_approved_geometry
from eidos.moonphase.profiles import EGO_PROFILES, ordered_profiles
from eidos.paths import ONTOLOGY_CATALOG_ROOT
from eidos.pdm.meaning_catalog import EXPECTED_AXES, load_approved_catalog


UTC = timezone.utc


def _snapshot(active_ids=()):
    catalog = load_approved_catalog(ONTOLOGY_CATALOG_ROOT)
    geometry = load_approved_geometry(catalog)
    slots = {slot.production_id: slot for slot in geometry.slots}
    cells = tuple(sorted((CellState(
        slot_id=slot_id,
        coordinates=slots[slot_id].coordinates,
        frequency=1.0,
        brightness=0.5,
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


def test_snapshot_order_is_active_first_inactive_last_with_fixed_ties():
    snapshot = _snapshot(("pdm:v0.7-m4/preferences/r01/m001",))
    ordered = ordered_profiles(snapshot)

    assert len(ordered) == 12
    assert ordered[0].profile.axis_id == "preferences"
    assert ordered[0].active_cell_count == 1
    assert ordered[0].snapshot_id == snapshot.snapshot_id
    assert all(item.active_cell_count == 0 for item in ordered[1:])
    assert all(item.snapshot_id == snapshot.snapshot_id for item in ordered)
    assert tuple(item.profile.axis_id for item in ordered[1:]) == tuple(
        profile.axis_id for profile in EGO_PROFILES if profile.axis_id != "preferences"
    )
    assert tuple(item.profile for item in ordered_profiles(_snapshot())) == EGO_PROFILES


def test_multiple_active_axes_keep_navigation_tie_order_and_same_snapshot_counts():
    snapshot = _snapshot(("pdm:v0.7-m4/preferences/r01/m001",
                          "pdm:v0.7-m4/interest_topics/r01/m001"))
    states = ordered_profiles(snapshot)
    assert tuple(item.profile.axis_id for item in states[:2]) == (
        "interest_topics", "preferences"
    )
    assert [(item.active_cell_count, item.observation_count) for item in states[:2]] == [
        (1, 1), (1, 1)
    ]
    assert all(not item.active for item in states[2:])


def test_profile_order_rejects_a_nonapproved_snapshot():
    from dataclasses import replace

    with pytest.raises(ValueError, match="approved map and geometry"):
        ordered_profiles(replace(_snapshot(), map_version="pdm-map:fixture"))
