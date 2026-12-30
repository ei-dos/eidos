"""Synthetic v0.9 M1 address, direction and decay proofs; no pilot records."""

from hashlib import sha256
from itertools import islice
import math
import struct
from dataclasses import replace

import pytest

from eidos.moonphase.directional import (
    AxisFit,
    EvidenceDirection,
    SimilarityHit,
    directional_brightness,
    iter_direction_addresses,
    pack_approved_directions,
    top_three_axis_fit,
)
from eidos.moonphase.geometry import load_approved_geometry
from eidos.paths import ONTOLOGY_CATALOG_ROOT
from eidos.pdm.meaning_catalog import EXPECTED_AXES, load_approved_catalog


MEANING_ID = "pdm:v0.7-m4/preferences/r01/m001"
SOURCE_AXIS = "preferences"
TARGET_AXIS = "interest_topics"


@pytest.fixture(scope="module")
def approved_geometry():
    return load_approved_geometry(load_approved_catalog(ONTOLOGY_CATALOG_ROOT))


def _digest_addresses(geometry):
    digest = sha256()
    count = 0
    for item in iter_direction_addresses(geometry):
        digest.update((item.address_id + "|" + ",".join(format(v, ".15f")
                                                     for v in item.coordinates) + "\n").encode())
        count += 1
    return count, digest.hexdigest()


def test_repeated_full_address_hash_and_fixed_center(approved_geometry):
    first = _digest_addresses(approved_geometry)
    assert first[0] == 1_080_000
    assert first == _digest_addresses(approved_geometry)
    first_hundred = tuple(islice(iter_direction_addresses(approved_geometry), 100))
    assert len(first_hundred) == 100
    assert first_hundred[0].meaning_id == approved_geometry.slots[0].production_id
    assert first_hundred[0].target_axis_id is None
    assert first_hundred[0].coordinates == approved_geometry.slots[0].coordinates
    assert len({item.address_id for item in first_hundred}) == 100
    assert len({item.coordinates for item in first_hundred}) == 100
    assert {item.distance_level for item in first_hundred[1:]} == set(range(1, 10))
    assert {item.target_axis_id for item in first_hundred[1:]} == (
        set(EXPECTED_AXES) - {approved_geometry.slots[0].axis_id}
    )
    assert all(math.isclose(math.sqrt(sum(x*x for x in item.coordinates)), 1.0,
                            abs_tol=1e-12) for item in first_hundred)
    center = first_hundred[0].coordinates
    nearest = min(math.acos(max(-1.0, min(1.0, sum(a*b for a, b in zip(
        center, other.coordinates))))) for other in approved_geometry.slots[1:])
    outer = max(math.acos(max(-1.0, min(1.0, sum(a*b for a, b in zip(
        center, item.coordinates))))) for item in first_hundred[1:])
    assert outer < nearest / 2


def test_changed_approved_geometry_cannot_reuse_a_frozen_table_label(approved_geometry):
    first, *remaining = approved_geometry.slots
    tampered = replace(approved_geometry, slots=(replace(first, coordinates=(0.0, 0.0, 1.0)),
                                                 *remaining))
    with pytest.raises(ValueError, match="byte-pinned"):
        next(iter_direction_addresses(tampered))


def test_gpu_pack_matches_every_approved_address_index_and_sampled_position(approved_geometry):
    packed = pack_approved_directions(approved_geometry)
    assert packed.count == 1_080_000
    assert len(packed.positions_f32le) == 1_080_000 * 3 * 4
    assert packed.address_version == next(iter_direction_addresses(approved_geometry)).address_version
    samples = {0, 1, 9, 10, 99, 100, 5_400, 539_999, 1_079_900, 1_079_999}
    sparse = directional_brightness(
        MEANING_ID, (EvidenceDirection("evidence:sparse", 0.9),),
        _fits("evidence:sparse", 0.8),
    )
    sparse_id = sparse.peripheral[0].address_id
    sparse_index = None
    for index, address in enumerate(iter_direction_addresses(approved_geometry)):
        assert packed.index_of(address.address_id) == index
        if index in samples:
            xyz = struct.unpack_from("<fff", packed.positions_f32le, index * 12)
            assert xyz == pytest.approx(address.coordinates, abs=1e-7)
        if address.address_id == sparse_id:
            sparse_index = index
    assert index + 1 == packed.count
    assert sparse_index is not None
    assert packed.index_of(sparse_id) == sparse_index
    with pytest.raises(ValueError, match="outside the approved directional layout"):
        packed.index_of("unversioned|" + MEANING_ID + "|center")


def _unit(x, y):
    return (x, y) + (0.0,) * 1022


