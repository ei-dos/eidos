"""Byte-pinned E92 geometry for the PM01-frozen approved meaning map."""

from __future__ import annotations

from dataclasses import dataclass
from bisect import bisect_left
from functools import lru_cache
from hashlib import sha256
import json
import math
from pathlib import Path

from eidos.pdm.meaning_catalog import (
    APPROVED_CANDIDATE_VERSION,
    APPROVED_MAP_VERSION,
    EXPECTED_AXES,
    ApprovedCatalog,
)


APPROVED_GEOMETRY_VERSION = "moonphase-geometry:v0.7-m5:approved-v1"
APPROVED_TABLE_SHA256 = "171b7e0c676ec4cd7d212f0538ef75360b0812e69336e55ba00bb272138b6961"
# Byte digest of the existing PM01-approved artifact at the accepted E92 baseline.
APPROVED_ARTIFACT_SHA256 = "dc1db0a5a5dd5c640a9d791a5107c40116795eff9be8b536aeeeb4f466de59b8"
APPROVED_GEOMETRY_CARD = "https://app.notion.com/p/43f3269b1acd81caa7c7d3b83ad2d452"
_NORTH_RING = (
    ("preferences", 0),
    ("aesthetics_expression", 72),
    ("thinking_style", 144),
    ("inquiry_depth", 216),
    ("goals_aspirations", 288),
)
_SOUTH_RING = (
    ("emotional_responses", 36),
    ("core_values", 108),
    ("decision_criteria", 180),
    ("behavior_patterns", 252),
    ("motivation_drivers", 324),
)
_AXIS_PLACEMENT = {
    "interest_topics": ("north_pole", 0),
    **{axis: ("north_ring", longitude) for axis, longitude in _NORTH_RING},
    **{axis: ("south_ring", longitude) for axis, longitude in _SOUTH_RING},
    "relationship_style": ("south_pole", 0),
}
_AREA_STEPS = 16384  # Fixed Simpson mesh for reproducible spherical area cuts.


@dataclass(frozen=True, slots=True)
class GeometrySlot:
    production_id: str
    axis_id: str
    region_number: int
    slot_number: int
    coordinates: tuple[float, float, float]


@dataclass(frozen=True, slots=True)
class RegionBoundary:
    axis_id: str
    region_number: int
    start_azimuth: float
    end_azimuth: float
    area_steradians: float
    representative_direction: tuple[float, float, float]


@dataclass(frozen=True, slots=True)
class ApprovedGeometry:
    geometry_version: str
    source_map_version: str
    source_candidate_version: str
    table_sha256: str
    regions: tuple[RegionBoundary, ...]
    slots: tuple[GeometrySlot, ...]


def _axis_basis(axis_id: str) -> tuple[tuple[float, float, float], ...]:
    place, longitude = _AXIS_PLACEMENT[axis_id]
    if place == "north_pole":
        return (0.0, 0.0, 1.0), (1.0, 0.0, 0.0), (0.0, 1.0, 0.0)
    if place == "south_pole":
        return (0.0, 0.0, -1.0), (1.0, 0.0, 0.0), (0.0, -1.0, 0.0)
    latitude = math.atan(0.5) * (1 if place == "north_ring" else -1)
    radians = math.radians(longitude)
    cos_lat = math.cos(latitude)
    axis = (cos_lat * math.cos(radians), cos_lat * math.sin(radians), math.sin(latitude))
    east = (-math.sin(radians), math.cos(radians), 0.0)
    north = (-math.sin(latitude) * math.cos(radians),
             -math.sin(latitude) * math.sin(radians), cos_lat)
    return axis, east, north


def _dot(first: tuple[float, float, float], second: tuple[float, float, float]) -> float:
    return sum(a * b for a, b in zip(first, second))


def _cross(first: tuple[float, float, float], second: tuple[float, float, float]) -> tuple[float, float, float]:
    return (first[1] * second[2] - first[2] * second[1],
            first[2] * second[0] - first[0] * second[2],
            first[0] * second[1] - first[1] * second[0])


