"""Pure v0.9 M1 directional addresses and synthetic evidence light calculation.

The 99 peripheral addresses per approved meaning are visual directions, never
new meanings or PDM assignments. This module neither reads pilot evidence nor
loads a model or database. Its caller supplies already authorized evidence and
approved, version-matched meaning vectors.
"""

from __future__ import annotations

from collections.abc import Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass
import math
import re
import struct
from types import MappingProxyType

from eidos.hlm.embedding import validated_embedding
from eidos.moonphase.display import display_brightness
from eidos.moonphase.geometry import (
    APPROVED_GEOMETRY_VERSION, APPROVED_TABLE_SHA256, ApprovedGeometry,
    _axis_basis, load_approved_geometry,
)
from eidos.paths import ONTOLOGY_CATALOG_ROOT
from eidos.pdm.meaning_catalog import (
    APPROVED_MAP_VERSION, EXPECTED_AXES, load_approved_catalog,
)


ADDRESS_VERSION = "moonphase-direction-address:v0.9-m1:v1"
LAYOUT_VERSION = "moonphase-direction-layout:v0.9-m1:v1"
FORMULA_VERSION = "moonphase-direction-formula:v0.9-m1:v1"
_ID = re.compile(r"^pdm:v0\.7-m4/([a-z_]+)/r(0[1-9])/m(\d{3})$")
_PERIPHERAL = re.compile(r"^([a-z_]+):d([1-9])$")
_AXIS_INDEX = {axis_id: index for index, axis_id in enumerate(EXPECTED_AXES)}
_BIN_WIDTH = 0.08


def _meaning_axis(meaning_id: str) -> str:
    match = _ID.fullmatch(meaning_id) if isinstance(meaning_id, str) else None
    if (match is None or match.group(1) not in _AXIS_INDEX
            or not 1 <= int(match.group(3)) <= 100):
        raise ValueError("meaning ID is outside the approved 10,800-address map")
    return match.group(1)


def _score(value: float, name: str) -> float:
    if (isinstance(value, bool) or not isinstance(value, (int, float))
            or not math.isfinite(value) or not -1 <= value <= 1):
        raise ValueError(f"{name} must be a finite raw cosine in [-1, 1]")
    return float(value)


def _dot(a: Sequence[float], b: Sequence[float]) -> float:
    return math.fsum(x * y for x, y in zip(a, b, strict=True))


def _unit(vector: tuple[float, float, float]) -> tuple[float, float, float]:
    norm = math.sqrt(_dot(vector, vector))
    if norm <= 1e-12:
        raise ValueError("direction has no stable tangent projection")
    return tuple(value / norm for value in vector)


def _address_id(meaning_id: str, target_axis_id: str | None, distance_level: int) -> str:
    suffix = "center" if target_axis_id is None else f"{target_axis_id}:d{distance_level}"
    return f"{ADDRESS_VERSION}|{meaning_id}|{suffix}"


@dataclass(frozen=True, slots=True)
class DirectionAddress:
    address_id: str
    meaning_id: str
    target_axis_id: str | None
    distance_level: int
    coordinates: tuple[float, float, float]
    address_version: str = ADDRESS_VERSION
    layout_version: str = LAYOUT_VERSION


def _nearest_center_angles(geometry: ApprovedGeometry) -> tuple[float, ...]:
    """Certified local nearest-neighbor angles using a bounded 3D cell grid."""
    coords = tuple(slot.coordinates for slot in geometry.slots)
    bins: dict[tuple[int, int, int], list[int]] = {}
    keys = tuple(tuple(math.floor((value + 1.0) / _BIN_WIDTH) for value in point)
                 for point in coords)
    for index, key in enumerate(keys):
        bins.setdefault(key, []).append(index)
    nearest: list[float] = []
    for index, (point, key) in enumerate(zip(coords, keys, strict=True)):
        best_sq = math.inf
        for radius in range(1, 27):
            for dx in range(-radius, radius + 1):
                for dy in range(-radius, radius + 1):
                    for dz in range(-radius, radius + 1):
                        # Earlier cubes have already been scanned.
                        if radius > 1 and max(abs(dx), abs(dy), abs(dz)) != radius:
                            continue
                        for other_index in bins.get((key[0] + dx, key[1] + dy,
                                                     key[2] + dz), ()):
                            if other_index == index:
                                continue
                            other = coords[other_index]
                            chord_sq = math.fsum((a - b) ** 2 for a, b in zip(point, other))
                            if chord_sq < best_sq:
                                best_sq = chord_sq
            # Any unscanned point is at least radius * bin width away on one
            # coordinate, so a smaller candidate is the true nearest point.
            if best_sq < (radius * _BIN_WIDTH) ** 2:
                break
        if not math.isfinite(best_sq) or best_sq <= 0:
            raise ValueError("approved geometry has no distinct local neighbor")
        nearest.append(2 * math.asin(min(1.0, math.sqrt(best_sq) / 2)))
    return tuple(nearest)