def test_top_three_of_nine_hundred_approved_axis_vectors_tracks_raw_cosines():
    axis_id = TARGET_AXIS
    ids = tuple(f"pdm:v0.7-m4/{axis_id}/r{region:02d}/m{slot:03d}"
                for region in range(1, 10) for slot in range(1, 101))
    vectors = tuple((meaning_id, _unit(*vector)) for meaning_id, vector in zip(
        ids[:3], ((1.0, 0.0), (0.8, 0.6), (0.6, 0.8)), strict=True
    ))
    vectors += tuple((meaning_id, _unit(0.0, 1.0)) for meaning_id in ids[3:])
    # The fixture must still represent the entire 900-meaning approved axis.
    assert len(vectors) == 900
    fit = top_three_axis_fit("evidence:1", _unit(1.0, 0.0), axis_id, vectors)
    assert fit.target_axis_id == axis_id
    assert [hit.meaning_id for hit in fit.top_three] == [row[0] for row in vectors[:3]]
    assert [hit.cosine_similarity for hit in fit.top_three] == pytest.approx((1.0, 0.8, 0.6))
    assert fit.score == pytest.approx(0.8)


def _fits(evidence_id, special_score):
    return tuple(AxisFit(evidence_id, axis_id, tuple(SimilarityHit(
        f"pdm:v0.7-m4/{axis_id}/r01/m{index:03d}",
        special_score if axis_id == TARGET_AXIS else 0.0,
    ) for index in range(1, 4))) for axis_id in EXPECTED_AXES if axis_id != SOURCE_AXIS)


def test_zero_evidence_or_zero_denominator_never_lights_center_or_periphery():
    empty = directional_brightness(MEANING_ID, (), ())
    zero = directional_brightness(MEANING_ID, (EvidenceDirection("evidence:zero", 0.0),), ())
    for result in (empty, zero):
        assert result.center_brightness == 0.0
        assert result.center_display_brightness == 0
        assert len(result.peripheral) == 99
        assert all(item.display_brightness == 0 for item in result.peripheral)


def test_weighted_direction_nine_level_decay_dedup_and_peripheral_cap():
    evidence = (EvidenceDirection("evidence:1", 0.9), EvidenceDirection("evidence:2", 0.3))
    fits = _fits("evidence:1", 0.8) + _fits("evidence:2", 0.2)
    result = directional_brightness(MEANING_ID, evidence, fits)
    replay = directional_brightness(MEANING_ID, evidence + (evidence[0],), fits)
    assert replay == result
    assert result.evidence == evidence
    assert result.evidence_ids == ("evidence:1", "evidence:2")
    assert result.center_brightness == pytest.approx(0.6)
    assert result.center_display_brightness == 60
    target = [item for item in result.peripheral if item.target_axis_id == TARGET_AXIS]
    assert len(target) == 9
    assert target[0].axis_fit == pytest.approx(0.65)
    assert target[0].brightness == pytest.approx(0.6 * 0.65 * math.exp(-1 / (2 * 3.4**2)))
    assert [item.brightness for item in target] == sorted(
        (item.brightness for item in target), reverse=True
    )
    assert all(item.brightness <= result.center_brightness
               and item.display_brightness <= result.center_display_brightness
               for item in result.peripheral)
    assert all(item.display_brightness == 0 for item in result.peripheral
               if item.target_axis_id != TARGET_AXIS)
    with pytest.raises(ValueError, match="conflicting duplicate evidence"):
        directional_brightness(MEANING_ID,
                               evidence + (EvidenceDirection("evidence:1", 0.4),), fits)


def test_frozen_bright_and_dim_decay_examples():
    bright = directional_brightness(
        MEANING_ID, (EvidenceDirection("evidence:bright", 0.99),),
        _fits("evidence:bright", 0.8),
    )
    dim = directional_brightness(
        MEANING_ID, (EvidenceDirection("evidence:dim", 0.1),),
        _fits("evidence:dim", 0.8),
    )
    def levels(result):
        return {item.distance_level: item.display_brightness
                for item in result.peripheral if item.target_axis_id == TARGET_AXIS}
    assert bright.center_display_brightness == 99
    assert [levels(bright)[level] for level in (1, 5, 9)] == [78, 48, 15]
    assert [levels(dim)[level] for level in (1, 5, 9)] == [6, 0, 0]


def test_missing_direction_fit_and_negative_center_similarity_fail_closed():
    with pytest.raises(ValueError, match="nonnegative"):
        EvidenceDirection("evidence:negative", -0.2)
    with pytest.raises(ValueError, match="eleven complete axis fits"):
        directional_brightness(MEANING_ID,
                               (EvidenceDirection("evidence:1", 0.8),),
                               _fits("evidence:1", 0.8)[:-1])