def _normalize(vector: tuple[float, float, float]) -> tuple[float, float, float]:
    magnitude = math.sqrt(_dot(vector, vector))
    return tuple(value / magnitude for value in vector)


def _neighbors(axis_id: str) -> tuple[tuple[float, float, float], ...]:
    axis = _axis_basis(axis_id)[0]
    result = tuple(_axis_basis(other)[0] for other in EXPECTED_AXES
                   if other != axis_id and math.isclose(_dot(axis, _axis_basis(other)[0]),
                                                        1 / math.sqrt(5), abs_tol=1e-12))
    if len(result) != 5:
        raise ValueError("icosahedral axis must have five Voronoi neighbors")
    return result


def _voronoi_cell(axis_id: str) -> dict[str, object]:
    axis, east, north = _axis_basis(axis_id)
    neighbors = _neighbors(axis_id)
    all_centers = tuple(_axis_basis(other)[0] for other in EXPECTED_AXES)
    vertices: list[tuple[float, float, float]] = []
    for index, first in enumerate(neighbors):
        for second in neighbors[index + 1:]:
            plane_one = tuple(a - b for a, b in zip(axis, first))
            plane_two = tuple(a - b for a, b in zip(axis, second))
            point = _normalize(_cross(plane_one, plane_two))
            if _dot(point, axis) < 0:
                point = tuple(-value for value in point)
            if all(_dot(point, axis) >= _dot(point, other) - 1e-12 for other in all_centers):
                if not any(_dot(point, previous) > 1 - 1e-12 for previous in vertices):
                    vertices.append(point)
    if len(vertices) != 5:
        raise ValueError("icosahedral Voronoi cell must have five vertices")
    vertices.sort(key=lambda point: math.atan2(_dot(point, north), _dot(point, east)) % (2 * math.pi))
    area = 0.0
    for index, first in enumerate(vertices):
        second = vertices[(index + 1) % 5]
        area += 2 * math.atan2(abs(_dot(axis, _cross(first, second))),
                               1 + _dot(axis, first) + _dot(first, second) + _dot(second, axis))
    if not math.isclose(area, 4 * math.pi / 12, abs_tol=1e-12):
        raise ValueError("Voronoi polygon area differs from sphere/12")
    return {"axis_id": axis_id,
            "vertices": [[round(value, 15) for value in point] for point in vertices],
            "area_steradians": round(area, 15)}


def _radial_limit(
    basis: tuple[tuple[float, float, float], ...],
    neighbors: tuple[tuple[float, float, float], ...],
    azimuth: float,
) -> float:
    """Exact nearest-vertex boundary angle along an outward geodesic ray."""
    axis, east, north = basis
    tangent = tuple(math.cos(azimuth) * east[index] + math.sin(azimuth) * north[index]
                    for index in range(3))
    bounds = [math.atan2(1 - _dot(axis, neighbor), _dot(tangent, neighbor))
              for neighbor in neighbors if _dot(tangent, neighbor) > 0]
    return min(bounds)


def _area_density(
    basis: tuple[tuple[float, float, float], ...],
    neighbors: tuple[tuple[float, float, float], ...],
    azimuth: float,
) -> float:
    return 1 - math.cos(_radial_limit(basis, neighbors, azimuth))


def _integrate_area(
    basis: tuple[tuple[float, float, float], ...],
    neighbors: tuple[tuple[float, float, float], ...],
    start: float,
    end: float,
) -> float:
    """Independent fixed-step Simpson area check for one proposed region."""
    steps = 2048
    width = (end - start) / steps
    total = _area_density(basis, neighbors, start) + _area_density(basis, neighbors, end)
    for index in range(1, steps):
        total += (4 if index % 2 else 2) * _area_density(basis, neighbors, start + index * width)
    return total * width / 3


def _area_quantile(cumulative: tuple[float, ...], total: float, fraction: float) -> float:
    if fraction == 0:
        return 0.0
    if fraction == 1:
        return 2 * math.pi
    target = total * fraction
    index = bisect_left(cumulative, target)
    lower, upper = cumulative[index - 1], cumulative[index]
    return (index - 1 + (target - lower) / (upper - lower)) * (2 * math.pi / _AREA_STEPS)


