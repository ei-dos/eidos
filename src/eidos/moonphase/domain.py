"""Immutable Moonphase domain values for the approved M2 fixture."""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import datetime
from functools import lru_cache
from types import MappingProxyType
from typing import Literal, Mapping

from eidos.moonphase.geometry import APPROVED_GEOMETRY_VERSION, load_approved_geometry
from eidos.paths import ONTOLOGY_CATALOG_ROOT
from eidos.pdm.domain import Unassigned
from eidos.pdm.meaning_catalog import load_approved_catalog

FORMULA_VERSION = "moonphase-formula:m2-fixture:v0.1.0"
SEMANTIC_FORMULA_VERSION = "moonphase-formula:accepted-cosine-mean-cap99:v2"
GEOMETRY_VERSION = "moonphase-geometry:m2-fixture:v0.1.0"
ALTERNATE_GEOMETRY_VERSION = "moonphase-geometry:m2-fixture:v0.2.0"

SLOT_A = "pdm:slot:fixture:preferences:music"
SLOT_B = "pdm:slot:fixture:goals_aspirations:career:data-engineering"
SLOT_C = "pdm:slot:fixture:alternate:music"
SLOT_COORDINATES: Mapping[str, tuple[float, float, float]] = MappingProxyType(
    {
        SLOT_A: (0.0, 0.525731, 0.850651),
        SLOT_B: (0.525731, 0.850651, 0.0),
    }
)
ALTERNATE_SLOT_COORDINATES: Mapping[str, tuple[float, float, float]] = MappingProxyType(
    {SLOT_B: SLOT_COORDINATES[SLOT_B], SLOT_C: (0.850651, 0.0, 0.525731)}
)
COORDINATES_BY_GEOMETRY = MappingProxyType({
    GEOMETRY_VERSION: SLOT_COORDINATES,
    ALTERNATE_GEOMETRY_VERSION: ALTERNATE_SLOT_COORDINATES,
})


@lru_cache(maxsize=1)
def _approved_coordinates() -> Mapping[str, tuple[float, float, float]]:
    catalog = load_approved_catalog(ONTOLOGY_CATALOG_ROOT)
    geometry = load_approved_geometry(catalog)
    return MappingProxyType({slot.production_id: slot.coordinates for slot in geometry.slots})


def _required_text(value: object, label: str) -> None:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{label} must be a non-empty string")


def _aware_utc(value: datetime, label: str) -> None:
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"{label} must be a timezone-aware datetime")


@dataclass(frozen=True, slots=True)
class CellState:
    """One active slot in a deterministic snapshot, with its source lineage."""

    slot_id: str
    coordinates: tuple[float, float, float]
    frequency: float
    brightness: float
    observation_count: int
    observation_ids: tuple[str, ...]
    selection_version: str
    snapshot_id: str
    map_version: str
    crosswalk_version: str
    formula_version: str
    geometry_version: str
    evidence_ids: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        for label in (
            "slot_id",
            "selection_version",
            "snapshot_id",
            "map_version",
            "crosswalk_version",
            "formula_version",
            "geometry_version",
        ):
            _required_text(getattr(self, label), label)
        geometry = (_approved_coordinates() if self.geometry_version == APPROVED_GEOMETRY_VERSION
                    else COORDINATES_BY_GEOMETRY.get(self.geometry_version, {}))
        if self.slot_id not in geometry or self.coordinates != geometry[self.slot_id]:
            raise ValueError("cell coordinates must match the fixed geometry")
        if isinstance(self.frequency, bool) or not isinstance(self.frequency, (int, float)) or not math.isfinite(self.frequency) or self.frequency <= 0:
            raise ValueError("active cell frequency must be finite and positive")
        if isinstance(self.brightness, bool) or not isinstance(self.brightness, (int, float)) or not math.isfinite(self.brightness) or not 0 < self.brightness < 1:
            raise ValueError("cell brightness must be finite and between 0 and 1")
        if isinstance(self.observation_count, bool) or not isinstance(self.observation_count, int) or self.observation_count <= 0:
            raise ValueError("observation_count must be a positive integer")
        if not isinstance(self.observation_ids, tuple):
            raise TypeError("observation_ids must be an immutable tuple")
        if tuple(sorted(set(self.observation_ids))) != self.observation_ids or len(self.observation_ids) != self.observation_count:
            raise ValueError("observation_ids must be sorted, unique, and match observation_count")
        if any(not isinstance(value, str) or not value.strip() for value in self.observation_ids):
            raise ValueError("observation_ids must contain non-empty strings")
        if (not isinstance(self.evidence_ids, tuple)
                or tuple(sorted(set(self.evidence_ids))) != self.evidence_ids):
            raise ValueError("evidence_ids must be sorted and unique")
        if any(not isinstance(value, str) or not value.strip() for value in self.evidence_ids):
            raise ValueError("evidence_ids must contain non-empty strings")
        if self.geometry_version == APPROVED_GEOMETRY_VERSION and len(self.evidence_ids) != self.observation_count:
            raise ValueError("approved cells require one evidence ID per observation")


