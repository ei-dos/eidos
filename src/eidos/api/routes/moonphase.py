"""Moonphase projection, current snapshots and source evidence."""
from __future__ import annotations

import base64
import hashlib
from datetime import datetime
from functools import lru_cache

from fastapi import Depends, FastAPI, HTTPException, Path, Query, Request, Response
from sqlalchemy import Engine
from sqlalchemy.exc import SQLAlchemyError

from eidos import application
from eidos.application.animal_observation_detail import (
    AnimalObservationDetailService,
    DetailEvidence,
    GeneratedDetailClaim,
)
from eidos.application.owner_local_rights import owner_local_grant_provider
from eidos.api.auth import Principal, current_pilot_principal, current_principal
from eidos.api.dependencies import _cell_summary, _repository, _snapshot_summary
from eidos.api.models import SnapshotProjectRequest, SnapshotProjectResponse
from eidos.api.moonphase_readback import MoonphaseReadback
from eidos.api.schemas import (
    CellEvidenceResponse,
    ExpressionCellResponse,
    ExpressionCurrentResponse,
    ExpressionJourneyFrameResponse,
    ExpressionJourneyResponse,
    JourneyCellValue,
    JourneyFrameResponse,
    MoonphaseJourneyResponse,
    VisibleExpressionCurrentResponse,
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
)
from eidos.application.directional_runtime import read_current_directional_sparse
from eidos.application.journey_timeline import build_journey_timeline
from eidos.application.expression_current import (
    ExpressionCell,
    build_expression_current,
    build_expression_journey,
)
from eidos.moonphase.geometry import (
    APPROVED_GEOMETRY_VERSION,
    load_approved_geometry,
)
from eidos.moonphase.directional import pack_approved_directions
from eidos.moonphase.profiles import EGO_PROFILES, ordered_profiles
from eidos.paths import ONTOLOGY_CATALOG_ROOT
from eidos.pdm.catalog_matching import (
    MULTILINGUAL_SIMILARITY_CROSSWALK_VERSION,
    SEMANTIC_AGGREGATE_CROSSWALK_VERSIONS,
)
from eidos.pdm.meaning_catalog import APPROVED_MAP_VERSION, load_approved_catalog
from eidos.moonphase import utc_bounds_for_local_dates
from eidos.storage import PostgresRepository
from eidos.storage.directional_cache import DirectionalCacheConflict, DirectionalSparseCache


def _expression_cells(cells: tuple[ExpressionCell, ...]) -> tuple[ExpressionCellResponse, ...]:
    return tuple(ExpressionCellResponse(
        meaning_id=cell.meaning_id,
        active_count=cell.active_count,
        brightness=cell.brightness,
        evidence_count=cell.evidence_count,
    ) for cell in cells)


def register_moonphase_routes(app: FastAPI, engine: Engine, demo_embedding_version: str) -> None:
    readback = MoonphaseReadback(app, demo_embedding_version)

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

    @app.get("/v1/moonphase/current", response_model=VisibleExpressionCurrentResponse)
    def read_visible_moonphase_current(
        conversation_choice: int = Query(ge=1),
        selection_generation: int = Query(ge=1),
        start_utc: datetime | None = Query(default=None),
        end_utc: datetime | None = Query(default=None),
        principal: Principal = Depends(current_principal),
        repository: PostgresRepository = Depends(_repository),
    ) -> VisibleExpressionCurrentResponse:
        stored_snapshot_id, request_id, item_order, snapshot = readback.resolve_visible_moonphase_snapshot(
            principal, repository, conversation_choice, selection_generation, start_utc, end_utc,
        )
        expression = None
        if (snapshot.map_version == APPROVED_MAP_VERSION
                and snapshot.geometry_version == APPROVED_GEOMETRY_VERSION
                and snapshot.crosswalk_version == MULTILINGUAL_SIMILARITY_CROSSWALK_VERSION):
            events = readback.verified_snapshot_events(
                principal, repository, stored_snapshot_id, request_id, item_order,
                snapshot, selection_generation,
            )
            try:
                result = build_expression_current(snapshot, events)
            except (TypeError, ValueError):
                raise HTTPException(404, "current expression is unavailable") from None
            expression = ExpressionCurrentResponse(
                layout_version=result.layout_version,
                current=_expression_cells(result.current),
                unknown_time_evidence_count=result.unknown_time_evidence_count,
            )
        profile_states = (
            ordered_profiles(snapshot)
            if (snapshot.map_version == APPROVED_MAP_VERSION
                and snapshot.geometry_version == APPROVED_GEOMETRY_VERSION)
            else ()
        )
        cells = tuple(_cell_summary(cell) for cell in snapshot.cell_states)
        cells_by_axis: dict[str, list[CellSummary]] = {}
        if profile_states:
            for cell in cells:
                cells_by_axis.setdefault(cell.slot_id.split("/")[1], []).append(cell)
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
            cell_states=cells,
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
                cell_states=tuple(cells_by_axis.get(state.profile.axis_id, ())),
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
        stored_snapshot_id, request_id, item_order, snapshot = readback.resolve_visible_moonphase_snapshot(
            principal, repository, conversation_choice, selection_generation, None, None,
        )
        observed = readback.verified_snapshot_events(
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
                layout_version=expression_result.layout_version,
                frames=tuple(ExpressionJourneyFrameResponse(
                    source_time_utc=frame.source_time_utc,
                    current=_expression_cells(frame.current),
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
        stored = readback.authorized_current_item(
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
            stored_snapshot_id, request_id, item_order, snapshot = readback.resolve_visible_moonphase_snapshot(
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
        whole_snapshot = snapshot.crosswalk_version in SEMANTIC_AGGREGATE_CROSSWALK_VERSIONS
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
            current_snapshot_id, _, _, current_snapshot = readback.resolve_visible_moonphase_snapshot(
                principal, repository, conversation_choice, selection_generation, start_utc, end_utc,
            )
            if current_snapshot_id != stored_snapshot_id or current_snapshot.snapshot_id != snapshot.snapshot_id:
                raise HTTPException(404, "current animal detail is unavailable")
            current_cells = {cell.slot_id: cell for cell in current_snapshot.cell_states
                             if cell.slot_id.split("/")[1] == axis_id}
            evidence_readback = {}
            for evidence_id in result.evidence_ids:
                slot_id = evidence_slots.get(evidence_id)
                cell = current_cells.get(slot_id)
                if cell is None:
                    raise HTTPException(404, "current animal evidence is unavailable")
                if slot_id not in evidence_readback:
                    current = repository.get_snapshot_cell_evidence(
                        principal.tenant_id, current_snapshot_id, request_id, item_order, slot_id,
                        **({"all_selected": True} if whole_snapshot else {}),
                    )
                    if current is None or (whole_snapshot and tuple(sorted(row["evidence_id"] for row in current)) != cell.evidence_ids):
                        raise HTTPException(404, "current animal evidence is unavailable")
                    evidence_readback[slot_id] = {row["evidence_id"]: row for row in current}
                row = evidence_readback[slot_id].get(evidence_id)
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
        stored_snapshot_id, request_id, item_order, snapshot = readback.resolve_visible_moonphase_snapshot(
            principal, repository, conversation_choice, selection_generation, start_utc, end_utc,
        )
        whole_snapshot = snapshot.crosswalk_version in SEMANTIC_AGGREGATE_CROSSWALK_VERSIONS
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
        readback.authorized_current_item(principal, repository, request_id, item_order)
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
        readback.authorized_current_item(principal, repository, request_id, item_order)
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
        readback.authorized_current_item(principal, repository, request_id, item_order)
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
