"""EIDOS-106 synthetic axis-core reuse and dated sparse-direction tests."""

from datetime import datetime, timezone
from dataclasses import replace
from functools import lru_cache
from hashlib import sha256

import pytest

from eidos.hlm.embedding import EMBEDDING_VERSION, MODEL_REVISION
from eidos.moonphase.directional import AxisFit, SimilarityHit
from eidos.moonphase.directional_stats import (
    AxisVectorBatch,
    build_center_directional_states,
    build_evidence_axis_cores,
)
from eidos.pdm.catalog_matching import SIMILARITY_CROSSWALK_VERSION, SIMILARITY_REASON
from eidos.pdm.domain import Membership, Observation
from eidos.pdm.meaning_catalog import APPROVED_MAP_VERSION, EXPECTED_AXES
from eidos.pdm.meaning_catalog import load_approved_catalog
from eidos.paths import ONTOLOGY_CATALOG_ROOT


UTC = timezone.utc
VECTOR = (1.0,) + (0.0,) * 1023
PREFERENCE = "pdm:v0.7-m4/preferences/r01/m001"
TOPIC = "pdm:v0.7-m4/interest_topics/r01/m001"
BOUNDS = (datetime(2026, 1, 1, tzinfo=UTC), datetime(2026, 1, 2, tzinfo=UTC))


def _observation(suffix, when="2026-01-01T12:00:00+00:00"):
    return Observation(
        observation_id=f"synthetic-observation-{suffix}",
        observation_version="synthetic-observation-rule:v1",
        observation_type="direct_user",
        evidence_id=f"synthetic-evidence-{suffix}",
        source_id="synthetic-source", source_revision="r1",
        source_message_id=f"synthetic-message-{suffix}",
        source_message_locator=f"synthetic://message/{suffix}",
        content_part_id="part-1", source_role="user",
        evidence_start=0, evidence_end=1,
        evidence_sha256_utf8=sha256(suffix.encode()).hexdigest(),
        source_time_original=when,
        source_time_zone="UTC" if when is not None else None,
        source_time_utc=when,
        source_time_state="known" if when is not None else "unknown",
    )


@lru_cache(maxsize=1)
def _approved_rules():
    catalog = load_approved_catalog(ONTOLOGY_CATALOG_ROOT)
    return {meaning.production_id: meaning.rule_sha256 for meaning in catalog.meanings}


def _membership(observation, meaning_id, similarity=0.8):
    return Membership(
        observation_id=observation.observation_id,
        slot_id=meaning_id,
        map_version=APPROVED_MAP_VERSION,
        crosswalk_version=SIMILARITY_CROSSWALK_VERSION,
        reason=SIMILARITY_REASON,
        weight=1.0,
        cosine_similarity=similarity,
        model_revision=MODEL_REVISION,
        embedding_version=EMBEDDING_VERSION,
        rule_sha256=_approved_rules()[meaning_id],
    )


@pytest.fixture(scope="module")
def axis_vectors():
    return AxisVectorBatch(
        map_version=APPROVED_MAP_VERSION,
        model_revision=MODEL_REVISION,
        embedding_version=EMBEDDING_VERSION,
        by_axis={axis_id: tuple(
            (f"pdm:v0.7-m4/{axis_id}/r{region:02d}/m{slot:03d}", VECTOR)
            for region in range(1, 10) for slot in range(1, 101)
        ) for axis_id in EXPECTED_AXES},
    )


def _fixed_fit(evidence_id, _vector, axis_id, _axis_vectors):
    return AxisFit(evidence_id, axis_id, tuple(SimilarityHit(
        f"pdm:v0.7-m4/{axis_id}/r01/m{slot:03d}", 0.8,
    ) for slot in range(1, 4)))


def test_complete_axis_core_uses_m1_cosine_comparison_without_model_call(axis_vectors):
    observation = _observation("cosine")
    core = build_evidence_axis_cores(
        (observation,), {observation.evidence_id: VECTOR}, axis_vectors,
    )[observation.evidence_id]
    assert len(core.fits) == 12
    assert tuple(fit.target_axis_id for fit in core.fits) == EXPECTED_AXES
    assert all(fit.score == 1.0 for fit in core.fits)
    assert core.fit_for("preferences").top_three[0].meaning_id == PREFERENCE


def test_two_centers_share_one_evidence_axis_comparison_and_retain_lineage(axis_vectors):
    observation = _observation("shared")
    calls = []

    def compare(evidence_id, vector, axis_id, vectors):
        calls.append((evidence_id, axis_id))
        return _fixed_fit(evidence_id, vector, axis_id, vectors)

    cores = build_evidence_axis_cores(
        (observation,), {observation.evidence_id: VECTOR}, axis_vectors,
        fit_axis=compare,
    )
    states = build_center_directional_states(
        (observation,), (_membership(observation, PREFERENCE),
                         _membership(observation, TOPIC)), cores,
        start_utc=BOUNDS[0], end_utc=BOUNDS[1],
    )

    assert len(calls) == 12
    assert {axis_id for _, axis_id in calls} == set(EXPECTED_AXES)
    assert len(cores) == 1
    assert {state.meaning_id for state in states} == {PREFERENCE, TOPIC}
    for state in states:
        assert state.statistics.n == 1
        assert state.statistics.sum_similarity == pytest.approx(0.8)
        assert len(state.statistics.weighted_axis_sums) == 11
        assert all(value == pytest.approx(0.64)
                   for _, value in state.statistics.weighted_axis_sums)
        assert len(state.core_values) == 12
        assert state.core_values == pytest.approx((0.8,) * 12)
        assert state.core_values[EXPECTED_AXES.index(state.meaning_id.split("/")[1])] == pytest.approx(0.8)
        assert state.observation_ids == (observation.observation_id,)
        assert state.evidence_ids == (observation.evidence_id,)
        assert state.unknown_time_observation_ids == ()
        assert state.directional.center_display_brightness == 80
        assert len(state.directional.peripheral) == 99
        assert len(state.sparse_lights) == 100
        assert all(1 <= light.display_brightness <= 99 for light in state.sparse_lights)
    assert states == build_center_directional_states(
        (observation,), (_membership(observation, TOPIC),
                         _membership(observation, PREFERENCE)), cores,
        start_utc=BOUNDS[0], end_utc=BOUNDS[1],
    )


