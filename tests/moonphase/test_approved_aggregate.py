"""Approved E92 cell aggregation from synthetic, authorized bridge output."""

from dataclasses import replace
from datetime import datetime, timezone
from hashlib import sha256
from pathlib import Path

import pytest

from eidos.hlm.embedding import MODEL_REVISION
from eidos.hlm.resolver import EvidenceContext, resolve_control_preference
from eidos.ingestion.parser import EvidenceSpan, IngestedMessage
from eidos.moonphase.aggregate import aggregate_approved
from eidos.moonphase.geometry import load_approved_geometry
from eidos.pdm.approved_bridge import (
    APPROVED_MEANING_ID,
    ApprovedMeaningHit,
    VerifiedEvidenceEligibility,
    project_approved_control_preference,
)
from eidos.pdm.domain import observation_from_evidence
from eidos.pdm.meaning_catalog import load_approved_catalog


UTC = timezone.utc
ROOT = Path(__file__).parents[2] / "docs/ontology/base-meanings"
TEXT = "저는 음량을 조절할 수 있어서 이 환경이 좋아요."
BOUNDS = dict(
    selection_version="synthetic-selection:approved:v1",
    start_utc=datetime(2026, 1, 1, tzinfo=UTC),
    end_utc=datetime(2026, 1, 2, tzinfo=UTC),
    timezone_name="UTC",
)


def _input(*, text=TEXT, source_time="2026-01-01T12:00:00+00:00", candidate=True,
           suffix="1"):
    evidence_id = f"synthetic-evidence-{suffix}"
    message_id = f"synthetic-message-{suffix}"
    observation_id = f"synthetic-observation-{suffix}"
    span = EvidenceSpan(evidence_id, message_id, "part-1", 0,
                        len(text), text, sha256(text.encode("utf-8")).hexdigest())
    message = IngestedMessage(message_id, 0, "user",
                              ({"content_part_id": "part-1", "type": "text", "text": text},),
                              f"synthetic://approved-aggregate/message-{suffix}", source_time,
                              "UTC" if source_time is not None else None,
                              source_time)
    resolution = resolve_control_preference(
        span.evidence_id, text, EvidenceContext(speaker="user", observation_type="direct_user")
    )
    observation = observation_from_evidence(
        message, span, observation_id=observation_id,
        observation_type="direct_user",
        observation_version="pdm-observation-rule:v0.7-m5-control-preference:v1",
        source_id="synthetic-source", source_revision="r1", resolver=None,
        precomputed_resolution=resolution,
    )
    approved = load_approved_catalog(ROOT)
    meaning = next(item for item in approved.meanings if item.production_id == APPROVED_MEANING_ID)
    hit = ApprovedMeaningHit(observation.observation_id, observation.evidence_id,
                             meaning.production_id, meaning.definition_sha256,
                             approved.map_version, MODEL_REVISION, 0.87, "candidate")
    eligibility = VerifiedEvidenceEligibility(
        observation.observation_id, observation.evidence_id, observation.source_id,
        observation.source_revision, observation.source_message_id,
        observation.content_part_id, observation.evidence_start, observation.evidence_end,
        observation.evidence_sha256_utf8, rights_current=True, selection_current=True,
    )
    projection = project_approved_control_preference(
        (observation,), approved,
        candidates={observation.observation_id: hit} if candidate else {},
        eligibility={observation.observation_id: eligibility},
    )
    return observation, approved, projection


def _aggregate(projection, **overrides):
    return aggregate_approved(
        projection.observations, projection.memberships, projection.unassigned,
        **(BOUNDS | overrides),
    )


def test_authorized_membership_lights_one_fixed_approved_cell_with_evidence_lineage():
    observation, approved, projection = _input()
    geometry = load_approved_geometry(approved)
    slot = next(item for item in geometry.slots if item.production_id == APPROVED_MEANING_ID)

    snapshot = _aggregate(projection)

    assert snapshot == _aggregate(projection)
    assert snapshot.map_version == approved.map_version
    assert snapshot.geometry_version == geometry.geometry_version
    assert snapshot.active_cell_count == 1
    cell, = snapshot.cell_states
    assert cell.slot_id == APPROVED_MEANING_ID
    assert cell.coordinates == slot.coordinates
    assert cell.observation_ids == (observation.observation_id,)
    assert cell.evidence_ids == (observation.evidence_id,)
    assert cell.frequency == 1
    assert cell.brightness == 0.5


def test_candidate_only_or_unassigned_never_lights_approved_cell():
    _, _, projection = _input(candidate=False)
    assert projection.memberships == ()
    snapshot = _aggregate(projection)
    assert snapshot.status == "empty"
    assert snapshot.cell_states == ()
    assert snapshot.unassigned_count == 1


def test_approved_aggregation_respects_date_and_unknown_time():
    _, _, projection = _input()
    outside = _aggregate(projection, start_utc=datetime(2026, 1, 2, tzinfo=UTC),
                         end_utc=datetime(2026, 1, 3, tzinfo=UTC))
    assert outside.cell_states == ()
    assert outside.unknown_time_count == 0

    _, _, unknown_projection = _input(source_time=None)
    unknown = _aggregate(unknown_projection)
    assert unknown.cell_states == ()
    assert unknown.unknown_time_count == 1


def test_two_independent_observations_accumulate_without_similarity_scaling():
    first, _, first_projection = _input()
    second, _, second_projection = _input(suffix="2")
    snapshot = aggregate_approved(
        (second, first),
        second_projection.memberships + first_projection.memberships,
        (), **BOUNDS,
    )
    cell, = snapshot.cell_states
    assert cell.frequency == 2
    assert cell.brightness == 0.6667
    assert cell.observation_count == 2
    assert cell.observation_ids == (first.observation_id, second.observation_id)
    assert cell.evidence_ids == (first.evidence_id, second.evidence_id)


def test_same_source_span_with_new_observation_id_cannot_inflate_brightness():
    first, _, projection = _input()
    duplicate = replace(first, observation_id="synthetic-observation-replay")
    membership, = projection.memberships
    with pytest.raises(ValueError, match="independent source spans"):
        aggregate_approved(
            (first, duplicate),
            (membership, replace(membership, observation_id=duplicate.observation_id)),
            (), **BOUNDS,
        )


def test_constructed_membership_cannot_light_unsupported_hlm_or_other_slot():
    observation, approved, projection = _input(text="저는 음량을 조절할 수 있어요.")
    assert projection.memberships == ()
    supported, _, supported_projection = _input()
    membership, = supported_projection.memberships
    with pytest.raises(ValueError, match="supported bridge"):
        aggregate_approved((observation,),
                           (replace(membership, observation_id=observation.observation_id),),
                           (), **BOUNDS)
    other_slot = next(item.production_id for item in approved.meanings
                      if item.production_id != APPROVED_MEANING_ID)
    with pytest.raises(ValueError, match="selected geometry"):
        aggregate_approved((supported,), (replace(membership, slot_id=other_slot),),
                           (), **BOUNDS)


def test_approved_cell_rejects_nonfrozen_coordinates_and_wrong_map_version():
    _, _, projection = _input()
    snapshot = _aggregate(projection)
    cell, = snapshot.cell_states
    with pytest.raises(ValueError, match="fixed geometry"):
        replace(cell, coordinates=(0.0, 0.0, 1.0))
    membership, = projection.memberships
    with pytest.raises(ValueError, match="map_version"):
        aggregate_approved(projection.observations,
                           (replace(membership, map_version="pdm-map:unapproved"),),
                           (), **BOUNDS)