def _direction(
    basis: tuple[tuple[float, float, float], ...],
    neighbors: tuple[tuple[float, float, float], ...],
    azimuth: float,
    radial_area_fraction: float,
) -> tuple[float, float, float]:
    axis, east, north = basis
    boundary_angle = _radial_limit(basis, neighbors, azimuth)
    polar_angle = math.acos(1 - radial_area_fraction * (1 - math.cos(boundary_angle)))
    return tuple(round(math.cos(polar_angle) * axis[index]
                       + math.sin(polar_angle) * (math.cos(azimuth) * east[index]
                                                        + math.sin(azimuth) * north[index]), 15)
                 for index in range(3))


@lru_cache(maxsize=12)
def _axis_partition(axis_id: str) -> tuple[tuple[RegionBoundary, ...], tuple[tuple[float, ...], ...]]:
    basis = _axis_basis(axis_id)
    neighbors = _neighbors(axis_id)
    step = 2 * math.pi / _AREA_STEPS
    cumulative = [0.0]
    left = _area_density(basis, neighbors, 0.0)
    for index in range(_AREA_STEPS):
        midpoint = _area_density(basis, neighbors, (index + 0.5) * step)
        right = _area_density(basis, neighbors, (index + 1) * step)
        cumulative.append(cumulative[-1] + (left + 4 * midpoint + right) * step / 6)
        left = right
    values = tuple(cumulative)
    total = values[-1]
    if not math.isclose(total, 4 * math.pi / 12, abs_tol=1e-7):
        raise ValueError("computed Voronoi cell area differs from sphere/12")
    regions: list[RegionBoundary] = []
    samples: list[tuple[float, ...]] = []
    for number in range(1, 10):
        start = _area_quantile(values, total, (number - 1) / 9)
        end = _area_quantile(values, total, number / 9)
        midpoint = _area_quantile(values, total, (number - 0.5) / 9)
        area = _integrate_area(basis, neighbors, start, end)
        if not math.isclose(area, total / 9, abs_tol=1e-7):
            raise ValueError("Voronoi region area is not balanced")
        regions.append(RegionBoundary(
            axis_id=axis_id,
            region_number=number,
            start_azimuth=round(start, 15),
            end_azimuth=round(end, 15),
            area_steradians=round(area, 15),
            representative_direction=_direction(basis, neighbors, midpoint, 0.5),
        ))
        samples.append(tuple(_area_quantile(values, total,
                                            (number - 1 + (column + 0.5) / 10) / 9)
                             for column in range(10)))
    return tuple(regions), tuple(samples)


def _rows(slots: tuple[GeometrySlot, ...]) -> list[dict[str, object]]:
    return [{
        "production_id": item.production_id,
        "axis_id": item.axis_id,
        "region_number": item.region_number,
        "slot_number": item.slot_number,
        "coordinates": list(item.coordinates),
    } for item in slots]


def _region_rows(regions: tuple[RegionBoundary, ...]) -> list[dict[str, object]]:
    return [{
        "axis_id": item.axis_id,
        "region_number": item.region_number,
        "start_azimuth": item.start_azimuth,
        "end_azimuth": item.end_azimuth,
        "area_steradians": item.area_steradians,
        "representative_direction": list(item.representative_direction),
    } for item in regions]


def _table_hash(rows: list[dict[str, object]], regions: list[dict[str, object]]) -> str:
    encoded = json.dumps({"axis_centers": _axis_centers(),
                          "voronoi_cells": [_voronoi_cell(axis_id) for axis_id in EXPECTED_AXES],
                          "regions": regions, "rows": rows},
                         ensure_ascii=False, sort_keys=True,
                         separators=(",", ":")).encode("utf-8")
    return sha256(encoded).hexdigest()


def _axis_centers() -> list[dict[str, object]]:
    return [{"axis_id": axis_id,
             "coordinates": [round(value, 15) for value in _axis_basis(axis_id)[0]]}
            for axis_id in EXPECTED_AXES]


