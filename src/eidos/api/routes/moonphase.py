"""Moonphase projection, current snapshots and source evidence."""
from __future__ import annotations

import base64
import hashlib
from datetime import datetime
from functools import lru_cache
from typing import Literal

from fastapi import Depends, FastAPI, HTTPException, Path, Query, Request, Response
from pydantic import BaseModel, ConfigDict
from sqlalchemy import Engine
from sqlalchemy.exc import SQLAlchemyError

from eidos import application
from eidos.application.animal_observation_detail import (
    AnimalObservationDetailService,
    DetailEvidence,
    GeneratedDetailClaim,
)
from eidos.application.owner_local_rights import owner_local_grant_provider
from eidos.application.owner_local_rights import current_owner_local_operation_allowed
from eidos.api.auth import Principal, current_pilot_principal, current_principal
from eidos.api.dependencies import _repository, _snapshot_summary
from eidos.api.models import SnapshotProjectRequest, SnapshotProjectResponse
from eidos.api.schemas import (
    CellEvidenceResponse,
    CellSummary,
    CurrentDirectionalLightResponse,
    CurrentDirectionalSparseResponse,
    AnimalDetailClaim,
    AnimalDetailEvidenceRef,
    AnimalDetailPeriod,
    DirectionalGeometryIndexManifest,
    DirectionalGeometryMeaningIndex,
    DirectionalGeometrySpokeIndex,
    AnimalObservationDetailResponse,
    EvidenceSpanResponse,
    SnapshotCellLineageResponse,
    SnapshotSummary,
    VisibleEgoProfile,
    VisibleMoonphaseCellEvidenceResponse,
    VisibleMoonphaseEvidenceSpan,
    VisibleMoonphaseGeometryResponse,
    VisibleDirectionalGeometryResponse,
    VisibleMoonphaseSnapshotResponse,
)
from eidos.application.directional_runtime import read_current_directional_sparse
from eidos.application.journey_timeline import build_journey_timeline
from eidos.application.expression_current import (
    build_expression_current,
    build_expression_journey,
)
from eidos.moonphase.expression_layout import read_expression_layout
from eidos.moonphase import Snapshot
from eidos.moonphase.geometry import (
    APPROVED_GEOMETRY_VERSION,
    load_approved_geometry,
)
from eidos.moonphase.directional import pack_approved_directions
from eidos.moonphase.profiles import EGO_PROFILES, ordered_profiles
from eidos.paths import ONTOLOGY_CATALOG_ROOT
from eidos.pdm.approved_bridge import BRIDGE_CROSSWALK_VERSION
from eidos.pdm.catalog_matching import CATALOG_CROSSWALK_VERSION, SEMANTIC_CROSSWALK_VERSION, SIMILARITY_CROSSWALK_VERSION, SINGLE_SIMILARITY_CROSSWALK_VERSION, SIMILARITY_CROSSWALK_VERSIONS, MULTILINGUAL_SIMILARITY_CROSSWALK_VERSION
from eidos.pdm.meaning_catalog import APPROVED_MAP_VERSION, load_approved_catalog
from eidos.moonphase import utc_bounds_for_local_dates
from eidos.storage import PostgresRepository
from eidos.storage.repositories.snapshot_lineage import SnapshotLineageTarget
from eidos.storage.directional_cache import DirectionalCacheConflict, DirectionalSparseCache
from eidos.storage.repositories.common import native_span_source_allowed


