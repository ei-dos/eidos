from __future__ import annotations

from dataclasses import FrozenInstanceError, replace
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import pytest

from eidos.hlm import resolve_fixture_candidate
from eidos.ingestion import parse_document
from eidos.moonphase import aggregate_fixture, utc_bounds_for_local_dates
from eidos.moonphase.domain import (
    ALTERNATE_GEOMETRY_VERSION,
    FORMULA_VERSION,
    GEOMETRY_VERSION,
    SLOT_A,
    SLOT_B,
    SLOT_C,
    Snapshot,
)
from eidos.pdm import Observation, observation_from_evidence
from eidos.pdm.crosswalk import (
    ALTERNATE_CROSSWALK_VERSION,
    ALTERNATE_MAP_VERSION,
    MAP_VERSION,
    project_fixture_crosswalk,
)

FIXTURE = Path(__file__).parents[1] / "fixtures" / "m1_synthetic.json"
OBSERVATION_VERSION = "pdm-observation-rule:m2-fixture:v0.1.0"
CROSSWALK_VERSION = "pdm-crosswalk:m2-fixture:v0.1.0"
SELECTION_VERSION = "pdm-selection:m2-fixture:v0.1.0"
UTC = timezone.utc


def _fixture_inputs():
    conversation = parse_document(FIXTURE.read_bytes())
    messages = {message.source_message_id: message for message in conversation.messages}
    observations: list[Observation] = []
    for span in conversation.evidence_spans:
        observation = observation_from_evidence(
            messages[span.source_message_id],
            span,
            resolver=resolve_fixture_candidate, observation_id=f"pdm-observation:{span.evidence_id}",
            observation_type="direct_user",
            observation_version=OBSERVATION_VERSION,
            source_id=conversation.provenance.source_id,
            source_revision=conversation.provenance.source_revision,
        )
        if observation is not None:
            observations.append(observation)
    projection = project_fixture_crosswalk(observations)
    return tuple(observations), projection.memberships, projection.unassigned


def _aggregate(start: datetime, end: datetime, *, selection_version: str = SELECTION_VERSION):
    observations, memberships, unassigned = _fixture_inputs()
    return aggregate_fixture(
        observations,
        memberships,
        unassigned,
        selection_version=selection_version,
        start_utc=start,
        end_utc=end,
        timezone_name="UTC",
    )


def _cell(snapshot: Snapshot, slot_id: str):
    return next(item for item in snapshot.cell_states if item.slot_id == slot_id)


def test_jan_1_utc_has_two_cells_with_expected_brightness_and_lineage():
    snapshot = _aggregate(datetime(2026, 1, 1, tzinfo=UTC), datetime(2026, 1, 2, tzinfo=UTC))

    assert len(snapshot.cell_states) == 2
    assert _cell(snapshot, SLOT_A).frequency == 1
    assert _cell(snapshot, SLOT_A).brightness == 0.5
    assert _cell(snapshot, SLOT_B).frequency == 1
    assert _cell(snapshot, SLOT_B).brightness == 0.5
    assert snapshot.unknown_time_observation_count == 1
    assert snapshot.status == "ready"
    assert snapshot.active_cell_count == 2
    assert snapshot.unknown_time_count == 1
    assert snapshot.unassigned_count == 1
    assert [(item.observation_id, item.reason) for item in snapshot.unassigned] == [
        ("pdm-observation:E4", "ambiguous")
    ]
    assert all(item.selection_version == SELECTION_VERSION for item in snapshot.cell_states)
    assert snapshot.map_version == MAP_VERSION
    assert snapshot.crosswalk_version == CROSSWALK_VERSION
    assert snapshot.formula_version == FORMULA_VERSION
    assert snapshot.geometry_version == GEOMETRY_VERSION
    assert snapshot.observation_rule_versions == (OBSERVATION_VERSION,)
    assert _cell(snapshot, SLOT_A).geometry_version == GEOMETRY_VERSION


