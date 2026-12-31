"""E92 proposed 10,800-slot geometry invariants before PM freeze."""

import json
import math
import shutil
from collections import Counter
from dataclasses import replace
from pathlib import Path

import pytest

from eidos.moonphase.geometry import (
    _axis_basis,
    _derive_geometry_rows,
    approved_table_payload,
    build_approved_geometry,
    load_approved_geometry,
)
from eidos.pdm.meaning_catalog import load_approved_catalog

CATALOG_ROOT = Path(__file__).parents[2] / "docs/ontology/base-meanings"


def test_approved_ids_have_deterministic_unique_unit_coordinates_and_version_hash():
    approved = load_approved_catalog(CATALOG_ROOT)
    # Runtime always consumes the exact immutable artifact, on every OS.
    first = load_approved_geometry(approved)
    second = load_approved_geometry(approved)

    assert first == second
    assert first.source_map_version == approved.map_version
    assert first.geometry_version == "moonphase-geometry:v0.7-m5:approved-v1"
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
    geometry = load_approved_geometry(approved)
    saved = json.loads((Path(__file__).parents[2] / "src/eidos/moonphase/geometry-approved.json")
                       .read_text(encoding="utf-8"))

    # Runtime-loaded rows and approval identity must be byte-pinned. The
    # authoring metadata contains libm-derived floating-point values, compared
    # numerically separately so the reference freeze is never overwritten.
    generated = approved_table_payload(geometry)
    for field in saved.keys() - {"axis_centers", "voronoi_cells"}:
        assert saved[field] == generated[field]
    for reference, candidate in zip(saved["axis_centers"], generated["axis_centers"], strict=True):
        assert reference["axis_id"] == candidate["axis_id"]
        assert candidate["coordinates"] == pytest.approx(reference["coordinates"], abs=1e-12, rel=0)
    for reference, candidate in zip(saved["voronoi_cells"], generated["voronoi_cells"], strict=True):
        assert reference["axis_id"] == candidate["axis_id"]
        assert candidate["area_steradians"] == pytest.approx(reference["area_steradians"], abs=1e-12, rel=0)
        for expected, actual in zip(reference["vertices"], candidate["vertices"], strict=True):
            assert actual == pytest.approx(expected, abs=1e-12, rel=0)
    assert saved["table_sha256"] == "171b7e0c676ec4cd7d212f0538ef75360b0812e69336e55ba00bb272138b6961"
    assert saved["source_map_version"] == approved.map_version
    assert saved["status"] == "PM01_frozen_approved_geometry"
    centers = {item["axis_id"]: item["coordinates"] for item in saved["axis_centers"]}
    assert centers["interest_topics"] == [0.0, 0.0, 1.0]
    assert centers["relationship_style"] == [0.0, 0.0, -1.0]
    edges = saved["adjacency_edges"]
    assert len(edges) == 30
    assert set(Counter(axis for edge in edges for axis in edge).values()) == {5}


def test_nine_regions_cover_each_true_voronoi_cell_with_balanced_area():
    saved = json.loads((Path(__file__).parents[2] / "src/eidos/moonphase/geometry-approved.json")
                       .read_text(encoding="utf-8"))
    centers = {item["axis_id"]: item["coordinates"] for item in saved["axis_centers"]}
    assert len(saved["voronoi_cells"]) == 12
    for cell in saved["voronoi_cells"]:
        assert len(cell["vertices"]) == 5
        assert math.isclose(cell["area_steradians"], 4 * math.pi / 12, abs_tol=1e-12)
        for point in cell["vertices"]:
            assert sum(a * b for a, b in zip(point, centers[cell["axis_id"]])) >= max(
                sum(a * b for a, b in zip(point, other)) for other in centers.values()) - 1e-12
    regions = saved["regions"]
    assert len(regions) == 108
    expected_cell_area = 4 * math.pi / 12
    for axis_id in centers:
        axis_regions = [item for item in regions if item["axis_id"] == axis_id]
        assert len(axis_regions) == 9
        assert axis_regions[0]["start_azimuth"] == 0.0
        assert math.isclose(axis_regions[-1]["end_azimuth"], 2 * math.pi, abs_tol=1e-12)
        assert all(math.isclose(left["end_azimuth"], right["start_azimuth"], abs_tol=1e-12)
                   for left, right in zip(axis_regions, axis_regions[1:]))
        assert math.isclose(sum(item["area_steradians"] for item in axis_regions),
                            expected_cell_area, abs_tol=1e-6)
        assert all(math.isclose(item["area_steradians"], expected_cell_area / 9,
                                abs_tol=1e-6) for item in axis_regions)
    assert all(sum(a * b for a, b in zip(row["coordinates"], centers[row["axis_id"]]))
               >= max(sum(a * b for a, b in zip(row["coordinates"], other))
                      for other_id, other in centers.items() if other_id != row["axis_id"])
               for row in saved["rows"])
    by_region = {(item["axis_id"], item["region_number"]): item for item in regions}
    for row in saved["rows"]:
        _axis, east, north = _axis_basis(row["axis_id"])
        angle = math.atan2(sum(a * b for a, b in zip(row["coordinates"], north)),
                           sum(a * b for a, b in zip(row["coordinates"], east))) % (2 * math.pi)
        boundary = by_region[row["axis_id"], row["region_number"]]
        assert boundary["start_azimuth"] - 1e-12 <= angle <= boundary["end_azimuth"] + 1e-12
    assert any(math.acos(min(1.0, sum(a * b for a, b in zip(row["coordinates"],
                                                            centers[row["axis_id"]])))) > math.pi / 6
               for row in saved["rows"])