def _target_spokes(center: tuple[float, float, float],
                   source_axis: str) -> tuple[tuple[str, float], ...]:
    source_east = _axis_basis(source_axis)[1]
    east = _unit(tuple(a - _dot(source_east, center) * b
                       for a, b in zip(source_east, center)))
    north = (center[1] * east[2] - center[2] * east[1],
             center[2] * east[0] - center[0] * east[2],
             center[0] * east[1] - center[1] * east[0])
    projected: list[tuple[float, str]] = []
    for target_axis in EXPECTED_AXES:
        if target_axis == source_axis:
            continue
        target = _axis_basis(target_axis)[0]
        tangent = tuple(a - _dot(target, center) * b for a, b in zip(target, center))
        if _dot(tangent, tangent) <= 1e-24:
            # Exact antipodes have no projected heading. Axis ID resolves the
            # fixed zero-angle fallback in the versioned spoke ordering.
            angle = 0.0
        else:
            angle = math.atan2(_dot(tangent, north), _dot(tangent, east)) % (2 * math.pi)
        projected.append((round(angle, 12), target_axis))
    ordered = sorted(projected)
    result: list[tuple[str, float]] = []
    previous_angle: float | None = None
    tied_offset = 0
    for angle, axis_id in ordered:
        tied_offset = tied_offset + 1 if angle == previous_angle else 0
        # A tied projected angle is deterministically separated by axis ID;
        # approved frozen positions currently have no such ties.
        result.append((axis_id, angle + tied_offset * 1e-6))
        previous_angle = angle
    return tuple(result)


def iter_direction_addresses(geometry: ApprovedGeometry) -> Iterator[DirectionAddress]:
    """Stream 10,800 centers and 99 local directions per center, without UI state.

    Projected target-axis angles determine cyclic spoke order and heading.
    Fixed axis IDs resolve equal/antipodal projections. Every
    outer spoke remains within 40% of that center's nearest approved meaning
    angle, so neighboring meanings' local direction regions cannot overlap.
    """
    if (not isinstance(geometry, ApprovedGeometry)
            or geometry.geometry_version != APPROVED_GEOMETRY_VERSION
            or geometry.source_map_version != APPROVED_MAP_VERSION
            or geometry.table_sha256 != APPROVED_TABLE_SHA256
            or len(geometry.slots) != 10_800):
        raise ValueError("exact approved 10,800-meaning geometry is required")
    trusted = load_approved_geometry(load_approved_catalog(ONTOLOGY_CATALOG_ROOT))
    if geometry != trusted:
        raise ValueError("geometry differs from the byte-pinned approved table")
    if len({slot.production_id for slot in geometry.slots}) != 10_800:
        raise ValueError("approved geometry has duplicate meaning IDs")
    nearest = _nearest_center_angles(geometry)
    for slot, local_angle in zip(geometry.slots, nearest, strict=True):
        if _meaning_axis(slot.production_id) != slot.axis_id:
            raise ValueError("approved geometry meaning axis differs")
        center = slot.coordinates
        yield DirectionAddress(_address_id(slot.production_id, None, 0),
                               slot.production_id, None, 0, center)
        source_east = _axis_basis(slot.axis_id)[1]
        east = _unit(tuple(a - _dot(source_east, center) * b
                           for a, b in zip(source_east, center)))
        north = (center[1] * east[2] - center[2] * east[1],
                 center[2] * east[0] - center[0] * east[2],
                 center[0] * east[1] - center[1] * east[0])
        spokes = _target_spokes(center, slot.axis_id)
        for target_axis, angle in spokes:
            direction = tuple(math.cos(angle) * a + math.sin(angle) * b
                              for a, b in zip(east, north))
            for distance in range(1, 10):
                theta = 0.4 * local_angle * distance / 9
                coordinate = tuple(round(math.cos(theta) * a + math.sin(theta) * b, 12)
                                   for a, b in zip(center, direction))
                yield DirectionAddress(_address_id(slot.production_id, target_axis, distance),
                                       slot.production_id, target_axis, distance, coordinate)