def test_jan_2_utc_only_has_e3_at_a_and_omits_zero_frequency_b():
    snapshot = _aggregate(datetime(2026, 1, 2, tzinfo=UTC), datetime(2026, 1, 3, tzinfo=UTC))

    assert [(item.slot_id, item.frequency, item.brightness) for item in snapshot.cell_states] == [
        (SLOT_A, 1, 0.5)
    ]
    assert snapshot.unknown_time_observation_count == 1


def test_zero_weight_membership_does_not_activate_or_count_a_cell():
    observations, memberships, unassigned = _fixture_inputs()
    zeroed = tuple(
        replace(item, weight=0.0) if item.observation_id == "pdm-observation:E2" else item
        for item in memberships
    )
    snapshot = aggregate_fixture(
        observations,
        zeroed,
        unassigned,
        selection_version=SELECTION_VERSION,
        start_utc=datetime(2026, 1, 1, tzinfo=UTC),
        end_utc=datetime(2026, 1, 2, tzinfo=UTC),
    )

    assert [item.slot_id for item in snapshot.cell_states] == [SLOT_A]
    assert _cell(snapshot, SLOT_A).observation_ids == ("pdm-observation:E1",)


def test_jan_1_through_2_counts_e1_e3_e5_unknown_time_and_preserves_coordinates():
    snapshot = _aggregate(datetime(2026, 1, 1, tzinfo=UTC), datetime(2026, 1, 3, tzinfo=UTC))

    assert {item.slot_id: (item.frequency, item.brightness) for item in snapshot.cell_states} == {
        SLOT_A: (2, 0.6667),
        SLOT_B: (1, 0.5),
    }
    assert _cell(snapshot, SLOT_A).coordinates == (0.0, 0.525731, 0.850651)
    assert _cell(snapshot, SLOT_B).coordinates == (0.525731, 0.850651, 0.0)
    assert _cell(snapshot, SLOT_A).observation_ids == (
        "pdm-observation:E1",
        "pdm-observation:E3",
    )
    assert snapshot.unknown_time_observation_count == 1


def test_alternate_fixture_c_has_distinct_snapshot_and_preserves_default_gold():
    observations, default_links, unassigned = _fixture_inputs()
    alternate = project_fixture_crosswalk(observations, fixture_mode="v0.2.0")
    bounds = dict(selection_version=SELECTION_VERSION,
                  start_utc=datetime(2026, 1, 1, tzinfo=UTC),
                  end_utc=datetime(2026, 1, 3, tzinfo=UTC))
    original = aggregate_fixture(observations, default_links, unassigned, **bounds)
    remapped = aggregate_fixture(observations, alternate.memberships, alternate.unassigned,
                                 fixture_mode="v0.2.0", **bounds)

    assert remapped.snapshot_id != original.snapshot_id
    assert remapped == aggregate_fixture(observations, alternate.memberships,
                                         alternate.unassigned, fixture_mode="v0.2.0", **bounds)
    assert {cell.slot_id: (cell.frequency, cell.brightness) for cell in remapped.cell_states} == {
        SLOT_C: (2, 0.6667), SLOT_B: (1, 0.5),
    }
    assert _cell(remapped, SLOT_C).coordinates == (0.850651, 0.0, 0.525731)
    assert remapped.map_version == ALTERNATE_MAP_VERSION
    assert remapped.crosswalk_version == ALTERNATE_CROSSWALK_VERSION
    assert remapped.geometry_version == ALTERNATE_GEOMETRY_VERSION
    assert remapped.formula_version == original.formula_version
    assert remapped.observation_rule_versions == original.observation_rule_versions
    assert remapped.unknown_time_count == 1
    assert remapped.unassigned == original.unassigned
    assert {cell.slot_id: cell.frequency for cell in original.cell_states} == {SLOT_A: 2, SLOT_B: 1}

    with pytest.raises(ValueError, match="map_version"):
        aggregate_fixture(observations, default_links, unassigned,
                          fixture_mode="v0.2.0", **bounds)