def test_proposal_rejects_wrong_map_or_approved_id_order():
    approved = load_approved_catalog(CATALOG_ROOT)
    with pytest.raises(ValueError, match="exact approved M4 map"):
        build_approved_geometry(replace(approved, map_version="pdm-map:review-candidate"))
    swapped = (approved.meanings[1], approved.meanings[0], *approved.meanings[2:])
    with pytest.raises(ValueError, match="order or ID"):
        build_approved_geometry(replace(approved, meanings=swapped))


@pytest.mark.parametrize("mutation", ["version", "status", "hash", "coordinate"])
def test_approved_geometry_loader_fails_closed_on_mismatch(tmp_path, mutation):
    approved = load_approved_catalog(CATALOG_ROOT)
    path = tmp_path / "geometry-approved.json"
    shutil.copyfile(Path(__file__).parents[2] / "src/eidos/moonphase/geometry-approved.json", path)
    saved = json.loads(path.read_text(encoding="utf-8"))
    if mutation == "version":
        saved["geometry_version"] = "moonphase-geometry:v0.7-m5-proposal:v2"
    elif mutation == "status":
        saved["status"] = "candidate_pending_CTO_verification_and_PM01_freeze"
    elif mutation == "hash":
        saved["table_sha256"] = "0" * 64
    else:
        saved["rows"][0]["coordinates"][0] = 0.0
    path.write_text(json.dumps(saved, ensure_ascii=False), encoding="utf-8")
    with pytest.raises(ValueError, match="approved geometry"):
        load_approved_geometry(approved, path)


def test_runtime_geometry_loads_pinned_artifact_without_regenerating(monkeypatch):
    from eidos.moonphase import geometry

    approved = load_approved_catalog(CATALOG_ROOT)

    def fail_if_generated(*args, **kwargs):
        raise AssertionError("runtime must not regenerate the frozen table")

    monkeypatch.setattr(geometry, "build_approved_geometry", fail_if_generated)
    frozen = load_approved_geometry(approved)
    assert frozen.table_sha256 == geometry.APPROVED_TABLE_SHA256
    assert len(frozen.slots) == 10800
    assert tuple(slot.production_id for slot in frozen.slots) == tuple(
        meaning.production_id for meaning in approved.meanings
    )
    swapped = (approved.meanings[1], approved.meanings[0], *approved.meanings[2:])
    with pytest.raises(ValueError, match="order or ID"):
        load_approved_geometry(replace(approved, meanings=swapped))


def test_numeric_authoring_matches_frozen_geometry_without_changing_its_identity():
    approved = load_approved_catalog(CATALOG_ROOT)
    frozen = load_approved_geometry(approved)
    slots, regions = _derive_geometry_rows(approved)
    assert len(slots) == len(frozen.slots) == 10_800
    assert len(regions) == len(frozen.regions) == 108
    for actual, reference in zip(slots, frozen.slots, strict=True):
        assert (actual.production_id, actual.axis_id, actual.region_number, actual.slot_number) == (
            reference.production_id, reference.axis_id, reference.region_number, reference.slot_number,
        )
        assert actual.coordinates == pytest.approx(reference.coordinates, abs=1e-12, rel=0)
    for actual, reference in zip(regions, frozen.regions, strict=True):
        assert (actual.axis_id, actual.region_number) == (reference.axis_id, reference.region_number)
        assert (actual.start_azimuth, actual.end_azimuth, actual.area_steradians) == pytest.approx(
            (reference.start_azimuth, reference.end_azimuth, reference.area_steradians), abs=1e-12, rel=0,
        )
        assert actual.representative_direction == pytest.approx(reference.representative_direction, abs=1e-12, rel=0)


def test_authoring_rejects_different_digest_even_for_numerically_valid_rows(monkeypatch):
    from eidos.moonphase import geometry

    approved = load_approved_catalog(CATALOG_ROOT)
    frozen = load_approved_geometry(approved)
    monkeypatch.setattr(geometry, "_derive_geometry_rows", lambda _: (frozen.slots, frozen.regions))
    monkeypatch.setattr(geometry, "_table_hash", lambda *_: "0" * 64)
    with pytest.raises(ValueError, match="hash differs from PM01 freeze"):
        build_approved_geometry(approved)