@dataclass(frozen=True, slots=True)
class PackedDirectionGeometry:
    """Little-endian interleaved XYZ float32 for one approved GPU position buffer.

    Address indices remain stable even when only sparse active brightness changes.
    Neither positions nor address lookup contain evidence or user-specific state.
    """

    positions_f32le: bytes
    meaning_indices: Mapping[str, int]
    spoke_axes: tuple[tuple[str, ...], ...]
    count: int = 1_080_000
    address_version: str = ADDRESS_VERSION
    layout_version: str = LAYOUT_VERSION
    geometry_sha256: str = APPROVED_TABLE_SHA256

    def index_of(self, address_id: str) -> int:
        if not isinstance(address_id, str):
            raise ValueError("address ID is outside the approved directional layout")
        parts = address_id.split("|")
        if len(parts) != 3 or parts[0] != self.address_version:
            raise ValueError("address ID is outside the approved directional layout")
        meaning_id, suffix = parts[1:]
        try:
            meaning_index = self.meaning_indices[meaning_id]
        except KeyError as exc:
            raise ValueError("address ID has no approved meaning") from exc
        base = meaning_index * 100
        if suffix == "center":
            return base
        match = _PERIPHERAL.fullmatch(suffix)
        if match is None:
            raise ValueError("address ID is outside the approved directional layout")
        try:
            spoke = self.spoke_axes[meaning_index].index(match.group(1))
        except ValueError as exc:
            raise ValueError("address target is outside the approved directional layout") from exc
        return base + 1 + spoke * 9 + int(match.group(2)) - 1


def pack_approved_directions(geometry: ApprovedGeometry) -> PackedDirectionGeometry:
    """Pack the frozen 1.08M addresses once; sparse updates reuse their indices."""
    positions = bytearray(1_080_000 * 12)
    meaning_ids: list[str] = []
    spoke_axes: list[list[str]] = []
    count = 0
    for index, address in enumerate(iter_direction_addresses(geometry)):
        if index >= 1_080_000:
            raise ValueError("approved directional layout exceeds 1.08M addresses")
        struct.pack_into("<fff", positions, index * 12, *address.coordinates)
        offset = index % 100
        if offset == 0:
            if address.target_axis_id is not None or address.distance_level != 0:
                raise ValueError("approved directional center order differs")
            meaning_ids.append(address.meaning_id)
            spoke_axes.append([])
        elif (offset - 1) % 9 == 0:
            if address.target_axis_id is None or address.distance_level != 1:
                raise ValueError("approved directional spoke order differs")
            spoke_axes[-1].append(address.target_axis_id)
        count = index + 1
    if (count != 1_080_000 or len(meaning_ids) != 10_800
            or len(set(meaning_ids)) != 10_800
            or any(len(axes) != 11 or len(set(axes)) != 11 for axes in spoke_axes)):
        raise ValueError("approved directional layout is incomplete or duplicated")
    return PackedDirectionGeometry(
        positions_f32le=bytes(positions),
        meaning_indices=MappingProxyType({meaning_id: index
                                          for index, meaning_id in enumerate(meaning_ids)}),
        spoke_axes=tuple(tuple(axes) for axes in spoke_axes),
    )


@dataclass(frozen=True, slots=True)
class SimilarityHit:
    meaning_id: str
    cosine_similarity: float

    def __post_init__(self) -> None:
        _meaning_axis(self.meaning_id)
        _score(self.cosine_similarity, "meaning similarity")


@dataclass(frozen=True, slots=True)
class AxisFit:
    evidence_id: str
    target_axis_id: str
    top_three: tuple[SimilarityHit, SimilarityHit, SimilarityHit]

    def __post_init__(self) -> None:
        if not isinstance(self.evidence_id, str) or not self.evidence_id.strip():
            raise ValueError("axis fit requires an evidence ID")
        if self.target_axis_id not in _AXIS_INDEX:
            raise ValueError("axis fit target is not approved")
        if (not isinstance(self.top_three, tuple) or len(self.top_three) != 3
                or any(not isinstance(hit, SimilarityHit)
                       or _meaning_axis(hit.meaning_id) != self.target_axis_id
                       for hit in self.top_three)
                or len({hit.meaning_id for hit in self.top_three}) != 3
                or tuple(sorted(self.top_three,
                                key=lambda hit: (-hit.cosine_similarity, hit.meaning_id)))
                   != self.top_three):
            raise ValueError("axis fit needs three unique, ordered approved meaning hits")

    @property
    def score(self) -> float:
        return min(1.0, max(0.0, math.fsum(hit.cosine_similarity
                                             for hit in self.top_three) / 3))


def top_three_axis_fit(
    evidence_id: str,
    evidence_vector: Sequence[float],
    target_axis_id: str,
    approved_vectors: Sequence[tuple[str, Sequence[float]]],
) -> AxisFit:
    """Compare one evidence vector with all 900 supplied approved axis vectors."""
    if target_axis_id not in _AXIS_INDEX or len(approved_vectors) != 900:
        raise ValueError("axis fit requires one complete approved 900-meaning axis")
    query = validated_embedding(evidence_vector)
    expected = {f"pdm:v0.7-m4/{target_axis_id}/r{region:02d}/m{slot:03d}"
                for region in range(1, 10) for slot in range(1, 101)}
    if {meaning_id for meaning_id, _ in approved_vectors} != expected:
        raise ValueError("axis vectors must cover exactly the approved 900 meaning IDs")
    hits = []
    for meaning_id, vector in approved_vectors:
        values = validated_embedding(vector)
        hits.append(SimilarityHit(meaning_id, max(-1.0, min(1.0, _dot(query, values)))))
    hits.sort(key=lambda hit: (-hit.cosine_similarity, hit.meaning_id))
    return AxisFit(evidence_id, target_axis_id, tuple(hits[:3]))


