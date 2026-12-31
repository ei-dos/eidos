"""Shared API dependencies and snapshot response conversion."""
from __future__ import annotations

from datetime import datetime
from typing import Literal, TypedDict
from uuid import UUID

from fastapi import Request

from eidos.api.schemas import CellSummary, SnapshotSummary
from eidos.moonphase import CellState, Snapshot
from eidos.storage import PostgresRepository


def _repository(request: Request) -> PostgresRepository:
    return request.app.state.repository

def selected_request_item(
    repository: PostgresRepository,
    tenant_id: str,
    request_id: str,
    item_order: int,
    expected_import_id: str | UUID | None = None,
) -> dict | None:
    """Resolve one tenant-scoped alias, not a grant to read its contents.

    Every caller must still check accepted status, source rights, provenance,
    generation and withdrawal as required by its operation.
    """
    request = repository.get_request(tenant_id, request_id)
    items = request.get("items") if isinstance(request, dict) else None
    if not isinstance(items, (list, tuple)):
        return None
    item = next((row for row in items
                 if isinstance(row, dict) and row.get("item_order") == item_order), None)
    if item is None or (expected_import_id is not None
                        and str(item.get("import_id")) != str(expected_import_id)):
        return None
    return item


def _cell_summary(cell: CellState) -> CellSummary:
    """Convert a domain cell without exposing observation or evidence IDs."""
    return CellSummary(
        slot_id=cell.slot_id,
        coordinates=cell.coordinates,
        frequency=cell.frequency,
        brightness=cell.brightness,
        observation_count=cell.observation_count,
    )


class SnapshotResponseFields(TypedDict):
    status: Literal["ready", "empty"]
    selection_version: str
    map_version: str
    crosswalk_version: str
    formula_version: str
    geometry_version: str
    observation_rule_versions: tuple[str, ...]
    start_utc: datetime
    end_utc: datetime
    timezone_name: str
    active_cell_count: int
    unknown_time_observation_count: int
    unassigned_count: int
    cell_states: tuple[CellSummary, ...]


def snapshot_response_fields(snapshot: Snapshot) -> SnapshotResponseFields:
    """Shared public fields; deliberately exclude source and storage identities."""
    return SnapshotResponseFields(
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
        unassigned_count=len(snapshot.unassigned),
        cell_states=tuple(_cell_summary(cell) for cell in snapshot.cell_states),
    )


def _snapshot_summary(stored_snapshot_id: str, snapshot: Snapshot) -> SnapshotSummary:
    return SnapshotSummary(
        stored_snapshot_id=stored_snapshot_id,
        snapshot_id=snapshot.snapshot_id,
        **snapshot_response_fields(snapshot),
    )
