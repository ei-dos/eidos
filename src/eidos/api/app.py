"""Read-only authenticated API for active stored Moonphase snapshots."""

from __future__ import annotations

from contextlib import asynccontextmanager
from datetime import datetime
import os
from pathlib import Path as FilePath

from fastapi import Depends, FastAPI, HTTPException, Path, Query, Request
from fastapi.responses import JSONResponse
from sqlalchemy import create_engine
from starlette.responses import Response
from starlette.staticfiles import StaticFiles

from eidos.api.auth import Principal, current_principal, load_principals
from eidos.batch.api_status import read_operations
from eidos.api.models import SnapshotProjectRequest, SnapshotProjectResponse
from eidos.api.schemas import (
    BatchOperationsStatusResponse,
    CellEvidenceResponse,
    CellSummary,
    EvidenceSearchResponse,
    EvidenceSearchSpanResponse,
    EvidenceSpanResponse,
    RequestItemStatusResponse,
    SnapshotCellLineageResponse,
    SnapshotSummary,
)
from eidos.moonphase import Snapshot
from eidos.pdm.crosswalk import MUSIC_PREFERENCE_SLOT
from eidos.pipeline import (
    InvalidSnapshotSelection,
    StoredProjectionUnavailable,
    project_stored_pdm_request,
)
from eidos.storage import PostgresRepository


_UI_ASSET_DIRECTORY = FilePath(__file__).resolve().parents[3] / "frontend" / "dist"


class _OptionalStaticFiles(StaticFiles):
    """Serve a not-found response until the UI build directory is present."""

    async def __call__(self, scope, receive, send) -> None:
        if not self.directory or not FilePath(self.directory).is_dir():
            await Response(status_code=404)(scope, receive, send)
            return
        await super().__call__(scope, receive, send)


def _repository(request: Request) -> PostgresRepository:
    return request.app.state.repository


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
        cell_states=tuple(
            CellSummary(
                slot_id=cell.slot_id,
                coordinates=cell.coordinates,
                frequency=cell.frequency,
                brightness=cell.brightness,
                observation_count=cell.observation_count,
            )
            for cell in snapshot.cell_states
        ),
    )


def create_app() -> FastAPI:
    """Build the service from required process environment; no test bypasses."""
    database_url = os.environ.get("EIDOS_DATABASE_URL")
    if not database_url:
        raise RuntimeError("EIDOS_DATABASE_URL must be set")
    principals = load_principals(os.environ.get("EIDOS_API_PRINCIPALS_JSON"))
    engine = create_engine(database_url, pool_pre_ping=True)
    repository = PostgresRepository(engine)

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        yield
        engine.dispose()

    app = FastAPI(title="EIDOS Read API", version="0.1.0", lifespan=lifespan)
    app.state.principals = principals
    app.state.repository = repository
    batch_metadata_url = os.environ.get("EIDOS_BATCH_AIRFLOW_METADATA_URL")
    batch_output_root = os.environ.get("EIDOS_BATCH_OUTPUT_ROOT")
    batch_manifest = os.environ.get("EIDOS_BATCH_MANIFEST")
    batch_payload = os.environ.get("EIDOS_BATCH_PAYLOAD")

    @app.get("/v1/batch/operations", response_model=BatchOperationsStatusResponse)
    def read_batch_operations(
        principal: Principal = Depends(current_principal),
    ) -> BatchOperationsStatusResponse:
        # Airflow metadata access is intentionally optional; the publication
        # pointer alone cannot establish the state of a live DAG run.
        _ = principal
        result = read_operations(
            metadata_url=batch_metadata_url,
            output_root=FilePath(batch_output_root) if batch_output_root else None,
            manifest_path=FilePath(batch_manifest) if batch_manifest else None,
            payload_path=FilePath(batch_payload) if batch_payload else None,
            lineage_engine=engine,
        )
        return BatchOperationsStatusResponse(**result)

    @app.middleware("http")
    async def no_store(request: Request, call_next):
        try:
            response = await call_next(request)
        except Exception:
            response = JSONResponse({"detail": "internal error"}, status_code=500)
        response.headers["Cache-Control"] = "no-store"
        return response

    @app.get(
        "/v1/requests/{request_id}/items/{item_order}/status",
        response_model=RequestItemStatusResponse,
    )
    def read_request_item_status(
        request_id: str = Path(min_length=1, max_length=256),
        item_order: int = Path(ge=0),
        principal: Principal = Depends(current_principal),
        repository: PostgresRepository = Depends(_repository),
    ) -> RequestItemStatusResponse:
        status = repository.get_request_item_status(
            principal.tenant_id, request_id, item_order
        )
        if status is None:
            raise HTTPException(404, "request item not found")
        return RequestItemStatusResponse(
            request_id=status.request_id,
            item_order=status.item_order,
            request_phase=status.request_phase,
            job_phase=status.job_phase,
            item_outcome=status.item_outcome,
            reason_code=status.reason_code,
            selected=status.selected,
            selection_generation=status.selection_generation,
            import_id=status.import_id,
            contract_version=status.contract_version,
            parser_version=status.parser_version,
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
        try:
            result = project_stored_pdm_request(
                repository,
                tenant_id=principal.tenant_id,
                request_id=payload.request_id,
                item_order=payload.item_order,
                start_date=payload.start_date,
                end_date=payload.end_date,
                timezone_name=payload.timezone_name,
            )
        except InvalidSnapshotSelection as error:
            raise HTTPException(422, "invalid local date range or IANA timezone") from error
        except StoredProjectionUnavailable as error:
            raise HTTPException(404, "stored projection not found") from error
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

    @app.get(
        "/v1/evidence/music-preference",
        response_model=EvidenceSearchResponse,
    )
    def search_music_preference(
        request_id: str = Query(min_length=1, max_length=256),
        item_order: int = Query(ge=0),
        source_id: str = Query(min_length=1, max_length=256),
        source_revision: str = Query(min_length=1, max_length=128),
        source_sha256: str = Query(pattern=r"^[0-9a-f]{64}$"),
        start_utc: datetime | None = Query(default=None),
        end_utc: datetime | None = Query(default=None),
        principal: Principal = Depends(current_principal),
        repository: PostgresRepository = Depends(_repository),
    ) -> EvidenceSearchResponse:
        if (start_utc is None) != (end_utc is None):
            raise HTTPException(422, "invalid UTC bounds")
        if start_utc is not None and (
            start_utc.utcoffset() is None
            or end_utc is None
            or end_utc.utcoffset() is None
            or end_utc <= start_utc
        ):
            raise HTTPException(422, "invalid UTC bounds")
        result = repository.search_music_preference_evidence(
            principal.tenant_id,
            request_id,
            item_order,
            source_id=source_id,
            source_revision=source_revision,
            source_sha256=source_sha256,
            slot_id=MUSIC_PREFERENCE_SLOT,
            start_utc=start_utc,
            end_utc=end_utc,
        )
        if result is None:
            raise HTTPException(404, "evidence search source not found")
        return EvidenceSearchResponse(
            decision=result.decision,
            claim=result.claim,
            evidence=tuple(EvidenceSearchSpanResponse(**span) for span in result.evidence),
            unknown_time_evidence=tuple(
                EvidenceSearchSpanResponse(**span) for span in result.unknown_time_evidence
            ),
            reason=result.reason,
        )

    app.mount(
        "/ui",
        _OptionalStaticFiles(directory=_UI_ASSET_DIRECTORY, html=True, check_dir=False),
        name="ui",
    )

    return app


app = create_app()