def _adjacency_edges(centers: list[dict[str, object]]) -> list[list[str]]:
    edges: list[list[str]] = []
    for index, first in enumerate(centers):
        for second in centers[index + 1:]:
            dot = sum(a * b for a, b in zip(first["coordinates"], second["coordinates"]))
            if math.isclose(dot, 1 / math.sqrt(5), abs_tol=1e-12):
                edges.append([first["axis_id"], second["axis_id"]])
    return edges


def build_approved_geometry(approved: ApprovedCatalog) -> ApprovedGeometry:
    """Derive PM01-frozen coordinates without activating any cell."""
    if approved.map_version != APPROVED_MAP_VERSION or approved.candidate_version != APPROVED_CANDIDATE_VERSION:
        raise ValueError("geometry requires the exact approved M4 map")
    if len(approved.meanings) != 10800 or set(_AXIS_PLACEMENT) != set(EXPECTED_AXES):
        raise ValueError("geometry requires the complete 12-axis approved catalog")
    slots: list[GeometrySlot] = []
    regions: list[RegionBoundary] = []
    index = 0
    for axis_id in EXPECTED_AXES:
        axis_regions, angular_samples = _axis_partition(axis_id)
        regions.extend(axis_regions)
        basis = _axis_basis(axis_id)
        neighbors = _neighbors(axis_id)
        for region_number in range(1, 10):
            for slot_number in range(1, 101):
                expected_id = f"pdm:v0.7-m4/{axis_id}/r{region_number:02d}/m{slot_number:03d}"
                if approved.meanings[index].production_id != expected_id:
                    raise ValueError("approved meaning order or ID differs from the frozen M4 table")
                row, column = divmod(slot_number - 1, 10)
                azimuth = angular_samples[region_number - 1][column]
                slots.append(GeometrySlot(
                    production_id=expected_id,
                    axis_id=axis_id,
                    region_number=region_number,
                    slot_number=slot_number,
                    coordinates=_direction(basis, neighbors, azimuth, (row + 0.5) / 10),
                ))
                index += 1
    result = tuple(slots)
    region_result = tuple(regions)
    table_sha256 = _table_hash(_rows(result), _region_rows(region_result))
    if table_sha256 != APPROVED_TABLE_SHA256:
        raise ValueError("approved geometry table hash differs from PM01 freeze")
    return ApprovedGeometry(
        geometry_version=APPROVED_GEOMETRY_VERSION,
        source_map_version=approved.map_version,
        source_candidate_version=approved.candidate_version,
        table_sha256=table_sha256,
        regions=region_result,
        slots=result,
    )


def approved_table_payload(geometry: ApprovedGeometry) -> dict[str, object]:
    """Saved PM01-frozen version, boundaries, and approved ID coordinates."""
    centers = _axis_centers()
    return {
        "schema": "eidos-moonphase-approved-geometry-v1",
        "status": "PM01_frozen_approved_geometry",
        "approval_card_url": APPROVED_GEOMETRY_CARD,
        "approved_source_commit": "3e2e3c482bddc8430248ff951858ff07780771fd",
        "geometry_version": geometry.geometry_version,
        "source_map_version": geometry.source_map_version,
        "source_candidate_version": geometry.source_candidate_version,
        "coordinate_method": "nearest-vertex spherical Voronoi cell; nine equal-area azimuth regions from fixed Simpson integration; ten equal-area radial bands and ten angular area quantiles per region; coordinates rounded to 15 decimal places",
        "boundary_rule": "unit directions whose dot product with this axis is at least that with every other axis; each region also has a closed start/end azimuth wedge in its local east/north basis",
        "voronoi_cell_area_steradians": 4 * math.pi / 12,
        "target_region_area_steradians": 4 * math.pi / 108,
        "area_integration_steps": _AREA_STEPS,
        "limits": "The frozen geometry fixes positions only. It does not authorize a meaning assignment, source access, or lighting from a similarity candidate.",
        "axis_centers": centers,
        "voronoi_cells": [_voronoi_cell(axis_id) for axis_id in EXPECTED_AXES],
        "adjacency_edges": _adjacency_edges(centers),
        "table_hash_algorithm": "sha256-canonical-json-centers-cells-regions-rows-v2",
        "table_sha256": geometry.table_sha256,
        "slot_count": len(geometry.slots),
        "regions": _region_rows(geometry.regions),
        "rows": _rows(geometry.slots),
    }