class JourneyCellValue(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    slot_id: str
    brightness: float


class JourneyFrameResponse(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    source_time_utc: datetime
    active_cell_count: int
    cells: tuple[JourneyCellValue, ...]


class MoonphaseJourneyResponse(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    status: Literal["ready", "no_data"]
    selection_generation: int
    start_utc: datetime
    end_utc: datetime
    unknown_time_observation_count: int
    frames: tuple[JourneyFrameResponse, ...]
    expression: "ExpressionJourneyResponse | None" = None


class ExpressionCellResponse(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    meaning_id: str
    active_count: int
    brightness: int
    evidence_count: int


class ExpressionJourneyFrameResponse(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    source_time_utc: datetime | None
    current: tuple[ExpressionCellResponse, ...]
    final: bool


class ExpressionJourneyResponse(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    layout_version: str
    frames: tuple[ExpressionJourneyFrameResponse, ...]
    unknown_time_evidence_count: int


class VisibleExpressionCurrentResponse(VisibleMoonphaseSnapshotResponse):
    expression: "ExpressionCurrentResponse | None" = None


class ExpressionCurrentResponse(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    layout_version: str
    current: tuple[ExpressionCellResponse, ...]
    unknown_time_evidence_count: int


def register_moonphase_routes(app: FastAPI, engine: Engine, demo_embedding_version: str) -> None:
    def snapshot_cells_evidence(
        repository: PostgresRepository,
        tenant_id: str,
        stored_snapshot_id: str,
        request_id: str,
        item_order: int,
        slot_ids: tuple[str, ...],
        **kwargs: object,
    ) -> dict[str, list[dict[str, object]] | None]:
        bulk_read = getattr(repository, "get_snapshot_cells_evidence", None)
        if not callable(bulk_read):
            raise HTTPException(404, "current Moonphase evidence is unavailable")
        return bulk_read(
            tenant_id, stored_snapshot_id, request_id, item_order, slot_ids, **kwargs,
        )

    def snapshot_cell_lineages(
        repository: PostgresRepository,
        tenant_id: str,
        stored_snapshot_id: str,
        request_id: str,
        item_order: int,
        targets: tuple[SnapshotLineageTarget, ...],
    ) -> tuple[dict[str, object] | None, ...]:
        bulk_read = getattr(repository, "get_snapshot_cell_lineages", None)
        if not callable(bulk_read):
            raise HTTPException(404, "current Moonphase lineage is unavailable")
        return bulk_read(
            tenant_id, stored_snapshot_id, request_id, item_order, targets,
        )

    detail_service = getattr(app.state, "animal_observation_detail_service", None)
    if detail_service is None:
        detail_service = AnimalObservationDetailService()
        app.state.animal_observation_detail_service = detail_service

    @lru_cache(maxsize=1)
    def approved_catalog():
        return load_approved_catalog(ONTOLOGY_CATALOG_ROOT)

    @lru_cache(maxsize=1)
    def approved_geometry():
        return load_approved_geometry(approved_catalog())

    @lru_cache(maxsize=1)
    def approved_directional_geometry_response() -> VisibleDirectionalGeometryResponse:
        packed = pack_approved_directions(approved_geometry())
        meanings = tuple(packed.meaning_indices.items())
        if (packed.count != 1_080_000 or len(meanings) != 10_800
                or len(packed.spoke_axes) != len(meanings)):
            raise ValueError("approved directional geometry pack is incomplete")
        manifest = DirectionalGeometryIndexManifest(
            address_version=packed.address_version,
            layout_version=packed.layout_version,
            position_count=packed.count,
            meanings=tuple(
                DirectionalGeometryMeaningIndex(
                    meaning_id=meaning_id,
                    center_index=meaning_index * 100,
                    spoke_axes=tuple(
                        DirectionalGeometrySpokeIndex(
                            axis_id=axis_id,
                            first_index=meaning_index * 100 + 1 + spoke_index * 9,
                            last_index=meaning_index * 100 + 9 + spoke_index * 9,
                        )
                        for spoke_index, axis_id in enumerate(packed.spoke_axes[meaning_index])
                    ),
                )
                for meaning_index, (meaning_id, _index) in enumerate(meanings)
            ),
        )
        return VisibleDirectionalGeometryResponse(
            status="approved",
            geometry_version=APPROVED_GEOMETRY_VERSION,
            map_version=approved_geometry().source_map_version,
            table_sha256=packed.geometry_sha256,
            address_version=packed.address_version,
            layout_version=packed.layout_version,
            coordinate_format="interleaved-f32le-xyz",
            position_count=packed.count,
            positions_sha256=hashlib.sha256(packed.positions_f32le).hexdigest(),
            positions_f32le_base64=base64.b64encode(packed.positions_f32le).decode("ascii"),
            index_manifest=manifest,
        )

    @lru_cache(maxsize=1)
    def approved_meaning_labels():
        return {meaning.production_id: meaning.label for meaning in approved_catalog().meanings}

    @lru_cache(maxsize=1)
    def directional_sparse_cache():
        return DirectionalSparseCache(engine) if engine is not None else None

    def current_owner_local_provider():
        return owner_local_grant_provider(
            getattr(app.state, "owner_local_rights_config", None),
        )

    def authorized_current_item(
        principal: Principal,
        repository: PostgresRepository,
        request_id: str,
        item_order: int,
        expected_import_id: str | None = None,
    ) -> dict:
        request_meta = repository.get_request(principal.tenant_id, request_id)
        item = next((row for row in request_meta["items"] if row["item_order"] == item_order), None) \
            if request_meta is not None else None
        if item is None or (expected_import_id is not None
                            and str(item.get("import_id")) != str(expected_import_id)):
            raise HTTPException(404, "current visible evidence is unavailable")
        source_id, source_revision = item.get("source_id"), item.get("source_revision")
        if not isinstance(source_id, str) or not source_id.startswith("chatgpt-native:"):
            stored = repository.get_request_import(principal.tenant_id, request_id, item_order)
            if (stored is None
                    or str(stored["import"].get("import_id")) != str(item.get("import_id"))
                    or (expected_import_id is not None
                        and str(stored["import"].get("import_id")) != str(expected_import_id))):
                raise HTTPException(404, "current visible evidence is unavailable")
            return stored
        source_sha256, source_locator = item.get("source_sha256"), item.get("source_locator")
        if not all(isinstance(value, str) and value for value in (
            source_id, source_revision, source_sha256, source_locator,
        )):
            raise HTTPException(404, "current visible evidence is unavailable")
        rights_bytes = getattr(app.state, "synthetic_rights_manifest", None)
        synthetic_allowed = (
            application.is_authorized_native_source(
                rights_bytes, {"source_sha256": source_sha256, "source_locator": source_locator},
            ) or native_span_source_allowed(rights_bytes, "query", source_sha256, source_locator=source_locator)
        )
        owner_provider = current_owner_local_provider()
        if not synthetic_allowed and not current_owner_local_operation_allowed(
            owner_provider, tenant_id=principal.tenant_id, source_id=source_id,
            source_sha256=source_sha256, operation="read", request_id=request_id,
            source_locator=source_locator,
        ):
            raise HTTPException(404, "current visible evidence is unavailable")
        stored = repository.get_request_import(principal.tenant_id, request_id, item_order)
        if (stored is None or (expected_import_id is not None
                               and str(stored["import"]["import_id"]) != str(expected_import_id))
                or str(stored["import"].get("import_id")) != str(item.get("import_id"))
                or stored.get("request_provenance", {}).get("source_sha256") != source_sha256
                or stored.get("request_provenance", {}).get("source_locator") != source_locator
                or (not synthetic_allowed and not current_owner_local_operation_allowed(
                    owner_provider, tenant_id=principal.tenant_id, source_id=source_id,
                    source_sha256=source_sha256, operation="read", request_id=request_id,
                    source_locator=source_locator,
                ))):
            raise HTTPException(404, "current visible evidence is unavailable")
        return stored

    def resolve_visible_moonphase_snapshot(
        principal: Principal,
        repository: PostgresRepository,
        conversation_choice: int,
        selection_generation: int,
        start_utc: datetime | None,
        end_utc: datetime | None,
    ) -> tuple[str, str, int, Snapshot]:
        if not principal.visible_browser_session:
            raise HTTPException(403, "authorized browser selection required")
        if (start_utc is None) != (end_utc is None):
            raise HTTPException(422, "invalid UTC bounds")
        if start_utc is not None and (
            start_utc.utcoffset() is None or end_utc is None or end_utc.utcoffset() is None
            or end_utc <= start_utc
        ):
            raise HTTPException(422, "invalid UTC bounds")
        selection = repository.get_active_import_selection(principal.tenant_id)
        if (selection is None or selection.generation != selection_generation
                or conversation_choice > len(selection.aliases)):
            raise HTTPException(404, "current visible selection is unavailable")
        request_id, item_order, selected_import_id = selection.aliases[conversation_choice - 1]
        stored = authorized_current_item(
            principal, repository, request_id, item_order, str(selected_import_id),
        )
        source_id = stored["import"].get("source_id")
        source_sha256 = stored.get("request_provenance", {}).get("source_sha256")
        source_locator = stored.get("request_provenance", {}).get("source_locator")
        rights_bytes = getattr(app.state, "synthetic_rights_manifest", None)
        owner_provider = current_owner_local_provider()
        synthetic_allowed = (
            application.is_authorized_native_source(
                rights_bytes, stored.get("request_provenance"),
            ) or native_span_source_allowed(rights_bytes, "query", source_sha256, source_locator=source_locator)
        )
        source_revision = stored["import"].get("source_revision")
        stored_snapshot_id = repository.find_current_moonphase_snapshot_id(
            principal.tenant_id,
            request_id,
            item_order,
            str(selected_import_id),
            start_utc=start_utc,
            end_utc=end_utc,
            preferred_crosswalk_versions=((MULTILINGUAL_SIMILARITY_CROSSWALK_VERSION, SIMILARITY_CROSSWALK_VERSION, SINGLE_SIMILARITY_CROSSWALK_VERSION, SEMANTIC_CROSSWALK_VERSION, CATALOG_CROSSWALK_VERSION)
                if stored.get("request_provenance", {}).get("source_sha256") == application.E92_SOURCE_SHA256
                else (MULTILINGUAL_SIMILARITY_CROSSWALK_VERSION, SIMILARITY_CROSSWALK_VERSION, SINGLE_SIMILARITY_CROSSWALK_VERSION, SEMANTIC_CROSSWALK_VERSION, CATALOG_CROSSWALK_VERSION, BRIDGE_CROSSWALK_VERSION)
                if isinstance(source_id, str) and source_id.startswith("chatgpt-native:") and not synthetic_allowed
                else None),
        )
        if stored_snapshot_id is None:
            raise HTTPException(404, "current Moonphase snapshot is unavailable")
        snapshot = repository.get_moonphase_snapshot(
            principal.tenant_id, stored_snapshot_id, request_id, item_order,
        )
        if snapshot is None:
            raise HTTPException(404, "current Moonphase snapshot is unavailable")
        if (snapshot.map_version == APPROVED_MAP_VERSION
                and snapshot.crosswalk_version in {BRIDGE_CROSSWALK_VERSION, CATALOG_CROSSWALK_VERSION, SEMANTIC_CROSSWALK_VERSION, *SIMILARITY_CROSSWALK_VERSIONS}
                and snapshot.geometry_version == APPROVED_GEOMETRY_VERSION):
            if not synthetic_allowed and not current_owner_local_operation_allowed(
                owner_provider, tenant_id=principal.tenant_id, source_id=source_id,
                source_sha256=source_sha256, operation="read", request_id=request_id,
                source_locator=stored.get("request_provenance", {}).get("source_locator"),
            ):
                raise HTTPException(404, "current visible evidence is unavailable")
            if snapshot.crosswalk_version in {SEMANTIC_CROSSWALK_VERSION, *SIMILARITY_CROSSWALK_VERSIONS}:
                # The aggregated result covers all selected aliases, not just the
                # selected conversation. Recheck each current grant using metadata
                # before summary release; exact source slices are checked on drill-down.
                if principal.pilot_user_session and not synthetic_allowed:
                    current = repository.read_owner_selection_metadata(
                        principal.tenant_id, owner_local_rights_provider=owner_provider,
                    )
                    if (current.generation != selection.generation
                            or current.selected_count != len(selection.aliases)
                            or tuple((alias.request_id, alias.item_order, alias.import_id)
                                     for alias in current.aliases) != selection.aliases):
                        raise HTTPException(404, "current visible evidence is unavailable")
                    return stored_snapshot_id, request_id, item_order, snapshot
                for alias_request, alias_order, alias_import in selection.aliases:
                    alias_meta = repository.get_request(principal.tenant_id, alias_request)
                    alias_item = next((r for r in alias_meta["items"] if r["item_order"] == alias_order), None) if alias_meta else None
                    if (alias_item is None or str(alias_item.get("import_id")) != str(alias_import)
                            or alias_item.get("item_status") != "accepted"):
                        raise HTTPException(404, "current visible evidence is unavailable")
                    alias_synthetic = (application.is_authorized_native_source(rights_bytes, alias_item)
                                       or native_span_source_allowed(rights_bytes, "query", alias_item.get("source_sha256"), source_locator=alias_item.get("source_locator")))
                    if not alias_synthetic and not current_owner_local_operation_allowed(
                            owner_provider, tenant_id=principal.tenant_id, source_id=alias_item.get("source_id"),
                            source_sha256=alias_item.get("source_sha256"), operation="read", request_id=alias_request,
                            source_locator=alias_item.get("source_locator")):
                        raise HTTPException(404, "current visible evidence is unavailable")
                return stored_snapshot_id, request_id, item_order, snapshot
            if not synthetic_allowed and not current_owner_local_operation_allowed(
                owner_provider, tenant_id=principal.tenant_id, source_id=source_id,
                source_sha256=source_sha256, operation="read", request_id=request_id,
                source_locator=stored.get("request_provenance", {}).get("source_locator"),
            ):
                raise HTTPException(404, "current visible evidence is unavailable")
            evidence_by_slot = snapshot_cells_evidence(
                repository, principal.tenant_id, stored_snapshot_id, request_id, item_order,
                tuple(cell.slot_id for cell in snapshot.cell_states),
            )
            for cell in snapshot.cell_states:
                evidence = evidence_by_slot.get(cell.slot_id)
                if (not evidence or (cell.evidence_ids and
                        tuple(sorted(item["evidence_id"] for item in evidence)) != cell.evidence_ids)):
                    raise HTTPException(404, "current visible evidence is unavailable")
            return stored_snapshot_id, request_id, item_order, snapshot
        # The current approved dataset must never expose a historical fixture
        # snapshot, even if a prior version was persisted for that source.
        if stored.get("request_provenance", {}).get("source_sha256") == application.E92_SOURCE_SHA256:
            raise HTTPException(404, "current approved projection is unavailable")
        # A snapshot may cover every alias in the active selection, not only
        # the visible conversation. Recheck each native alias and every cell's
        # included spans against the current rights-bound index before exposing
        # any aggregate state.
        for alias_request_id, alias_item_order, alias_import_id in selection.aliases:
            alias_meta = repository.get_request(principal.tenant_id, alias_request_id)
            alias_item = next((row for row in alias_meta["items"]
                               if row["item_order"] == alias_item_order), None) \
                if alias_meta is not None else None
            if (alias_meta is None or alias_item is None
                    or str(alias_item.get("import_id")) != str(alias_import_id)):
                raise HTTPException(404, "current visible selection is unavailable")
            alias_source_id = alias_item.get("source_id")
            if not isinstance(alias_source_id, str) or not alias_source_id.startswith("chatgpt-native:"):
                continue
            alias_revision, alias_sha256 = alias_item.get("source_revision"), alias_item.get("source_sha256")
            alias_locator = alias_item.get("source_locator")
            if (not isinstance(alias_revision, str) or not isinstance(alias_sha256, str)
                    or not isinstance(alias_locator, str)):
                raise HTTPException(404, "current visible evidence is unavailable")
            alias_synthetic_allowed = (
                application.is_authorized_native_source(
                    rights_bytes, {"source_sha256": alias_sha256, "source_locator": alias_locator},
                ) or native_span_source_allowed(rights_bytes, "query", alias_sha256, source_locator=alias_locator)
            )
            if not alias_synthetic_allowed and not current_owner_local_operation_allowed(
                owner_provider, tenant_id=principal.tenant_id, source_id=alias_source_id,
                source_sha256=alias_sha256, operation="read", request_id=alias_request_id,
                source_locator=alias_locator,
            ):
                raise HTTPException(404, "current visible evidence is unavailable")
            alias_stored = repository.get_request_import(
                principal.tenant_id, alias_request_id, alias_item_order,
            )
            if (alias_stored is None
                    or str(alias_stored["import"]["import_id"]) != str(alias_import_id)
                    or alias_stored.get("request_provenance", {}).get("source_sha256") != alias_sha256
                    or alias_stored.get("request_provenance", {}).get("source_locator") != alias_locator):
                raise HTTPException(404, "current visible selection is unavailable")
            if not alias_synthetic_allowed and not current_owner_local_operation_allowed(
                owner_provider, tenant_id=principal.tenant_id, source_id=alias_source_id,
                source_sha256=alias_sha256, operation="read", request_id=alias_request_id,
                source_locator=alias_locator,
            ):
                raise HTTPException(404, "current visible evidence is unavailable")
            if repository.search_music_preference_evidence(
                principal.tenant_id,
                alias_request_id,
                alias_item_order,
                source_id=alias_source_id,
                source_revision=alias_revision,
                source_sha256=alias_sha256,
                embedding_version=demo_embedding_version,
                owner_local_rights_provider=owner_provider,
            ) is None:
                raise HTTPException(404, "current visible evidence is unavailable")
            cell_evidence_by_slot = snapshot_cells_evidence(
                repository, principal.tenant_id, stored_snapshot_id, alias_request_id,
                alias_item_order, tuple(cell.slot_id for cell in snapshot.cell_states),
            )
            for cell in snapshot.cell_states:
                cell_evidence = cell_evidence_by_slot.get(cell.slot_id)
                indexed = repository.search_music_preference_evidence(
                    principal.tenant_id,
                    alias_request_id,
                    alias_item_order,
                    source_id=alias_source_id,
                    source_revision=alias_revision,
                    source_sha256=alias_sha256,
                    slot_id=cell.slot_id,
                    embedding_version=demo_embedding_version,
                    start_utc=snapshot.start_utc,
                    end_utc=snapshot.end_utc,
                    owner_local_rights_provider=owner_provider,
                )
                if cell_evidence is None or indexed is None:
                    raise HTTPException(404, "current visible evidence is unavailable")
                indexed_ids = {span["evidence_id"] for span in indexed.evidence}
                cell_ids = {span["evidence_id"] for span in cell_evidence}
                if indexed_ids != cell_ids:
                    raise HTTPException(404, "current visible evidence is unavailable")
        return stored_snapshot_id, request_id, item_order, snapshot

    def verified_snapshot_events(
        principal: Principal,
        repository: PostgresRepository,
        stored_snapshot_id: str,
        request_id: str,
        item_order: int,
        snapshot: Snapshot,
        selection_generation: int,
    ) -> tuple[dict[str, object], ...]:
        whole_snapshot = snapshot.crosswalk_version in {
            SEMANTIC_CROSSWALK_VERSION, *SIMILARITY_CROSSWALK_VERSIONS,
        }
        observed: dict[tuple[str, str], dict[str, object]] = {}
        evidence_by_slot = snapshot_cells_evidence(
            repository, principal.tenant_id, stored_snapshot_id, request_id, item_order,
            tuple(cell.slot_id for cell in snapshot.cell_states),
            **({"all_selected": True} if whole_snapshot else {}),
        )
        targets_by_alias: dict[tuple[str, int], list[tuple[SnapshotLineageTarget, object, dict[str, object]]]] = {}
        for cell in snapshot.cell_states:
            evidence = evidence_by_slot.get(cell.slot_id)
            if evidence is None or (not evidence and snapshot.status != "no_data"):
                raise HTTPException(404, "current Moonphase lineage is unavailable")
            if (cell.evidence_ids and
                    tuple(sorted(item["evidence_id"] for item in evidence)) != cell.evidence_ids):
                raise HTTPException(404, "current Moonphase lineage is unavailable")
            for item in evidence:
                alias = (item.get("request_id", request_id), item.get("item_order", item_order))
                targets_by_alias.setdefault(alias, []).append((SnapshotLineageTarget(
                    cell.slot_id, item["evidence_id"], item.get("observation_id"),
                ), cell, item))
        checked_lineages: list[tuple[object, dict[str, object], dict[str, object] | None]] = []
        if whole_snapshot and targets_by_alias:
            # A whole snapshot must share one selection/rights fence, rather than
            # relocking every selected source for each individual alias.
            batch = [(request, order, target, cell, item)
                     for (request, order), entries in targets_by_alias.items()
                     for target, cell, item in entries]
            read_all = getattr(repository, "get_snapshot_cell_lineages_for_aliases", None)
            if not callable(read_all):
                raise HTTPException(404, "current Moonphase lineage is unavailable")
            lineages = read_all(principal.tenant_id, stored_snapshot_id,
                                tuple((request, order, target) for request, order, target, _, _ in batch))
            if len(lineages) != len(batch):
                raise HTTPException(404, "current Moonphase lineage is unavailable")
            checked_lineages.extend((cell, item, lineage) for (_, _, _, cell, item), lineage in zip(batch, lineages))
        else:
            for (alias_request_id, alias_item_order), entries in targets_by_alias.items():
                lineages = snapshot_cell_lineages(
                    repository, principal.tenant_id, stored_snapshot_id, alias_request_id, alias_item_order,
                    tuple(target for target, _, _ in entries),
                )
                if len(lineages) != len(entries):
                    raise HTTPException(404, "current Moonphase lineage is unavailable")
                checked_lineages.extend(
                    (cell, item, lineage)
                    for (_, cell, item), lineage in zip(entries, lineages)
                )
        for cell, item, lineage in checked_lineages:
            if not isinstance(lineage, dict):
                raise HTTPException(404, "current Moonphase lineage is unavailable")
            message, pdm, versions = (
                lineage.get("message"), lineage.get("pdm"), lineage.get("snapshot"),
            )
            if (not isinstance(message, dict) or not isinstance(pdm, dict)
                    or not isinstance(versions, dict)
                    or versions.get("active_selection_generation") != selection_generation
                    or versions.get("snapshot_id") != snapshot.snapshot_id
                    or versions.get("map_version") != snapshot.map_version
                    or versions.get("crosswalk_version") != snapshot.crosswalk_version
                    or versions.get("geometry_version") != snapshot.geometry_version
                    or pdm.get("observation_id") != item.get("observation_id")
                    or message.get("source_time_state") != pdm.get("observation_time_state")
                    or message.get("source_time_utc") != pdm.get("observation_time_utc")):
                raise HTTPException(404, "current Moonphase lineage is unavailable")
            event = {
                "slot_id": cell.slot_id,
                "observation_id": item["observation_id"],
                "evidence_id": item["evidence_id"],
                "source_time_state": pdm.get("observation_time_state"),
                "source_time_utc": pdm.get("observation_time_utc"),
                "membership_weight": pdm.get("membership_weight"),
                "cosine_similarity": pdm.get("cosine_similarity"),
            }
            key = (cell.slot_id, item["observation_id"])
            prior = observed.get(key)
            if prior is not None and prior != event:
                raise HTTPException(404, "current Moonphase lineage is unavailable")
            observed[key] = event
        return tuple(observed.values())

    @app.get("/v1/moonphase/current", response_model=VisibleExpressionCurrentResponse)
    def read_visible_moonphase_current(
        conversation_choice: int = Query(ge=1),
        selection_generation: int = Query(ge=1),
        start_utc: datetime | None = Query(default=None),
        end_utc: datetime | None = Query(default=None),
        principal: Principal = Depends(current_principal),
        repository: PostgresRepository = Depends(_repository),
    ) -> VisibleExpressionCurrentResponse:
        stored_snapshot_id, request_id, item_order, snapshot = resolve_visible_moonphase_snapshot(
            principal, repository, conversation_choice, selection_generation, start_utc, end_utc,
        )
        expression = None
        if (snapshot.map_version == APPROVED_MAP_VERSION
                and snapshot.geometry_version == APPROVED_GEOMETRY_VERSION
                and snapshot.crosswalk_version == MULTILINGUAL_SIMILARITY_CROSSWALK_VERSION):
            events = verified_snapshot_events(
                principal, repository, stored_snapshot_id, request_id, item_order,
                snapshot, selection_generation,
            )
            try:
                result = build_expression_current(snapshot, events)
            except (TypeError, ValueError):
                raise HTTPException(404, "current expression is unavailable") from None
            expression = ExpressionCurrentResponse(
                layout_version=result.layout_version,
                current=tuple(ExpressionCellResponse(
                    meaning_id=cell.meaning_id, active_count=cell.active_count,
                    brightness=cell.brightness, evidence_count=cell.evidence_count,
                ) for cell in result.current),
                unknown_time_evidence_count=result.unknown_time_evidence_count,
            )
        profile_states = (
            ordered_profiles(snapshot)
            if (snapshot.map_version == APPROVED_MAP_VERSION
                and snapshot.geometry_version == APPROVED_GEOMETRY_VERSION)
            else ()
        )
        return VisibleExpressionCurrentResponse(
            selection_generation=selection_generation,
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
            cell_states=tuple(CellSummary(
                slot_id=cell.slot_id,
                coordinates=cell.coordinates,
                frequency=cell.frequency,
                brightness=cell.brightness,
                observation_count=cell.observation_count,
            ) for cell in snapshot.cell_states),
            profiles=tuple(VisibleEgoProfile(
                axis_id=state.profile.axis_id,
                name=state.profile.name,
                animal=state.profile.animal,
                perspective=state.profile.perspective,
                tone=state.profile.tone,
                expansion_topic=state.profile.expansion_topic,
                active=state.active,
                status="observed" if state.active else "unobserved",
                active_cell_count=state.active_cell_count,
                observation_count=state.observation_count,
                cell_states=tuple(CellSummary(
                    slot_id=cell.slot_id,
                    coordinates=cell.coordinates,
                    frequency=cell.frequency,
                    brightness=cell.brightness,
                    observation_count=cell.observation_count,
                ) for cell in snapshot.cell_states
                    if cell.slot_id.split("/")[1] == state.profile.axis_id),
            ) for state in profile_states),
            expression=expression,
        )

    @app.get("/v1/moonphase/journey", response_model=MoonphaseJourneyResponse)
    def read_visible_moonphase_journey(
        conversation_choice: int = Query(ge=1),
        selection_generation: int = Query(ge=1),
        principal: Principal = Depends(current_principal),
        repository: PostgresRepository = Depends(_repository),
    ) -> MoonphaseJourneyResponse:
        stored_snapshot_id, request_id, item_order, snapshot = resolve_visible_moonphase_snapshot(
            principal, repository, conversation_choice, selection_generation, None, None,
        )
        observed = verified_snapshot_events(
            principal, repository, stored_snapshot_id, request_id, item_order,
            snapshot, selection_generation,
        )
        try:
            timeline = build_journey_timeline(snapshot, observed)
            expression_result = (
                build_expression_journey(snapshot, observed)
                if (snapshot.map_version == APPROVED_MAP_VERSION
                    and snapshot.geometry_version == APPROVED_GEOMETRY_VERSION
                    and snapshot.crosswalk_version == MULTILINGUAL_SIMILARITY_CROSSWALK_VERSION)
                else None
            )
        except (TypeError, ValueError):
            raise HTTPException(404, "current Moonphase journey is unavailable") from None
        has_frames = bool(timeline.frames)
        return MoonphaseJourneyResponse(
            status="ready" if has_frames else "no_data",
            selection_generation=selection_generation,
            start_utc=snapshot.start_utc,
            end_utc=snapshot.end_utc,
            unknown_time_observation_count=max(
                snapshot.unknown_time_observation_count, timeline.unknown_time_count,
            ),
            frames=tuple(JourneyFrameResponse(
                source_time_utc=frame.source_time_utc,
                active_cell_count=frame.active_cell_count,
                cells=tuple(JourneyCellValue(slot_id=slot_id, brightness=brightness)
                            for slot_id, brightness in frame.cell_values),
            ) for frame in timeline.frames),
            expression=(ExpressionJourneyResponse(
                layout_version=read_expression_layout().version,
                frames=tuple(ExpressionJourneyFrameResponse(
                    source_time_utc=frame.source_time_utc,
                    current=tuple(ExpressionCellResponse(
                        meaning_id=cell.meaning_id, active_count=cell.active_count,
                        brightness=cell.brightness, evidence_count=cell.evidence_count,
                    ) for cell in frame.current),
                    final=frame.final,
                ) for frame in expression_result.frames),
                unknown_time_evidence_count=expression_result.unknown_time_evidence_count,
            ) if expression_result is not None else None),
        )

    @app.get(
        "/v1/moonphase/current/directional",
        response_model=CurrentDirectionalSparseResponse,
    )
    def read_current_directional(
        conversation_choice: int = Query(ge=1),
        selection_generation: int = Query(ge=1),
        start_utc: datetime = Query(),
        end_utc: datetime = Query(),
        principal: Principal = Depends(current_principal),
        repository: PostgresRepository = Depends(_repository),
    ) -> CurrentDirectionalSparseResponse:
        if not principal.visible_browser_session:
            raise HTTPException(403, "authorized browser selection required")
        if (start_utc.utcoffset() is None or end_utc.utcoffset() is None
                or end_utc <= start_utc):
            raise HTTPException(422, "invalid UTC period")
        selection = repository.get_active_import_selection(principal.tenant_id)
        if (selection is None or selection.generation != selection_generation
                or conversation_choice > len(selection.aliases)):
            raise HTTPException(404, "current directional selection is unavailable")
        request_id, item_order, selected_import_id = selection.aliases[conversation_choice - 1]
        stored = authorized_current_item(
            principal, repository, request_id, item_order, str(selected_import_id),
        )
        source_sha256 = stored.get("request_provenance", {}).get("source_sha256")
        evidence = repository.get_request_evidence(
            principal.tenant_id, request_id, item_order,
        )
        if (not isinstance(source_sha256, str) or evidence is None
                or any(not isinstance(row.get("evidence_id"), str) for row in evidence)):
            raise HTTPException(404, "current directional input is unavailable")
        evidence_ids = tuple(sorted(row["evidence_id"] for row in evidence))
        if len(evidence_ids) != len(set(evidence_ids)):
            raise HTTPException(404, "current directional input is unavailable")
        cache = getattr(app.state, "directional_sparse_cache", None)
        if cache is None:
            cache = directional_sparse_cache()
        if cache is None:
            raise HTTPException(503, "directional cache is unavailable")
        try:
            result = read_current_directional_sparse(
                cache,
                tenant_id=principal.tenant_id,
                request_id=request_id,
                item_order=item_order,
                selection_generation=selection.generation,
                source_sha256=source_sha256,
                evidence_ids=evidence_ids,
                map_version=APPROVED_MAP_VERSION,
                start_utc=start_utc,
                end_utc=end_utc,
            )
        except (DirectionalCacheConflict, ValueError) as exc:
            raise HTTPException(404, "current directional result is unavailable") from exc
        except SQLAlchemyError as exc:
            raise HTTPException(503, "directional cache is unavailable") from exc
        if result is None:
            raise HTTPException(404, "current directional result is unavailable")
        return CurrentDirectionalSparseResponse(
            status=result.status,
            selection_generation=result.selection_generation,
            start_utc=result.start_utc,
            end_utc=result.end_utc,
            map_version=result.map_version,
            model_revision=result.model_revision,
            embedding_version=result.embedding_version,
            address_version=result.address_version,
            layout_version=result.layout_version,
            formula_version=result.formula_version,
            lights=tuple(CurrentDirectionalLightResponse(
                address_id=light.address_id,
                display_brightness=light.display_brightness,
            ) for light in result.lights),
        )

    @app.get(
        "/v1/moonphase/current/animals/{axis_id}/detail",
        response_model=AnimalObservationDetailResponse,
    )
    def read_animal_observation_detail(
        request: Request,
        axis_id: str = Path(min_length=1, max_length=64, pattern=r"^[a-z0-9_]+$"),
        conversation_choice: int = Query(ge=1),
        selection_generation: int = Query(ge=1),
        start_utc: datetime | None = Query(default=None),
        end_utc: datetime | None = Query(default=None),
        principal: Principal = Depends(current_principal),
        repository: PostgresRepository = Depends(_repository),
    ) -> AnimalObservationDetailResponse:
        if axis_id not in {profile.axis_id for profile in EGO_PROFILES}:
            raise HTTPException(404, "current animal detail is unavailable")
        try:
            stored_snapshot_id, request_id, item_order, snapshot = resolve_visible_moonphase_snapshot(
                principal, repository, conversation_choice, selection_generation, start_utc, end_utc,
            )
        except HTTPException as error:
            if error.status_code in {401, 403, 404}:
                detail_service.invalidate_tenant(principal.tenant_id)
            raise
        if (snapshot.map_version != APPROVED_MAP_VERSION
                or snapshot.geometry_version != APPROVED_GEOMETRY_VERSION):
            raise HTTPException(404, "current animal detail is unavailable")
        profile = next((item for item in ordered_profiles(snapshot)
                        if item.profile.axis_id == axis_id), None)
        if profile is None:
            raise HTTPException(404, "current animal detail is unavailable")

        cells = tuple(cell for cell in snapshot.cell_states
                      if cell.slot_id.split("/")[1] == axis_id)
        whole_snapshot = snapshot.crosswalk_version in {
            SEMANTIC_CROSSWALK_VERSION, *SIMILARITY_CROSSWALK_VERSIONS,
        }
        spans: dict[str, DetailEvidence] = {}
        evidence_slots: dict[str, str] = {}
        representatives: list[tuple[str, str]] = []
        representative_ids: set[str] = set()
        for cell in sorted(cells, key=lambda c: (-c.brightness, -c.observation_count, c.slot_id)):
            # The current snapshot already verifies all source grants. Exact
            # slices are needed only for the bounded representative citations.
            if whole_snapshot and set(cell.evidence_ids) <= representative_ids:
                continue
            try:
                current = repository.get_snapshot_cell_evidence(
                    principal.tenant_id, stored_snapshot_id, request_id, item_order, cell.slot_id,
                    **({"all_selected": True} if whole_snapshot else {}),
                )
            except ValueError as error:
                raise HTTPException(404, "current animal evidence is unavailable") from error
            if current is None:
                raise HTTPException(404, "current animal evidence is unavailable")
            if whole_snapshot and tuple(sorted(row["evidence_id"] for row in current)) != cell.evidence_ids:
                raise HTTPException(404, "current animal evidence is unavailable")
            for row in current:
                try:
                    item = DetailEvidence(
                        evidence_id=row["evidence_id"],
                        source_role=row["source_role"],
                        exact_text=row["exact_text"],
                        text_sha256=row["text_sha256"],
                    )
                except (KeyError, TypeError) as error:
                    raise HTTPException(404, "current animal evidence is unavailable") from error
                existing = spans.get(item.evidence_id)
                if existing is not None and existing != item:
                    raise HTTPException(404, "current animal evidence is unavailable")
                spans[item.evidence_id] = item
                evidence_slots.setdefault(item.evidence_id, cell.slot_id)
            representative_id = next((eid for eid in sorted(cell.evidence_ids)
                                      if eid in spans and eid not in representative_ids), None)
            if representative_id is not None and len(representatives) < 5:
                representatives.append((cell.slot_id, representative_id))
                representative_ids.add(representative_id)
                evidence_slots[representative_id] = cell.slot_id
                if len(representatives) == 5:
                    break

        uncertainty = (
            "includes_unknown_time" if snapshot.unknown_time_observation_count
            else "bounded_period"
        )
        fallback_summary = (
            f"{profile.profile.animal}: {profile.observation_count} current observations "
            f"across {profile.active_cell_count} active cells."
        )
        result = detail_service.detail(
            tenant_id=principal.tenant_id,
            selection_generation=selection_generation,
            snapshot_id=snapshot.snapshot_id,
            axis_id=axis_id,
            animal=profile.profile.animal,
            perspective=profile.profile.perspective,
            expansion_topic=profile.profile.expansion_topic,
            start_utc=snapshot.start_utc.isoformat(),
            end_utc=snapshot.end_utc.isoformat(),
            uncertainty=uncertainty,
            evidence=(tuple(spans[eid] for _, eid in representatives) + tuple(
                spans[eid] for eid in sorted(spans) if eid not in representative_ids))[:5],
            fallback_summary=fallback_summary,
            generator=getattr(app.state, "animal_detail_generator", None),
        )

        try:
            if principal.pilot_user_session:
                current_pilot = current_pilot_principal(request)
                if current_pilot.tenant_id != principal.tenant_id or current_pilot.role != "user":
                    raise HTTPException(403, "pilot user session required")
            current_snapshot_id, _, _, current_snapshot = resolve_visible_moonphase_snapshot(
                principal, repository, conversation_choice, selection_generation, start_utc, end_utc,
            )
            if current_snapshot_id != stored_snapshot_id or current_snapshot.snapshot_id != snapshot.snapshot_id:
                raise HTTPException(404, "current animal detail is unavailable")
            current_cells = {cell.slot_id: cell for cell in current_snapshot.cell_states
                             if cell.slot_id.split("/")[1] == axis_id}
            readback = {}
            for evidence_id in result.evidence_ids:
                slot_id = evidence_slots.get(evidence_id)
                cell = current_cells.get(slot_id)
                if cell is None:
                    raise HTTPException(404, "current animal evidence is unavailable")
                if slot_id not in readback:
                    current = repository.get_snapshot_cell_evidence(
                        principal.tenant_id, current_snapshot_id, request_id, item_order, slot_id,
                        **({"all_selected": True} if whole_snapshot else {}),
                    )
                    if current is None or (whole_snapshot and tuple(sorted(row["evidence_id"] for row in current)) != cell.evidence_ids):
                        raise HTTPException(404, "current animal evidence is unavailable")
                    readback[slot_id] = {row["evidence_id"]: row for row in current}
                row = readback[slot_id].get(evidence_id)
                original = spans.get(evidence_id)
                if (row is None or original is None or row.get("source_role") != "user"
                        or row.get("text_sha256") != original.text_sha256 or row.get("exact_text") != original.exact_text):
                    raise HTTPException(404, "current animal evidence is unavailable")
        except (HTTPException, ValueError, KeyError, TypeError) as error:
            # A deletion/revocation concurrent with generation must not leave the
            # stale in-memory result for that account. Other tenants are untouched.
            detail_service.invalidate_tenant(principal.tenant_id)
            if isinstance(error, HTTPException):
                raise
            raise HTTPException(404, "current animal evidence is unavailable") from error
        claims = result.claims
        if result.status == "fallback":
            # Explain observed meaning links without asserting a generated interpretation
            # or returning raw conversation text. Existing current-rights checks above
            # cover every cited ID before any response is emitted.
            labels = approved_meaning_labels()
            claims = tuple(GeneratedDetailClaim(
                f"Observed meaning: {labels[slot_id]}", (evidence_id,),
            ) for slot_id, evidence_id in representatives
                if slot_id in labels and evidence_id in result.evidence_ids)
        return AnimalObservationDetailResponse(
            status=result.status,
            axis_id=axis_id,
            animal=profile.profile.animal,
            summary=result.summary,
            claims=tuple(AnimalDetailClaim(
                text=claim.text,
                evidence=tuple(AnimalDetailEvidenceRef(evidence_id=evidence_id, source_role="user")
                               for evidence_id in claim.evidence_ids),
            ) for claim in claims),
            period=AnimalDetailPeriod(start_utc=snapshot.start_utc, end_utc=snapshot.end_utc),
            uncertainty=uncertainty,
            evidence=tuple(AnimalDetailEvidenceRef(evidence_id=evidence_id, source_role="user")
                           for evidence_id in result.evidence_ids),
        )

    @app.get("/v1/moonphase/geometry", response_model=VisibleMoonphaseGeometryResponse)
    def read_approved_moonphase_geometry(
        principal: Principal = Depends(current_principal),
    ) -> VisibleMoonphaseGeometryResponse:
        if not principal.visible_browser_session:
            raise HTTPException(403, "authorized browser selection required")
        geometry = approved_geometry()
        return VisibleMoonphaseGeometryResponse(
            status="approved",
            map_version=geometry.source_map_version,
            geometry_version=geometry.geometry_version,
            table_sha256=geometry.table_sha256,
            slots=tuple({
                "slot_id": slot.production_id,
                "axis_id": slot.axis_id,
                "region_number": slot.region_number,
                "slot_number": slot.slot_number,
                "coordinates": slot.coordinates,
            } for slot in geometry.slots),
        )

    @app.get(
        "/v1/moonphase/directional-geometry",
        response_model=VisibleDirectionalGeometryResponse,
    )
    def read_approved_directional_geometry(
        request: Request,
        response: Response,
        principal: Principal = Depends(current_principal),
    ) -> VisibleDirectionalGeometryResponse | Response:
        if not principal.visible_browser_session:
            raise HTTPException(403, "authorized browser selection required")
        bundle = approved_directional_geometry_response()
        etag = '"' + hashlib.sha256((
            f"{bundle.geometry_version}\0{bundle.map_version}\0{bundle.table_sha256}\0"
            f"{bundle.address_version}\0{bundle.layout_version}\0{bundle.positions_sha256}"
        ).encode("ascii")).hexdigest() + '"'
        headers = {"Cache-Control": "private, max-age=0, must-revalidate", "ETag": etag}
        if request.headers.get("if-none-match") == etag:
            return Response(status_code=304, headers=headers)
        response.headers.update(headers)
        return bundle

    @app.get(
        "/v1/moonphase/current/cells/{slot_id:path}",
        response_model=VisibleMoonphaseCellEvidenceResponse,
    )
    def read_visible_moonphase_cell(
        slot_id: str = Path(min_length=1, max_length=200),
        conversation_choice: int = Query(ge=1),
        selection_generation: int = Query(ge=1),
        start_utc: datetime | None = Query(default=None),
        end_utc: datetime | None = Query(default=None),
        principal: Principal = Depends(current_principal),
        repository: PostgresRepository = Depends(_repository),
    ) -> VisibleMoonphaseCellEvidenceResponse:
        stored_snapshot_id, request_id, item_order, snapshot = resolve_visible_moonphase_snapshot(
            principal, repository, conversation_choice, selection_generation, start_utc, end_utc,
        )
        whole_snapshot = snapshot.crosswalk_version in {SEMANTIC_CROSSWALK_VERSION, *SIMILARITY_CROSSWALK_VERSIONS}
        evidence = repository.get_snapshot_cell_evidence(
            principal.tenant_id, stored_snapshot_id, request_id, item_order, slot_id,
            **({"all_selected": True} if whole_snapshot else {}),
        )
        if whole_snapshot and evidence is not None:
            cell = next((c for c in snapshot.cell_states if c.slot_id == slot_id), None)
            if cell is not None and tuple(sorted(item["evidence_id"] for item in evidence)) != cell.evidence_ids:
                raise HTTPException(404, "current Moonphase cell is unavailable")
        if evidence is None:
            raise HTTPException(404, "current Moonphase cell is unavailable")
        if not evidence:
            return VisibleMoonphaseCellEvidenceResponse(
                status="unobserved", reason=None, evidence=(),
            )
        lineages = [repository.get_snapshot_cell_lineage(
            principal.tenant_id, stored_snapshot_id, item.get("request_id", request_id), item.get("item_order", item_order),
            slot_id, item["evidence_id"],
        ) for item in evidence]
        if any(lineage is None for lineage in lineages):
            raise HTTPException(404, "current Moonphase cell is unavailable")
        reasons = {lineage["pdm"]["membership_reason"] for lineage in lineages if lineage is not None}
        if len(reasons) != 1:
            raise HTTPException(404, "current Moonphase cell is unavailable")
        spans = tuple(VisibleMoonphaseEvidenceSpan(
            source_role=item["source_role"],
            start_offset=item["start_offset"],
            end_offset=item["end_offset"],
            text_sha256=item["text_sha256"],
            exact_text=item["exact_text"],
        ) for item in evidence)
        return VisibleMoonphaseCellEvidenceResponse(
            status="observed", reason=next(iter(reasons)), evidence=spans,
        )

    @app.get(
        "/v1/snapshots/{stored_snapshot_id}",
        response_model=SnapshotSummary,
    )
    def read_snapshot(
        stored_snapshot_id: str = Path(min_length=1, max_length=160),
        request_id: str = Query(min_length=1, max_length=256),
        item_order: int = Query(ge=0),
        principal: Principal = Depends(current_principal),
        repository: PostgresRepository = Depends(_repository),
    ) -> SnapshotSummary:
        authorized_current_item(principal, repository, request_id, item_order)
        snapshot = repository.get_moonphase_snapshot(
            principal.tenant_id, stored_snapshot_id, request_id, item_order
        )
        if snapshot is None:
            raise HTTPException(404, "snapshot not found")
        return _snapshot_summary(stored_snapshot_id, snapshot)

    @app.post(
        "/v1/snapshots/project",
        response_model=SnapshotProjectResponse,
    )
    def project_snapshot(
        payload: SnapshotProjectRequest,
        principal: Principal = Depends(current_principal),
        repository: PostgresRepository = Depends(_repository),
    ) -> SnapshotProjectResponse:
        rights_bytes = getattr(app.state, "synthetic_rights_manifest", None)
        embedding = getattr(app.state, "qwen_embedder", None)
        owner_rights_provider = owner_local_grant_provider(
            getattr(app.state, "owner_local_rights_config", None),
        )
        if (rights_bytes is None and owner_rights_provider is None) or embedding is None:
            raise HTTPException(503, "approved native projection is not configured")
        if payload.end_date < payload.start_date:
            raise HTTPException(422, "invalid local date range or IANA timezone")
        try:
            start_utc, end_utc = utc_bounds_for_local_dates(
                payload.start_date, payload.end_date, payload.timezone_name,
            )
            result = application.project_selected_native(
                repository,
                tenant_id=principal.tenant_id,
                conversation_choice=payload.conversation_choice,
                selection_generation=payload.selection_generation,
                start_utc=start_utc,
                end_utc=end_utc,
                timezone_name=payload.timezone_name,
                embedding=embedding,
                meaning_vector_engine=engine,
                rights_manifest_bytes=rights_bytes,
                owner_local_rights_provider=owner_rights_provider,
            )
        except LookupError as error:
            raise HTTPException(404, "approved current selection is unavailable") from error
        except ValueError as error:
            raise HTTPException(422, "invalid local date range or IANA timezone") from error
        return SnapshotProjectResponse(
            stored_snapshot_id=result.stored_snapshot_id,
            replayed=result.replayed,
            summary=_snapshot_summary(result.stored_snapshot_id, result.snapshot),
        )

    @app.get(
        "/v1/snapshots/{stored_snapshot_id}/cells/{slot_id}/evidence",
        response_model=CellEvidenceResponse,
    )
    def read_cell_evidence(
        stored_snapshot_id: str = Path(min_length=1, max_length=160),
        slot_id: str = Path(min_length=1, max_length=200),
        request_id: str = Query(min_length=1, max_length=256),
        item_order: int = Query(ge=0),
        principal: Principal = Depends(current_principal),
        repository: PostgresRepository = Depends(_repository),
    ) -> CellEvidenceResponse:
        authorized_current_item(principal, repository, request_id, item_order)
        evidence = repository.get_snapshot_cell_evidence(
            principal.tenant_id,
            stored_snapshot_id,
            request_id,
            item_order,
            slot_id,
        )
        if evidence is None:
            raise HTTPException(404, "snapshot cell not found")
        return CellEvidenceResponse(
            status="observed" if evidence else "unobserved",
            evidence=tuple(EvidenceSpanResponse(**item) for item in evidence),
        )

    @app.get(
        "/v1/snapshots/{stored_snapshot_id}/cells/{slot_id}/lineage",
        response_model=SnapshotCellLineageResponse,
    )
    def read_cell_lineage(
        stored_snapshot_id: str = Path(min_length=1, max_length=160),
        slot_id: str = Path(min_length=1, max_length=200),
        request_id: str = Query(min_length=1, max_length=256),
        item_order: int = Query(ge=0),
        evidence_id: str = Query(min_length=1, max_length=200),
        principal: Principal = Depends(current_principal),
        repository: PostgresRepository = Depends(_repository),
    ) -> SnapshotCellLineageResponse:
        authorized_current_item(principal, repository, request_id, item_order)
        lineage = repository.get_snapshot_cell_lineage(
            principal.tenant_id,
            stored_snapshot_id,
            request_id,
            item_order,
            slot_id,
            evidence_id,
        )
        if lineage is None:
            raise HTTPException(404, "snapshot cell lineage not found")
        return SnapshotCellLineageResponse(**lineage)