def test_unknown_time_is_not_in_a_dated_cell_and_e6_is_absent():
    observations, memberships, unassigned = _fixture_inputs()
    snapshot = aggregate_fixture(
        observations,
        memberships,
        unassigned,
        selection_version=SELECTION_VERSION,
        start_utc=datetime(1900, 1, 1, tzinfo=UTC),
        end_utc=datetime(2200, 1, 1, tzinfo=UTC),
        timezone_name="UTC",
    )

    assert all("E5" not in item.observation_ids for item in snapshot.cell_states)
    assert snapshot.unknown_time_observation_count == 1
    assert {item.evidence_id for item in observations} == {"E1", "E2", "E3", "E4", "E5"}
    assert all(item.evidence_id != "E6" for item in observations)


def test_empty_snapshot_exposes_derived_status_and_summary_counts():
    snapshot = _aggregate(datetime(1900, 1, 1, tzinfo=UTC), datetime(1900, 1, 2, tzinfo=UTC))

    assert snapshot.status == "empty"
    assert snapshot.active_cell_count == 0
    assert snapshot.unknown_time_count == 1
    assert snapshot.unassigned_count == 1


def test_interval_is_half_open_including_start_and_excluding_end():
    observations, memberships, unassigned = _fixture_inputs()
    jan1_start = datetime(2026, 1, 1, 9, tzinfo=UTC)
    jan2_start = datetime(2026, 1, 2, 9, tzinfo=UTC)
    original = {item.evidence_id: item for item in observations}
    at_start = replace(original["E1"], source_time_utc=jan1_start.isoformat().replace("+00:00", "Z"))
    at_end = replace(original["E3"], source_time_utc=jan2_start.isoformat().replace("+00:00", "Z"))
    modified = tuple(at_start if item.evidence_id == "E1" else at_end if item.evidence_id == "E3" else item for item in observations)

    snapshot = aggregate_fixture(
        modified,
        memberships,
        unassigned,
        selection_version=SELECTION_VERSION,
        start_utc=jan1_start,
        end_utc=jan2_start,
    )

    assert {item.slot_id: item.frequency for item in snapshot.cell_states} == {SLOT_A: 1, SLOT_B: 1}
    assert _cell(snapshot, SLOT_A).observation_ids == ("pdm-observation:E1",)


def test_seoul_local_jan_2_converts_to_expected_utc_half_open_bounds():
    start, end = utc_bounds_for_local_dates(date(2026, 1, 2), date(2026, 1, 2), "Asia/Seoul")
    assert start == datetime(2026, 1, 1, 15, tzinfo=UTC)
    assert end == datetime(2026, 1, 2, 15, tzinfo=UTC)


@pytest.mark.parametrize(
    ("day", "expected_start", "expected_end", "hours"),
    [
        (date(2026, 3, 8), datetime(2026, 3, 8, 5, tzinfo=UTC), datetime(2026, 3, 9, 4, tzinfo=UTC), 23),
        (date(2026, 11, 1), datetime(2026, 11, 1, 4, tzinfo=UTC), datetime(2026, 11, 2, 5, tzinfo=UTC), 25),
    ],
)
def test_new_york_dst_local_days_use_real_23_or_25_hour_bounds(day, expected_start, expected_end, hours):
    start, end = utc_bounds_for_local_dates(day, day, "America/New_York")
    assert start == expected_start
    assert end == expected_end
    assert (end - start).total_seconds() == hours * 3600