def _approved_table_bytes(geometry: ApprovedGeometry) -> bytes:
    payload = approved_table_payload(geometry)
    header = json.dumps({key: value for key, value in payload.items() if key != "rows"},
                        ensure_ascii=False, indent=2)
    if not header.endswith("\n}"):
        raise ValueError("approved geometry serialization failed")
    rows = ",\n".join("    " + json.dumps(row, ensure_ascii=False, separators=(",", ":"))
                       for row in payload["rows"])
    return (header[:-2] + ',\n  "rows": [\n' + rows + "\n  ]\n}\n").encode("utf-8")


def load_approved_geometry(approved: ApprovedCatalog, path: Path | None = None) -> ApprovedGeometry:
    """Validate and consume the frozen coordinates, without runtime regeneration.

    Geometry generation is an authoring-time check; platform math must not
    cause a valid approved artifact to be rejected (or silently re-frozen).
    The exact byte digest also protects approval metadata, not just coordinates.
    """
    if approved.map_version != APPROVED_MAP_VERSION or approved.candidate_version != APPROVED_CANDIDATE_VERSION:
        raise ValueError("geometry requires the exact approved M4 map")
    if len(approved.meanings) != 10800:
        raise ValueError("geometry requires the complete 12-axis approved catalog")
    source = Path(path) if path is not None else Path(__file__).with_name("geometry-approved.json")
    if source.is_symlink() or not source.is_file() or source.stat().st_size > 4_000_000:
        raise ValueError("approved geometry artifact is missing or invalid")
    raw = source.read_bytes()
    if sha256(raw).hexdigest() != APPROVED_ARTIFACT_SHA256:
        raise ValueError("approved geometry artifact differs from PM01 freeze")
    payload = json.loads(raw)
    # Independently verify the canonical table identity from the frozen data,
    # rather than invoking the machine-dependent generator.
    table = {key: payload[key] for key in ("axis_centers", "voronoi_cells", "regions", "rows")}
    table_digest = sha256(json.dumps(table, ensure_ascii=False, sort_keys=True,
                                    separators=(",", ":")).encode("utf-8")).hexdigest()
    if (table_digest != APPROVED_TABLE_SHA256 or payload["table_sha256"] != table_digest
            or payload["geometry_version"] != APPROVED_GEOMETRY_VERSION
            or payload["source_map_version"] != approved.map_version
            or payload["source_candidate_version"] != approved.candidate_version
            or payload["slot_count"] != len(approved.meanings)
            or len(payload["rows"]) != len(approved.meanings)
            or len(payload["regions"]) != 108):
        raise ValueError("approved geometry table identity differs from PM01 freeze")
    if any(row["production_id"] != meaning.production_id
           for row, meaning in zip(payload["rows"], approved.meanings, strict=True)):
        raise ValueError("approved meaning order or ID differs from the frozen M4 table")
    slots = tuple(GeometrySlot(
        production_id=row["production_id"], axis_id=row["axis_id"],
        region_number=row["region_number"], slot_number=row["slot_number"],
        coordinates=tuple(row["coordinates"]),
    ) for row in payload["rows"])
    regions = tuple(RegionBoundary(
        axis_id=row["axis_id"], region_number=row["region_number"],
        start_azimuth=row["start_azimuth"], end_azimuth=row["end_azimuth"],
        area_steradians=row["area_steradians"],
        representative_direction=tuple(row["representative_direction"]),
    ) for row in payload["regions"])
    return ApprovedGeometry(APPROVED_GEOMETRY_VERSION, approved.map_version,
                            approved.candidate_version, table_digest, regions, slots)
