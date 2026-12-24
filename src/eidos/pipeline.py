"""Compatibility ingestion pipeline and serialization adapters."""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from hashlib import sha256
from typing import Iterable, Mapping, Sequence

from eidos.application import NativeImportResult as NativePipelineResult
from eidos.application import import_native_exports
from eidos.application.stored_projection import _FIXTURE_EVIDENCE as _FIXTURE_EVIDENCE
from eidos.application.stored_projection import (
    _FIXTURE_SOURCE_DIGESTS as _FIXTURE_SOURCE_DIGESTS,
)
from eidos.application.stored_projection import _FIXTURE_SOURCE_ID as _FIXTURE_SOURCE_ID
from eidos.application.stored_projection import (
    _FIXTURE_SOURCE_KIND as _FIXTURE_SOURCE_KIND,
)
from eidos.application.stored_projection import _SELECTION_VERSION as _SELECTION_VERSION
from eidos.application.stored_projection import (
    ActivePdmSnapshotResult as ActivePdmSnapshotResult,
)
from eidos.application.stored_projection import (
    InvalidSnapshotSelection as InvalidSnapshotSelection,
)
from eidos.application.stored_projection import (
    StoredPdmSnapshotResult as StoredPdmSnapshotResult,
)
from eidos.application.stored_projection import (
    StoredProjectionResult as StoredProjectionResult,
)
from eidos.application.stored_projection import (
    _is_pinned_fixture_source as _is_pinned_fixture_source,
)
from eidos.application.stored_projection import (
    _matches_fixture_evidence as _matches_fixture_evidence,
)
from eidos.application.stored_projection import (
    _merge_shared_stored_projections as _merge_shared_stored_projections,
)
from eidos.application.stored_projection import (
    _native_projection_from_stored_import as _native_projection_from_stored_import,
)
from eidos.application.stored_projection import (
    _stored_message_fingerprints as _stored_message_fingerprints,
)
from eidos.application.stored_projection import (
    _unsupported_resolution as _unsupported_resolution,
)
from eidos.application.stored_projection import (
    _validate_canonical_stored_projection as _validate_canonical_stored_projection,
)
from eidos.application.stored_projection import (
    _validate_selected_fixture_import as _validate_selected_fixture_import,
)
from eidos.application.stored_projection import (
    _validate_selected_fixture_item as _validate_selected_fixture_item,
)
from eidos.application.stored_projection import (
    _validate_shared_source_message_fingerprints as _validate_shared_source_message_fingerprints,
)
from eidos.application.stored_projection import (
    project_active_stored_pdm_selection as project_active_stored_pdm_selection,
)
from eidos.application.stored_projection import (
    project_stored_pdm_request as project_stored_pdm_request,
)
from eidos.application.stored_projection import (
    project_stored_request as project_stored_request,
)
from eidos.ingestion.parser import (
    M2_CONTRACT_VERSION,
    M2_PARSER_VERSION,
    PARSER_VERSION,
    parse_documents,
)
from eidos.moonphase import Snapshot
from eidos.moonphase import utc_bounds_for_local_dates as utc_bounds_for_local_dates
from eidos.storage import ImportResult, PostgresRepository, QuarantineResult
from eidos.storage.evidence import (
    StoredProjectionUnavailable as StoredProjectionUnavailable,
)


@dataclass(frozen=True)
class PipelineResult:
    """The imports and invalid records produced by one input batch."""

    imports: tuple[ImportResult, ...]
    quarantined: tuple[QuarantineResult, ...]
    import_validation: Mapping[str, "ValidationOutcome"] = field(default_factory=dict)
    quarantine_validation: Mapping[str, "ValidationOutcome"] = field(default_factory=dict)

@dataclass(frozen=True)
class ValidationOutcome:
    """Contract/version verdict associated with a CLI import or quarantine."""

    decision: str
    contract_version: str | None
    parser_version: str | None
    reason: str | None = None

