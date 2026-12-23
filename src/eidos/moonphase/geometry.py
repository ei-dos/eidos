"""Inspectable E92 geometry proposal. It is not a frozen production geometry."""

from __future__ import annotations

from dataclasses import dataclass
from hashlib import sha256
import json
import math

from eidos.pdm.meaning_catalog import (
    APPROVED_CANDIDATE_VERSION,
    APPROVED_MAP_VERSION,
    EXPECTED_AXES,
    ApprovedCatalog,
)


PROPOSED_GEOMETRY_VERSION = "moonphase-geometry:v0.7-m5-proposal:v1"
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
_MAX_ANGLE = math.pi / 6  # 30° cap stays inside the nearest-vertex bisector.


@dataclass(frozen=True, slots=True)
class GeometrySlot:
    production_id: str
    axis_id: str
    region_number: int
    slot_number: int
    coordinates: tuple[float, float, float]


@dataclass(frozen=True, slots=True)
class ProposedGeometry:
    geometry_version: str
    source_map_version: str
    source_candidate_version: str
    table_sha256: str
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


def _coordinates(axis_id: str, region_number: int, slot_number: int) -> tuple[float, float, float]:
    axis, east, north = _axis_basis(axis_id)
    row, column = divmod(slot_number - 1, 10)
    area_fraction = (row + 0.5) / 10
    polar_angle = math.acos(1 - area_fraction * (1 - math.cos(_MAX_ANGLE)))
    azimuth = (region_number - 1 + (column + 0.5) / 10) * (2 * math.pi / 9)
    radial = math.sin(polar_angle)
    return tuple(round(math.cos(polar_angle) * axis[index]
                       + radial * (math.cos(azimuth) * east[index]
                                   + math.sin(azimuth) * north[index]), 15)
                 for index in range(3))


def _rows(slots: tuple[GeometrySlot, ...]) -> list[dict[str, object]]:
    return [{
        "production_id": item.production_id,
        "axis_id": item.axis_id,
        "region_number": item.region_number,
        "slot_number": item.slot_number,
        "coordinates": list(item.coordinates),
    } for item in slots]


def _table_hash(rows: list[dict[str, object]]) -> str:
    encoded = json.dumps(rows, ensure_ascii=False, sort_keys=True,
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


def build_proposed_geometry(approved: ApprovedCatalog) -> ProposedGeometry:
    """Derive one fixed unit coordinate per approved ID, without activating any cell."""
    if approved.map_version != APPROVED_MAP_VERSION or approved.candidate_version != APPROVED_CANDIDATE_VERSION:
        raise ValueError("geometry requires the exact approved M4 map")
    if len(approved.meanings) != 10800 or set(_AXIS_PLACEMENT) != set(EXPECTED_AXES):
        raise ValueError("geometry requires the complete 12-axis approved catalog")
    slots: list[GeometrySlot] = []
    index = 0
    for axis_id in EXPECTED_AXES:
        for region_number in range(1, 10):
            for slot_number in range(1, 101):
                expected_id = f"pdm:v0.7-m4/{axis_id}/r{region_number:02d}/m{slot_number:03d}"
                if approved.meanings[index].production_id != expected_id:
                    raise ValueError("approved meaning order or ID differs from the frozen M4 table")
                slots.append(GeometrySlot(
                    production_id=expected_id,
                    axis_id=axis_id,
                    region_number=region_number,
                    slot_number=slot_number,
                    coordinates=_coordinates(axis_id, region_number, slot_number),
                ))
                index += 1
    result = tuple(slots)
    return ProposedGeometry(
        geometry_version=PROPOSED_GEOMETRY_VERSION,
        source_map_version=approved.map_version,
        source_candidate_version=approved.candidate_version,
        table_sha256=_table_hash(_rows(result)),
        slots=result,
    )


def proposed_table_payload(geometry: ProposedGeometry) -> dict[str, object]:
    """Review artifact with exact row order, IDs and coordinates; not a runtime loader."""
    centers = _axis_centers()
    return {
        "schema": "eidos-moonphase-geometry-proposal-v1",
        "status": "candidate_pending_CTO_verification_and_PM01_freeze",
        "geometry_version": geometry.geometry_version,
        "source_map_version": geometry.source_map_version,
        "source_candidate_version": geometry.source_candidate_version,
        "coordinate_method": "icosahedral vertices; 9 equal-azimuth sectors per vertex; 10 equal-area radial bands and 10 angular samples per sector; 30-degree cap; coordinates rounded to 15 decimal places",
        "limits": "Geometric proposal only. Semantic adjacency, region boundaries and area balance await CTO verification and PM01 freeze. No mapping or UI activation uses these coordinates yet.",
        "axis_centers": centers,
        "adjacency_edges": _adjacency_edges(centers),
        "table_hash_algorithm": "sha256-canonical-json-rows-v1",
        "table_sha256": geometry.table_sha256,
        "slot_count": len(geometry.slots),
        "rows": _rows(geometry.slots),
    }
