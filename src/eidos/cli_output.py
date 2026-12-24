"""JSON-only CLI response adapters (no business logic)."""
from __future__ import annotations

from eidos.application.diagnostics.fixture_import import PipelineResult, ValidationOutcome
from eidos.application.diagnostics.projection import StoredProjectionResult
from eidos.moonphase import Snapshot

def serialize_result(result: PipelineResult) -> dict[str, object]:
    """Return a compact, raw-content-free JSON-compatible summary."""
    return {
        "imports": [
            {
                "import_id": str(item.import_id),
                "status": item.status,
                "replayed": item.replayed,
                "quarantine_reason": item.quarantine_reason,
                **_serialize_validation(result.import_validation.get(str(item.import_id))),
            }
            for item in result.imports
        ],
        "quarantined": [
            {
                "record_id": str(item.record_id),
                "status": item.status,
                "replayed": item.replayed,
                **_serialize_validation(result.quarantine_validation.get(str(item.record_id))),
            }
            for item in result.quarantined
        ],
    }

def _serialize_validation(outcome: ValidationOutcome | None) -> dict[str, object]:
    if outcome is None:
        return {}
    return {
        "validation_decision": outcome.decision,
        "contract_version": outcome.contract_version,
        "parser_version": outcome.parser_version,
        "validation_reason": outcome.reason,
    }

def serialize_request_result(result) -> dict[str, object]:
    return {"request_id": result.request_id, "fingerprint": result.fingerprint,
            "status": result.status, "replayed": result.replayed}

def serialize_request_summary(summary: dict[str, object] | None) -> dict[str, object] | None:
    if summary is None:
        return None
    request = dict(summary["request"])
    for key in ("created_at", "updated_at"):
        if request.get(key) is not None:
            request[key] = request[key].isoformat()
    items = []
    for raw in summary["items"]:
        item = dict(raw)
        for key in ("import_id", "quarantine_record_id"):
            if item.get(key) is not None:
                item[key] = str(item[key])
        items.append(item)
    return {"request": request, "items": items}

def serialize_snapshot(snapshot: Snapshot | None) -> dict[str, object]:
    """Serialize stored snapshot state without disclosing source text."""
    if snapshot is None:
        return {"found": False, "snapshot": None}
    return {
        "found": True,
        "snapshot": {
            "snapshot_id": snapshot.snapshot_id,
            "status": snapshot.status,
            "selection_version": snapshot.selection_version,
            "map_version": snapshot.map_version,
            "crosswalk_version": snapshot.crosswalk_version,
            "formula_version": snapshot.formula_version,
            "geometry_version": snapshot.geometry_version,
            "start_utc": snapshot.start_utc.isoformat().replace("+00:00", "Z"),
            "end_utc": snapshot.end_utc.isoformat().replace("+00:00", "Z"),
            "timezone_name": snapshot.timezone_name,
            "active_cell_count": snapshot.active_cell_count,
            "unknown_time_observation_count": snapshot.unknown_time_observation_count,
            "unassigned_count": snapshot.unassigned_count,
            "cell_states": [
                {
                    "slot_id": cell.slot_id,
                    "coordinates": list(cell.coordinates),
                    "frequency": cell.frequency,
                    "brightness": cell.brightness,
                    "observation_count": cell.observation_count,
                    "observation_ids": list(cell.observation_ids),
                }
                for cell in snapshot.cell_states
            ],
            "unassigned": [
                {"observation_id": item.observation_id, "reason": item.reason}
                for item in snapshot.unassigned
            ],
        },
    }

def serialize_stored_projection(result: StoredProjectionResult) -> dict[str, object]:
    """Serialize the M4 completion summary and its verified snapshot readback."""
    return {
        "request_id": result.request_id,
        "item_order": result.item_order,
        "import_id": result.import_id,
        "stored_snapshot_id": result.stored_snapshot_id,
        "content_snapshot_id": result.content_snapshot_id,
        "project_replayed": result.project_replayed,
        "snapshot_replayed": result.snapshot_replayed,
        "observation_count": result.observation_count,
        "membership_count": result.membership_count,
        "unassigned_count": result.unassigned_count,
        "snapshot": serialize_snapshot(result.snapshot)["snapshot"],
    }
