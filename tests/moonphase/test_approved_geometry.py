"""E92 proposed 10,800-slot geometry invariants before PM freeze."""

from collections import Counter
from dataclasses import replace
import json
import math
from pathlib import Path

import pytest

from eidos.moonphase.geometry import build_proposed_geometry, proposed_table_payload
from eidos.pdm.meaning_catalog import load_approved_catalog


CATALOG_ROOT = Path(__file__).parents[2] / "docs/ontology/base-meanings"


def test_approved_ids_have_deterministic_unique_unit_coordinates_and_version_hash():
    approved = load_approved_catalog(CATALOG_ROOT)
    first = build_proposed_geometry(approved)
    second = build_proposed_geometry(approved)

    assert first == second
    assert first.source_map_version == approved.map_version
    assert first.geometry_version == "moonphase-geometry:v0.7-m5-proposal:v1"
    assert len(first.table_sha256) == 64
    assert len(first.slots) == 10800
    assert [slot.production_id for slot in first.slots] == [
        meaning.production_id for meaning in approved.meanings]
    assert len({slot.production_id for slot in first.slots}) == 10800
    assert len({slot.coordinates for slot in first.slots}) == 10800
    assert len({slot.axis_id for slot in first.slots}) == 12
    per_region = Counter((slot.axis_id, slot.region_number) for slot in first.slots)
    assert len(per_region) == 108
    assert set(per_region.values()) == {100}
    assert all(math.isclose(sum(value * value for value in slot.coordinates), 1.0,
                            abs_tol=1e-12) for slot in first.slots)


def test_saved_proposal_has_pinned_table_hash_and_icosahedral_adjacency():
    approved = load_approved_catalog(CATALOG_ROOT)
    geometry = build_proposed_geometry(approved)
    saved = json.loads((Path(__file__).parents[2] / "src/eidos/moonphase/geometry-proposal.json")
                       .read_text(encoding="utf-8"))

    assert saved == proposed_table_payload(geometry)
    assert saved["table_sha256"] == "89633d34a1891dd199e810c193fbb1bc710057b990b79d8f54d0b1d72cd60438"
    assert saved["source_map_version"] == approved.map_version
    assert saved["status"] == "candidate_pending_CTO_verification_and_PM01_freeze"
    centers = {item["axis_id"]: item["coordinates"] for item in saved["axis_centers"]}
    assert centers["interest_topics"] == [0.0, 0.0, 1.0]
    assert centers["relationship_style"] == [0.0, 0.0, -1.0]
    edges = saved["adjacency_edges"]
    assert len(edges) == 30
    assert set(Counter(axis for edge in edges for axis in edge).values()) == {5}


def test_proposal_rejects_wrong_map_or_approved_id_order():
    approved = load_approved_catalog(CATALOG_ROOT)
    with pytest.raises(ValueError, match="exact approved M4 map"):
        build_proposed_geometry(replace(approved, map_version="pdm-map:review-candidate"))
    swapped = (approved.meanings[1], approved.meanings[0], *approved.meanings[2:])
    with pytest.raises(ValueError, match="order or ID"):
        build_proposed_geometry(replace(approved, meanings=swapped))
