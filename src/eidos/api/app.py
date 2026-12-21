"""Read-only authenticated API for active stored Moonphase snapshots."""

from __future__ import annotations

from contextlib import asynccontextmanager
from datetime import datetime
import os
import json
import secrets
from pathlib import Path as FilePath

from fastapi import Depends, FastAPI, HTTPException, Path, Query, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from fastapi.responses import JSONResponse
from sqlalchemy import create_engine
from starlette.responses import Response
from starlette.staticfiles import StaticFiles

from eidos.api.auth import Principal, current_principal, load_principals
from eidos.batch.api_status import read_operations
from eidos.api.models import SnapshotProjectRequest, SnapshotProjectResponse
from eidos.api.schemas import (
    AnalyticsAggregateResponse,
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
from eidos.analytics.query import AnalyticsFilterError, read_current_aggregate
from eidos.analytics.aggregation import AnalyticsGateError


_UI_ASSET_DIRECTORY = FilePath(__file__).resolve().parents[3] / "frontend" / "dist"
_analytics_bearer = HTTPBearer(auto_error=False)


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
    analytics_raw = os.environ.get("EIDOS_ANALYTICS_TOKENS_JSON")
    try:
        analytics_tokens = json.loads(analytics_raw) if analytics_raw else None
    except json.JSONDecodeError as exc:
        raise RuntimeError("EIDOS_ANALYTICS_TOKENS_JSON is invalid") from exc
    if analytics_tokens is not None and (not isinstance(analytics_tokens, list)
            or any(not isinstance(token, str) or not token.isascii() or len(token) < 32
                   for token in analytics_tokens)
            or len(set(analytics_tokens)) != len(analytics_tokens)
            or any(any(secrets.compare_digest(token, personal) for personal in principals)
                   for token in analytics_tokens)):
        raise RuntimeError("EIDOS_ANALYTICS_TOKENS_JSON must be a token list")
    app.state.analytics_tokens = analytics_tokens
    batch_metadata_url = os.environ.get("EIDOS_BATCH_AIRFLOW_METADATA_URL")
    batch_output_root = os.environ.get("EIDOS_BATCH_OUTPUT_ROOT")
    batch_manifest = os.environ.get("EIDOS_BATCH_MANIFEST")
    batch_payload = os.environ.get("EIDOS_BATCH_PAYLOAD")

    @app.get("/v1/analytics/current", response_model=AnalyticsAggregateResponse)
    def read_analytics_current(
        metric_id: str | None = Query(default=None, min_length=1, max_length=64),
        dimension_id: str | None = Query(default=None, min_length=1, max_length=128),
        credentials: HTTPAuthorizationCredentials | None = Depends(_analytics_bearer),
    ) -> AnalyticsAggregateResponse:
        if (credentials is None or credentials.scheme.lower() != "bearer"
                or not credentials.credentials.isascii()):
            raise HTTPException(401, "unauthorized", headers={"WWW-Authenticate": "Bearer"})
        known_personal = any(secrets.compare_digest(credentials.credentials, token)
                             for token in principals)
        known_analytics = analytics_tokens is not None and any(
            secrets.compare_digest(credentials.credentials, token) for token in analytics_tokens
        )
        if not known_personal and not known_analytics:
            raise HTTPException(401, "unauthorized", headers={"WWW-Authenticate": "Bearer"})
        if analytics_tokens is None:
            raise HTTPException(503, "synthetic analytics is not configured")
        if not known_analytics:
            raise HTTPException(403, "synthetic analytics permission required")
        config = [os.environ.get(name) for name in (
            "EIDOS_ANALYTICS_CATALOG", "EIDOS_ANALYTICS_WAREHOUSE", "EIDOS_ANALYTICS_CURRENT",
            "EIDOS_ANALYTICS_LINEAGE", "EIDOS_ANALYTICS_RIGHTS", "EIDOS_ANALYTICS_PROFILE")]
        if any(not value for value in config):
            raise HTTPException(503, "synthetic analytics is not configured")
        try:
            result = read_current_aggregate(
                catalog_path=FilePath(config[0]), warehouse_path=FilePath(config[1]),
                current_path=FilePath(config[2]), lineage_dir=FilePath(config[3]),
                rights_manifest_path=FilePath(config[4]), profile_path=FilePath(config[5]),
                metric_id=metric_id, dimension_id=dimension_id,
            )
        except AnalyticsFilterError as exc:
            raise HTTPException(422, "unsupported analytics filter") from exc
        except AnalyticsGateError as exc:
            raise HTTPException(503, "current synthetic analytics is unavailable") from exc
        result["source"] = "approved_synthetic"
        result.pop("source_id", None)
        return AnalyticsAggregateResponse(**result)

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

    @app.delete(
        "/v1/requests/{request_id}/items/{item_order}",
        status_code=204,
    )
    def delete_request_item(
        request_id: str = Path(min_length=1, max_length=256),
        item_order: int = Path(ge=0),
        principal: Principal = Depends(current_principal),
        repository: PostgresRepository = Depends(_repository),
    ) -> Response:
        tenant_id = principal.tenant_id
        request = repository.get_request(tenant_id, request_id)
        item = next((row for row in request["items"] if row["item_order"] == item_order), None) if request else None
        if item is None:
            raise HTTPException(404, "request item not found")
        source_id = item.get("source_id")
        source_revision = item.get("source_revision")
        is_accepted_native = (
            isinstance(source_id, str)
            and source_id.startswith("chatgpt-native:")
            and item.get("item_status") == "accepted"
            and item.get("native_disposition") in {"accepted", "duplicate"}
            and item.get("import_id") is not None
        )
        if is_accepted_native:
            stored = repository.get_request_import(tenant_id, request_id, item_order)
            imported = stored.get("import") if stored is not None else None
            if (not isinstance(imported, dict)
                    or imported.get("source_id") != source_id
                    or imported.get("source_revision") != source_revision
                    or imported.get("identity_sha256") != item.get("identity_sha256")
                    or not imported.get("conversation_id")):
                raise HTTPException(404, "request item not found")
            deleted = repository.delete_source(tenant_id, source_id, source_revision)
        else:
            deleted = repository.delete_request_item(tenant_id, request_id, item_order)
        if not deleted:
            raise HTTPException(404, "request item not found")
        return Response(status_code=204)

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
        embedding_version: str | None = Query(default=None, min_length=1, max_length=128),
        result_id: str | None = Query(default=None, pattern=r"^esr_[0-9a-f]{64}$"),
        start_utc: datetime | None = Query(default=None),
        end_utc: datetime | None = Query(default=None),
        principal: Principal = Depends(current_principal),
        repository: PostgresRepository = Depends(_repository),
    ) -> EvidenceSearchResponse:
        if (start_utc is None) != (end_utc is None):
            raise HTTPException(422, "invalid UTC bounds")
        if source_id.startswith("chatgpt-native:") and (
            embedding_version is None or not embedding_version.strip()
        ):
            raise HTTPException(422, "embedding_version is required for native evidence")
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
            embedding_version=embedding_version,
            expected_result_id=result_id,
            start_utc=start_utc,
            end_utc=end_utc,
        )
        if result is None:
            raise HTTPException(404, "evidence search source not found")
        return EvidenceSearchResponse(
            result_id=result.result_id,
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