@dataclass(frozen=True, slots=True)
class EvidenceDirection:
    evidence_id: str
    center_similarity: float

    def __post_init__(self) -> None:
        if not isinstance(self.evidence_id, str) or not self.evidence_id.strip():
            raise ValueError("directional evidence requires an evidence ID")
        _score(self.center_similarity, "center similarity")
        if self.center_similarity < 0:
            raise ValueError("approved center evidence needs nonnegative similarity")


@dataclass(frozen=True, slots=True)
class PeripheralLight:
    address_id: str
    target_axis_id: str
    distance_level: int
    axis_fit: float
    brightness: float
    display_brightness: int


@dataclass(frozen=True, slots=True)
class DirectionalBrightness:
    meaning_id: str
    formula_version: str
    evidence: tuple[EvidenceDirection, ...]
    axis_fits: tuple[AxisFit, ...]
    center_brightness: float
    center_display_brightness: int
    peripheral: tuple[PeripheralLight, ...]

    @property
    def evidence_ids(self) -> tuple[str, ...]:
        return tuple(item.evidence_id for item in self.evidence)


def directional_brightness(
    meaning_id: str,
    evidence: Iterable[EvidenceDirection],
    axis_fits: Iterable[AxisFit],
) -> DirectionalBrightness:
    """Calculate the fixed M1 weighted direction and nine-level decay formula."""
    source_axis = _meaning_axis(meaning_id)
    unique: dict[str, EvidenceDirection] = {}
    for item in evidence:
        if not isinstance(item, EvidenceDirection):
            raise TypeError("evidence must contain EvidenceDirection values")
        previous = unique.setdefault(item.evidence_id, item)
        if previous != item:
            raise ValueError("conflicting duplicate evidence ID")
    fits: dict[tuple[str, str], AxisFit] = {}
    for item in axis_fits:
        if not isinstance(item, AxisFit):
            raise TypeError("axis_fits must contain AxisFit values")
        key = (item.evidence_id, item.target_axis_id)
        if item.evidence_id not in unique or item.target_axis_id == source_axis:
            raise ValueError("axis fit is outside the center evidence or non-own axes")
        previous = fits.setdefault(key, item)
        if previous != item:
            raise ValueError("conflicting duplicate axis fit")
    retained = tuple(unique[key] for key in sorted(unique))
    denominator = math.fsum(max(0.0, item.center_similarity) for item in retained)
    raw_center = math.fsum(item.center_similarity for item in retained) / len(retained) if retained else 0.0
    center = min(0.99, max(0.0, raw_center)) if denominator > 0 else 0.0
    expected_fit_keys = {(item.evidence_id, axis_id) for item in retained
                         if item.center_similarity > 0
                         for axis_id in EXPECTED_AXES if axis_id != source_axis}
    if denominator > 0 and set(fits) != expected_fit_keys:
        raise ValueError("each positive center evidence needs eleven complete axis fits")
    if denominator == 0 and fits:
        raise ValueError("zero-denominator evidence cannot contribute axis fits")
    sigma = 1 + 4 * center
    peripheral: list[PeripheralLight] = []
    for axis_id in EXPECTED_AXES:
        if axis_id == source_axis:
            continue
        axis_fit = (math.fsum(item.center_similarity * fits[item.evidence_id, axis_id].score
                              for item in retained if item.center_similarity > 0) / denominator
                    if denominator > 0 else 0.0)
        axis_fit = min(1.0, max(0.0, axis_fit))
        for distance in range(1, 10):
            brightness = center * axis_fit * math.exp(-(distance * distance) / (2 * sigma * sigma))
            peripheral.append(PeripheralLight(
                address_id=_address_id(meaning_id, axis_id, distance),
                target_axis_id=axis_id,
                distance_level=distance,
                axis_fit=axis_fit,
                brightness=brightness,
                display_brightness=display_brightness(brightness),
            ))
    return DirectionalBrightness(
        meaning_id=meaning_id, formula_version=FORMULA_VERSION,
        evidence=retained,
        axis_fits=tuple(fits[key] for key in sorted(fits)),
        center_brightness=center,
        center_display_brightness=display_brightness(center),
        peripheral=tuple(peripheral),
    )