def test_unknown_time_retains_ids_but_adds_no_dated_light(axis_vectors):
    unknown = _observation("unknown", when=None)
    cores = build_evidence_axis_cores(
        (unknown,), {unknown.evidence_id: VECTOR}, axis_vectors, fit_axis=_fixed_fit,
    )
    state, = build_center_directional_states(
        (unknown,), (_membership(unknown, PREFERENCE),), cores,
        start_utc=BOUNDS[0], end_utc=BOUNDS[1],
    )
    assert state.statistics.n == 0
    assert state.sparse_lights == ()
    assert state.evidence_ids == ()
    assert state.unknown_time_observation_ids == (unknown.observation_id,)
    assert state.unknown_time_evidence_ids == (unknown.evidence_id,)


def test_duplicate_evidence_counts_once_and_invalid_rule_cannot_light(axis_vectors):
    first = _observation("shared")
    duplicate = replace(first, observation_id="synthetic-observation-second-import")
    cores = build_evidence_axis_cores(
        (duplicate, first), {first.evidence_id: VECTOR}, axis_vectors, fit_axis=_fixed_fit,
    )
    membership = _membership(first, PREFERENCE)
    with pytest.raises(ValueError, match="approved meaning rule"):
        build_center_directional_states(
            (first,), (replace(membership, rule_sha256="b" * 64),), cores,
            start_utc=BOUNDS[0], end_utc=BOUNDS[1],
        )
    state, = build_center_directional_states(
        (duplicate, first), (replace(membership, observation_id=duplicate.observation_id),
                             membership), cores, start_utc=BOUNDS[0], end_utc=BOUNDS[1],
    )
    assert state.statistics.n == 1
    assert state.observation_ids == tuple(sorted((first.observation_id,
                                                  duplicate.observation_id)))
    assert state.evidence_ids == (first.evidence_id,)
    assert state.directional.center_display_brightness == 80


def test_same_evidence_id_with_changed_source_locator_is_not_replay(axis_vectors):
    original = _observation("locator")
    changed = replace(
        original,
        observation_id="synthetic-observation-changed-locator",
        source_message_locator="synthetic://different-message-location",
    )
    with pytest.raises(ValueError, match="conflicting source or time lineage"):
        build_evidence_axis_cores(
            (original, changed), {original.evidence_id: VECTOR}, axis_vectors,
            fit_axis=_fixed_fit,
        )


def test_same_source_locator_replay_reuses_one_twelve_axis_core(axis_vectors):
    original = _observation("replay")
    replay = replace(original, observation_id="synthetic-observation-replay-import")
    calls = []

    def compare(evidence_id, vector, axis_id, vectors):
        calls.append((evidence_id, axis_id))
        return _fixed_fit(evidence_id, vector, axis_id, vectors)

    cores = build_evidence_axis_cores(
        (replay, original), {original.evidence_id: VECTOR}, axis_vectors,
        fit_axis=compare,
    )
    assert tuple(cores) == (original.evidence_id,)
    assert len(calls) == 12


def test_zero_center_similarity_has_no_sparse_lights(axis_vectors):
    observation = _observation("zero")
    cores = build_evidence_axis_cores(
        (observation,), {observation.evidence_id: VECTOR}, axis_vectors,
        fit_axis=_fixed_fit,
    )
    state, = build_center_directional_states(
        (observation,), (_membership(observation, PREFERENCE, similarity=0.0),), cores,
        start_utc=BOUNDS[0], end_utc=BOUNDS[1],
    )
    assert state.statistics.n == 1
    assert state.statistics.sum_similarity == 0.0
    assert state.core_values == (0.0,) * 12
    assert state.sparse_lights == ()


def test_changed_evidence_updates_only_its_linked_center(axis_vectors):
    shared = _observation("shared")
    added = _observation("added")
    cores = build_evidence_axis_cores(
        (shared, added), {shared.evidence_id: VECTOR, added.evidence_id: VECTOR},
        axis_vectors, fit_axis=_fixed_fit,
    )
    base_links = (_membership(shared, PREFERENCE), _membership(shared, TOPIC))
    before = {state.meaning_id: state for state in build_center_directional_states(
        (shared, added), base_links, cores, start_utc=BOUNDS[0], end_utc=BOUNDS[1],
    )}
    after = {state.meaning_id: state for state in build_center_directional_states(
        (shared, added), base_links + (_membership(added, PREFERENCE),), cores,
        start_utc=BOUNDS[0], end_utc=BOUNDS[1],
    )}
    assert after[TOPIC] == before[TOPIC]
    assert after[PREFERENCE].statistics.n == 2
    assert after[PREFERENCE].evidence_ids == (added.evidence_id, shared.evidence_id)
    assert after[PREFERENCE].directional.center_display_brightness == 80
