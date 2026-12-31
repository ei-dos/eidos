"""Shared API dependencies and snapshot response conversion."""
from __future__ import annotations

from fastapi import Request

from eidos.api.schemas import CellSummary, SnapshotSummary
from eidos.moonphase import CellState, Snapshot
from eidos.storage import PostgresRepository


def _repository(request: Request) -> PostgresRepository:
    return request.app.state.repository

def _cell_summary(cell: CellState) -> CellSummary:
    """Convert a domain cell without exposing observation or evidence IDs."""
    return CellSummary(
        slot_id=cell.slot_id,
        coordinates=cell.coordinates,
        frequency=cell.frequency,
        brightness=cell.brightness,
        observation_count=cell.observation_count,
    )


def _snapshot_summary(stored_snapshot_id: str, snapshot: Snapshot) -> SnapshotSummary:
    return SnapshotSummary(
        stored_snapshot_id=stored_snapshot_id,
        snapshot_id=snapshot.snapshot_id,
        status=snapshot.status,
        selection_version=snapshot.selection_version,
        map_version=snapshot.map_version,
        crosswalk_version=snapshot.crosswalk_version,
        formula_version=snapshot.formula_version,
        geometry_version=snapshot.geometry_version,
        observation_rule_versions=snapshot.observation_rule_versions,
        start_utc=snapshot.start_utc,
        end_utc=snapshot.end_utc,
        timezone_name=snapshot.timezone_name,
        active_cell_count=snapshot.active_cell_count,
        unknown_time_observation_count=snapshot.unknown_time_observation_count,
        unassigned_count=snapshot.unassigned_count,
        cell_states=tuple(_cell_summary(cell) for cell in snapshot.cell_states),
    )