def run_pipeline(
    payloads: Iterable[bytes], *, tenant_id: str, repository: PostgresRepository,
    import_intents: Sequence[str] | None = None,
) -> PipelineResult:
    """Parse, persist accepted conversations, and persist parser quarantines.

    Quarantine records are persisted without requiring an accepted import, so
    malformed inputs never need fabricated message, conversation, or source IDs.
    """
    inputs = list(payloads)
    intents = list(import_intents) if import_intents is not None else ["development"] * len(inputs)
    if len(intents) != len(inputs):
        raise ValueError("import_intents must have exactly one value per input")
    imports_list: list[ImportResult] = []
    quarantined_list: list[QuarantineResult] = []
    import_validation: dict[str, ValidationOutcome] = {}
    quarantine_validation: dict[str, ValidationOutcome] = {}
    grouped: dict[str, list[bytes]] = {}
    for payload, intent in zip(inputs, intents, strict=True):
        grouped.setdefault(intent, []).append(payload)
    # Parse each intent independently so replay collapse never crosses an
    # approved import-intent boundary.
    for intent, intent_payloads in grouped.items():
        accepted, parser_quarantines = parse_documents(intent_payloads, import_intent=intent)
        for item in accepted:
            import_result = repository.import_conversation(tenant_id, item)
            imports_list.append(import_result)
            if item.provenance.contract_version == M2_CONTRACT_VERSION:
                import_validation[str(import_result.import_id)] = ValidationOutcome(
                    "quarantined" if import_result.status == "quarantined" else "valid",
                    M2_CONTRACT_VERSION,
                    M2_PARSER_VERSION,
                    import_result.quarantine_reason,
                )
        if parser_quarantines:
            persisted = repository.persist_parser_quarantines(tenant_id, parser_quarantines)
            quarantined_list.extend(persisted)
            selectors_by_digest = _contract_selectors_by_digest(
                intent_payloads, (record.source_sha256_utf8 for record in parser_quarantines)
            )
            for record, outcome in zip(parser_quarantines, persisted, strict=True):
                selector = selectors_by_digest[record.source_sha256_utf8]
                if selector == "m1":
                    continue
                contract_version, parser_version = _versions_for_selector(selector)
                quarantine_validation[str(outcome.record_id)] = ValidationOutcome(
                    "quarantined", contract_version, parser_version, record.reason
                )
    imports, quarantined = tuple(imports_list), tuple(quarantined_list)
    return PipelineResult(
        imports=imports,
        quarantined=quarantined,
        import_validation=import_validation,
        quarantine_validation=quarantine_validation,
    )

def run_native_pipeline(
    exports: Iterable[tuple[str, bytes]], *, export_namespace: str,
    tenant_id: str, request_id: str, repository: PostgresRepository,
    import_intent: str = "native-export",
) -> NativePipelineResult:
    """Compatibility entrypoint for the shared native import use case."""
    return import_native_exports(
        exports,
        export_namespace=export_namespace,
        tenant_id=tenant_id,
        request_id=request_id,
        repository=repository,
        import_intent=import_intent,
    )

def _contract_selector_for_digest(payloads: Sequence[bytes], source_digest: str) -> str | None:
    for payload in payloads:
        if not isinstance(payload, bytes):
            continue
        if sha256(payload).hexdigest() != source_digest:
            continue
        try:
            document = json.loads(payload.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            return None
        return document.get("contract_version") if isinstance(document, dict) else None
    return None

def _contract_selectors_by_digest(
    payloads: Sequence[bytes], source_digests: Iterable[str]
) -> dict[str, str | None]:
    """Resolve contract selectors once per quarantined payload digest."""
    needed = set(source_digests)
    selectors: dict[str, str | None] = {}
    for payload in payloads:
        if not isinstance(payload, bytes):
            continue
        digest = sha256(payload).hexdigest()
        if digest not in needed or digest in selectors:
            continue
        try:
            document = json.loads(payload.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            selectors[digest] = None
            continue
        selectors[digest] = document.get("contract_version") if isinstance(document, dict) else None
    return {digest: selectors.get(digest) for digest in needed}

def _versions_for_selector(selector: str | None) -> tuple[str | None, str | None]:
    if selector == M2_CONTRACT_VERSION:
        return M2_CONTRACT_VERSION, M2_PARSER_VERSION
    if selector == "m1":
        return "m1", PARSER_VERSION
    return None, None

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