@dataclass(frozen=True, slots=True)
class Snapshot:
    """Immutable aggregation result and the versions and selection that produced it."""

    snapshot_id: str
    selection_version: str
    map_version: str
    crosswalk_version: str
    formula_version: str
    geometry_version: str
    start_utc: datetime
    end_utc: datetime
    timezone_name: str
    observation_rule_versions: tuple[str, ...]
    cell_states: tuple[CellState, ...]
    unassigned: tuple[Unassigned, ...]
    unknown_time_observation_count: int

    @property
    def status(self) -> Literal["ready", "empty"]:
        """Whether the snapshot contains any active CellStates."""
        return "ready" if self.cell_states else "empty"

    @property
    def active_cell_count(self) -> int:
        return len(self.cell_states)

    @property
    def unknown_time_count(self) -> int:
        return self.unknown_time_observation_count

    @property
    def unassigned_count(self) -> int:
        return len(self.unassigned)

    def __post_init__(self) -> None:
        for label in (
            "snapshot_id",
            "selection_version",
            "map_version",
            "crosswalk_version",
            "formula_version",
            "geometry_version",
            "timezone_name",
        ):
            _required_text(getattr(self, label), label)
        _aware_utc(self.start_utc, "start_utc")
        _aware_utc(self.end_utc, "end_utc")
        if self.start_utc.utcoffset().total_seconds() != 0 or self.end_utc.utcoffset().total_seconds() != 0:
            raise ValueError("snapshot bounds must be normalized to UTC")
        if self.start_utc >= self.end_utc:
            raise ValueError("snapshot bounds must be a non-empty half-open interval")
        if tuple(sorted(set(self.observation_rule_versions))) != self.observation_rule_versions:
            raise ValueError("observation_rule_versions must be sorted and unique")
        if not isinstance(self.observation_rule_versions, tuple) or not isinstance(self.cell_states, tuple) or not isinstance(self.unassigned, tuple):
            raise TypeError("snapshot collections must be immutable tuples")
        if tuple(sorted(self.cell_states, key=lambda item: item.slot_id)) != self.cell_states:
            raise ValueError("cell_states must be sorted by slot_id")
        if any(not isinstance(item, CellState) for item in self.cell_states):
            raise TypeError("cell_states must contain CellState values")
        if any(not isinstance(item, Unassigned) for item in self.unassigned):
            raise TypeError("unassigned must contain Unassigned values")
        if any(item.snapshot_id != self.snapshot_id for item in self.cell_states):
            raise ValueError("cell state snapshot_id must match its parent snapshot")
        for item in self.cell_states:
            if (
                item.selection_version != self.selection_version
                or item.map_version != self.map_version
                or item.crosswalk_version != self.crosswalk_version
                or item.formula_version != self.formula_version
                or item.geometry_version != self.geometry_version
            ):
                raise ValueError("cell state lineage must match its parent snapshot")
        if isinstance(self.unknown_time_observation_count, bool) or not isinstance(self.unknown_time_observation_count, int) or self.unknown_time_observation_count < 0:
            raise ValueError("unknown_time_observation_count must be a non-negative integer")