def test_deterministic_replay_immutability_and_snapshot_identity_lineage():
    observations, memberships, unassigned = _fixture_inputs()
    original = tuple(observations)
    args = dict(
        selection_version=SELECTION_VERSION,
        start_utc=datetime(2026, 1, 1, tzinfo=UTC),
        end_utc=datetime(2026, 1, 3, tzinfo=UTC),
    )
    first = aggregate_fixture(observations, memberships, unassigned, **args)
    replay = aggregate_fixture(observations, memberships, unassigned, **args)

    assert first == replay
    assert first.snapshot_id == replay.snapshot_id
    assert first.snapshot_id.startswith("moonphase-snapshot:sha256:")
    assert tuple(observations) == original
    assert all(actual is expected for actual, expected in zip(observations, original))
    assert all(item.map_version == MAP_VERSION for item in first.cell_states)
    assert all(item.crosswalk_version == CROSSWALK_VERSION for item in first.cell_states)
    assert all(item.formula_version == FORMULA_VERSION for item in first.cell_states)
    assert all(item.geometry_version == GEOMETRY_VERSION for item in first.cell_states)
    changed_selection = aggregate_fixture(
        observations,
        memberships,
        unassigned,
        **{**args, "selection_version": "pdm-selection:changed"},
    )
    assert changed_selection.snapshot_id != first.snapshot_id
    assert changed_selection.cell_states[0].selection_version == "pdm-selection:changed"
    with pytest.raises(FrozenInstanceError):
        first.cell_states[0].brightness = 0.9


def test_source_identity_and_evidence_digest_are_part_of_snapshot_identity():
    observations, memberships, unassigned = _fixture_inputs()
    args = dict(
        selection_version=SELECTION_VERSION,
        start_utc=datetime(2026, 1, 1, tzinfo=UTC),
        end_utc=datetime(2026, 1, 3, tzinfo=UTC),
    )
    original = aggregate_fixture(observations, memberships, unassigned, **args)
    changed_observations = tuple(
        replace(item, source_id="synthetic:other-source", evidence_sha256_utf8="f" * 64)
        if item.observation_id == "pdm-observation:E1"
        else item
        for item in observations
    )
    changed = aggregate_fixture(changed_observations, memberships, unassigned, **args)

    assert changed.snapshot_id != original.snapshot_id
    assert tuple((item.slot_id, item.observation_ids) for item in changed.cell_states) == tuple(
        (item.slot_id, item.observation_ids) for item in original.cell_states
    )


@pytest.mark.parametrize(
    ("field", "bad_value"),
    [
        ("selection_version", "selection:other"),
        ("map_version", "map:other"),
        ("crosswalk_version", "crosswalk:other"),
        ("formula_version", "formula:other"),
        ("geometry_version", ALTERNATE_GEOMETRY_VERSION),
    ],
)
def test_cell_state_lineage_must_match_parent_snapshot(field, bad_value):
    snapshot = _aggregate(datetime(2026, 1, 1, tzinfo=UTC), datetime(2026, 1, 3, tzinfo=UTC))
    mismatched_cell = replace(snapshot.cell_states[0], **{field: bad_value})

    with pytest.raises(ValueError, match="lineage must match"):
        replace(snapshot, cell_states=(mismatched_cell, *snapshot.cell_states[1:]))


def test_unknown_time_and_bad_utc_bounds_are_not_inferred():
    observations, memberships, unassigned = _fixture_inputs()
    with pytest.raises(ValueError, match="must be supplied in UTC"):
        aggregate_fixture(
            observations,
            memberships,
            unassigned,
            selection_version=SELECTION_VERSION,
            start_utc=datetime(2026, 1, 1, tzinfo=timezone(timedelta(hours=9))),
            end_utc=datetime(2026, 1, 2, tzinfo=UTC),
        )


def test_local_date_selection_rejects_unknown_zone_and_reversed_dates():
    with pytest.raises(ValueError, match="unknown IANA timezone"):
        utc_bounds_for_local_dates(date(2026, 1, 1), date(2026, 1, 1), "Mars/Olympus")
    with pytest.raises(ValueError, match="must not be after"):
        utc_bounds_for_local_dates(date(2026, 1, 2), date(2026, 1, 1), "UTC")
