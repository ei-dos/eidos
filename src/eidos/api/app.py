"""Read-only authenticated API for active stored Moonphase snapshots."""

from __future__ import annotations

from contextlib import asynccontextmanager
from datetime import date, datetime, time as datetime_time, timedelta, timezone
import base64
import binascii
import hashlib
import ipaddress
import os
import json
import secrets
import time
from pathlib import Path as FilePath

from fastapi import Depends, FastAPI, HTTPException, Path, Query, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from fastapi.responses import JSONResponse
from sqlalchemy import create_engine
from starlette.responses import Response
from starlette.staticfiles import StaticFiles

from eidos.api.auth import Principal, current_principal, load_principals
from eidos.api.search_metrics import SearchMetrics
from eidos import application
from eidos.batch.api_status import read_operations
from eidos.api.models import SnapshotProjectRequest, SnapshotProjectResponse
from eidos.hlm.embedding import LocalQwenEmbedding
from eidos.api.schemas import (
    AnalyticsAggregateResponse,
    BatchOperationsStatusResponse,
    CellEvidenceResponse,
    CellSummary,
    EvidenceSearchResponse,
    EvidenceSearchSpanResponse,
    EvidenceOptionsResponse,
    EvidenceTimeOption,
    EvidenceSpanResponse,
    RequestItemStatusResponse,
    SnapshotCellLineageResponse,
    SnapshotSummary,
    VisibleEvidenceConversation,
    VisibleMoonphaseCellEvidenceResponse,
    VisibleMoonphaseEvidenceSpan,
    VisibleMoonphaseSnapshotResponse,
    VisibleFusionSearchRequest,
    VisibleFusionSearchResponse,
    VisibleFusionMatchResponse,
    NativeImportRequest,
    NativeImportResponse,
    NativeImportOutcomeResponse,
)
from eidos.moonphase import Snapshot
from eidos.moonphase.geometry import APPROVED_GEOMETRY_VERSION
from eidos.pdm.approved_bridge import BRIDGE_CROSSWALK_VERSION
from eidos.pdm.crosswalk import MUSIC_PREFERENCE_SLOT
from eidos.pdm.meaning_catalog import APPROVED_MAP_VERSION
from eidos.pipeline import (
    InvalidSnapshotSelection,
    StoredProjectionUnavailable,
    project_stored_pdm_request,
    utc_bounds_for_local_dates,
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
    qwen_snapshot = os.environ.get("EIDOS_QWEN_SNAPSHOT")
    app.state.qwen_embedder = (
        LocalQwenEmbedding(FilePath(qwen_snapshot)) if qwen_snapshot else None
    )
    metrics_setting = os.environ.get("EIDOS_SEARCH_METRICS_ENABLED", "true").strip().casefold()
    if metrics_setting not in {"true", "false"}:
        raise RuntimeError("EIDOS_SEARCH_METRICS_ENABLED must be true or false")
    app.state.search_metrics = SearchMetrics(enabled=metrics_setting == "true")
    app.state.synthetic_rights_manifest = None
    rights_path_raw = os.environ.get("EIDOS_SYNTHETIC_RIGHTS_MANIFEST")
    if rights_path_raw:
        rights_path = FilePath(rights_path_raw)
        try:
            if rights_path.is_symlink() or not rights_path.is_file():
                raise ValueError("rights manifest path is not a regular file")
            rights_bytes = rights_path.read_bytes()
        except OSError as exc:
            raise RuntimeError("synthetic rights manifest is unavailable") from exc
        if hashlib.sha256(rights_bytes).hexdigest() not in {
            "e6c23c54c561f9dc5122f0ba8e188abf53043775fd3e43ec6ef7f5582f93e8ca",
            application.E92_RIGHTS_MANIFEST_SHA256,
        }:
            raise RuntimeError("synthetic rights manifest is not approved")
        app.state.synthetic_rights_manifest = rights_bytes
    demo_session_token = os.environ.get("EIDOS_API_DEMO_SESSION_TOKEN")
    configured_demo_principal = principals.get(demo_session_token) if demo_session_token else None
    configured_demo_tenant = os.environ.get("EIDOS_API_DEMO_TENANT")
    demo_principal = (
        Principal(tenant_id=configured_demo_principal.tenant_id, synthetic_demo=True)
        if configured_demo_principal is not None
        and configured_demo_tenant == configured_demo_principal.tenant_id else None
    )
    app.state.demo_principal = demo_principal
    app.state.demo_sessions = {}
    demo_embedding_version = os.environ.get("EIDOS_API_SYNTHETIC_EMBEDDING_VERSION", "synthetic-sha-v1")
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

    def resolve_visible_moonphase_snapshot(
        principal: Principal,
        repository: PostgresRepository,
        conversation_choice: int,
        selection_generation: int,
        start_utc: datetime | None,
        end_utc: datetime | None,
    ) -> tuple[str, int, str, Snapshot]:
        if not principal.synthetic_demo:
            raise HTTPException(403, "synthetic demo session required")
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
        stored = repository.get_request_import(principal.tenant_id, request_id, item_order)
        if (stored is None or str(stored["import"]["import_id"]) != str(selected_import_id)):
            raise HTTPException(404, "current visible selection is unavailable")
        stored_snapshot_id = repository.find_current_moonphase_snapshot_id(
            principal.tenant_id,
            request_id,
            item_order,
            str(selected_import_id),
            start_utc=start_utc,
            end_utc=end_utc,
        )
        if stored_snapshot_id is None:
            raise HTTPException(404, "current Moonphase snapshot is unavailable")
        snapshot = repository.get_moonphase_snapshot(
            principal.tenant_id, stored_snapshot_id, request_id, item_order,
        )
        if snapshot is None:
            raise HTTPException(404, "current Moonphase snapshot is unavailable")
        if (snapshot.map_version == APPROVED_MAP_VERSION
                and snapshot.crosswalk_version == BRIDGE_CROSSWALK_VERSION
                and snapshot.geometry_version == APPROVED_GEOMETRY_VERSION):
            rights_bytes = getattr(app.state, "synthetic_rights_manifest", None)
            provenance = stored.get("request_provenance")
            if (not isinstance(rights_bytes, bytes)
                    or hashlib.sha256(rights_bytes).hexdigest() != application.E92_RIGHTS_MANIFEST_SHA256
                    or not isinstance(provenance, dict)
                    or provenance.get("source_sha256") != application.E92_SOURCE_SHA256
                    or not isinstance(provenance.get("source_locator"), str)
                    or not provenance["source_locator"].startswith(application.E92_SOURCE_FILENAME + "#/")):
                raise HTTPException(404, "current visible evidence is unavailable")
            for cell in snapshot.cell_states:
                evidence = repository.get_snapshot_cell_evidence(
                    principal.tenant_id, stored_snapshot_id, request_id, item_order, cell.slot_id,
                )
                if (evidence is None or tuple(sorted(item["evidence_id"] for item in evidence))
                        != cell.evidence_ids):
                    raise HTTPException(404, "current visible evidence is unavailable")
            return stored_snapshot_id, request_id, item_order, snapshot
        # A snapshot may cover every alias in the active selection, not only
        # the visible conversation. Recheck each native alias and every cell's
        # included spans against the current rights-bound index before exposing
        # any aggregate state.
        for alias_request_id, alias_item_order, alias_import_id in selection.aliases:
            alias_stored = repository.get_request_import(
                principal.tenant_id, alias_request_id, alias_item_order,
            )
            if (alias_stored is None
                    or str(alias_stored["import"]["import_id"]) != str(alias_import_id)):
                raise HTTPException(404, "current visible selection is unavailable")
            alias_import = alias_stored["import"]
            alias_source_id = alias_import.get("source_id")
            if not isinstance(alias_source_id, str) or not alias_source_id.startswith("chatgpt-native:"):
                continue
            alias_revision = alias_import.get("source_revision")
            alias_sha256 = alias_stored.get("request_provenance", {}).get("source_sha256")
            if not isinstance(alias_revision, str) or not isinstance(alias_sha256, str):
                raise HTTPException(404, "current visible evidence is unavailable")
            if repository.search_music_preference_evidence(
                principal.tenant_id,
                alias_request_id,
                alias_item_order,
                source_id=alias_source_id,
                source_revision=alias_revision,
                source_sha256=alias_sha256,
                embedding_version=demo_embedding_version,
            ) is None:
                raise HTTPException(404, "current visible evidence is unavailable")
            for cell in snapshot.cell_states:
                cell_evidence = repository.get_snapshot_cell_evidence(
                    principal.tenant_id, stored_snapshot_id, alias_request_id,
                    alias_item_order, cell.slot_id,
                )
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
                )
                if cell_evidence is None or indexed is None:
                    raise HTTPException(404, "current visible evidence is unavailable")
                indexed_ids = {span["evidence_id"] for span in indexed.evidence}
                cell_ids = {span["evidence_id"] for span in cell_evidence}
                if indexed_ids != cell_ids:
                    raise HTTPException(404, "current visible evidence is unavailable")
        return stored_snapshot_id, request_id, item_order, snapshot

    @app.get("/v1/moonphase/current", response_model=VisibleMoonphaseSnapshotResponse)
    def read_visible_moonphase_current(
        conversation_choice: int = Query(ge=1),
        selection_generation: int = Query(ge=1),
        start_utc: datetime | None = Query(default=None),
        end_utc: datetime | None = Query(default=None),
        principal: Principal = Depends(current_principal),
        repository: PostgresRepository = Depends(_repository),
    ) -> VisibleMoonphaseSnapshotResponse:
        _, _, _, snapshot = resolve_visible_moonphase_snapshot(
            principal, repository, conversation_choice, selection_generation, start_utc, end_utc,
        )
        return VisibleMoonphaseSnapshotResponse(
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
        )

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
        stored_snapshot_id, request_id, item_order, _ = resolve_visible_moonphase_snapshot(
            principal, repository, conversation_choice, selection_generation, start_utc, end_utc,
        )
        evidence = repository.get_snapshot_cell_evidence(
            principal.tenant_id, stored_snapshot_id, request_id, item_order, slot_id,
        )
        if evidence is None:
            raise HTTPException(404, "current Moonphase cell is unavailable")
        if not evidence:
            return VisibleMoonphaseCellEvidenceResponse(
                status="unobserved", reason=None, evidence=(),
            )
        lineages = [repository.get_snapshot_cell_lineage(
            principal.tenant_id, stored_snapshot_id, request_id, item_order,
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

    @app.post("/v1/session", status_code=204)
    def create_demo_session(request: Request) -> Response:
        host = request.url.hostname or ""
        peer = request.client.host if request.client is not None else ""
        try:
            loopback = host.lower() == "localhost" or ipaddress.ip_address(host).is_loopback
        except ValueError:
            loopback = False
        try:
            peer_loopback = peer.lower() == "localhost" or ipaddress.ip_address(peer).is_loopback
        except ValueError:
            peer_loopback = False
        expected_origin = f"{request.url.scheme}://{request.url.netloc}"
        if not loopback or not peer_loopback or request.headers.get("origin") != expected_origin:
            raise HTTPException(403, "same-origin local session required")
        if demo_principal is None:
            raise HTTPException(503, "synthetic demo session is not configured")
        now = time.monotonic()
        for expired_id, (_, expires_at) in tuple(app.state.demo_sessions.items()):
            if expires_at <= now:
                app.state.demo_sessions.pop(expired_id, None)
        if len(app.state.demo_sessions) >= 128:
            raise HTTPException(503, "synthetic demo session capacity is full")
        session_id = secrets.token_urlsafe(32)
        app.state.demo_sessions[session_id] = (demo_principal, now + 3600)
        response = Response(status_code=204)
        response.set_cookie(
            "eidos_demo_session", session_id, max_age=3600, path="/v1",
            httponly=True, secure=request.url.scheme == "https", samesite="strict",
        )
        return response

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
        measure_search = (
            request.url.path in {
                "/v1/evidence/music-preference", "/v1/evidence/search",
            }
            and app.state.search_metrics.enabled
        )
        started_at = app.state.search_metrics.start() if measure_search else None
        try:
            response = await call_next(request)
        except Exception:
            response = JSONResponse({"detail": "internal error"}, status_code=500)
        if (measure_search and started_at is not None
                and getattr(request.state, "search_metrics_eligible", False)):
            outcome = getattr(request.state, "search_metric_outcome", None)
            status = (
                outcome if response.status_code < 400
                and outcome in {"direct", "candidate", "abstain"}
                else "error"
            )
            for name, value in app.state.search_metrics.record(status, started_at).items():
                response.headers[name] = value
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

    @app.post("/v1/native/import", response_model=NativeImportResponse)
    def import_native_request(
        body: NativeImportRequest,
        principal: Principal = Depends(current_principal),
        repository: PostgresRepository = Depends(_repository),
    ) -> NativeImportResponse:
        filenames = [item.filename for item in body.files]
        normalized_filenames = [name.casefold() for name in filenames]
        if (any(FilePath(name).name != name or "/" in name or "\\" in name for name in filenames)
                or len(set(normalized_filenames)) != len(normalized_filenames)):
            raise HTTPException(422, "native import file names must be unique plain names")
        try:
            exports = tuple(
                (item.filename, base64.b64decode(item.content_base64, validate=True))
                for item in body.files
            )
        except (binascii.Error, ValueError) as exc:
            raise HTTPException(422, "native import file encoding is invalid") from exc
        try:
            result = application.import_native_exports(
                exports,
                export_namespace=body.export_namespace,
                tenant_id=principal.tenant_id,
                request_id=body.request_id,
                repository=repository,
                import_intent=body.import_intent,
            )
        except ValueError as exc:
            raise HTTPException(422, "native import request is invalid") from exc
        return NativeImportResponse(
            request_id=result.request.request_id,
            request_status=result.request.status,
            replayed=result.request.replayed,
            fingerprint=result.request.fingerprint,
            outcomes=tuple(NativeImportOutcomeResponse(
                item_order=outcome.item_order,
                conversation_id=outcome.conversation_id,
                source_id=outcome.source_id,
                source_revision=outcome.source_revision,
                source_sha256=outcome.source_sha256,
                source_locator=outcome.source_locator,
                disposition=outcome.disposition,
                item_outcome=outcome.item_outcome,
                reason_code=outcome.reason_code,
            ) for outcome in result.outcomes),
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
        try:
            deleted = application.delete_import_request_item(
                repository, tenant_id=principal.tenant_id,
                request_id=request_id, item_order=item_order,
            )
        except LookupError as exc:
            raise HTTPException(404, "request item not found") from exc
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
        if payload.conversation_choice is not None:
            rights_bytes = getattr(app.state, "synthetic_rights_manifest", None)
            embedding = getattr(app.state, "qwen_embedder", None)
            if rights_bytes is None or embedding is None:
                raise HTTPException(503, "approved native projection is not configured")
            if payload.end_date < payload.start_date:
                raise HTTPException(422, "invalid local date range or IANA timezone")
            try:
                start_utc, end_utc = utc_bounds_for_local_dates(
                    payload.start_date, payload.end_date, payload.timezone_name,
                )
                result = application.project_selected_native_control_preference(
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

        if payload.request_id is None or payload.item_order is None:
            raise HTTPException(422, "stored selection is incomplete")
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

    @app.get("/v1/evidence/options", response_model=EvidenceOptionsResponse)
    def read_evidence_options(
        principal: Principal = Depends(current_principal),
        repository: PostgresRepository = Depends(_repository),
    ) -> EvidenceOptionsResponse:
        if not principal.synthetic_demo:
            raise HTTPException(403, "synthetic demo session required")
        selection = repository.get_active_import_selection(principal.tenant_id)
        if selection is None:
            return EvidenceOptionsResponse(selection_generation=0, conversations=())

        conversations: list[VisibleEvidenceConversation] = []
        for choice, (request_id, item_order, selected_import_id) in enumerate(selection.aliases, start=1):
            stored = repository.get_request_import(principal.tenant_id, request_id, item_order)
            if stored is None:
                continue
            imported = stored["import"]
            if str(imported["import_id"]) != str(selected_import_id):
                continue
            source_id = imported.get("source_id")
            source_revision = imported.get("source_revision")
            source_sha256 = stored.get("request_provenance", {}).get("source_sha256")
            if not all(isinstance(value, str) and value for value in (source_id, source_revision, source_sha256)):
                continue
            provenance = stored.get("request_provenance")
            rights_bytes = getattr(app.state, "synthetic_rights_manifest", None)
            approved_control = (
                source_sha256 == application.E92_SOURCE_SHA256
                and isinstance(rights_bytes, bytes)
                and hashlib.sha256(rights_bytes).hexdigest() == application.E92_RIGHTS_MANIFEST_SHA256
                and isinstance(provenance, dict)
                and isinstance(provenance.get("source_locator"), str)
                and provenance["source_locator"].startswith(application.E92_SOURCE_FILENAME + "#/")
            )
            if not approved_control:
                permitted = repository.search_music_preference_evidence(
                    principal.tenant_id, request_id, item_order,
                    source_id=source_id, source_revision=source_revision, source_sha256=source_sha256,
                    embedding_version=demo_embedding_version if source_id.startswith("chatgpt-native:") else None,
                )
                if permitted is None:
                    continue

            known_days: set[date] = set()
            messages = stored.get("messages")
            for message_time in messages if isinstance(messages, list) else []:
                value = message_time.get("source_time_utc") if isinstance(message_time, dict) else None
                if value is None:
                    continue
                if isinstance(value, datetime):
                    parsed = value
                elif isinstance(value, str):
                    try:
                        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
                    except ValueError:
                        continue
                else:
                    continue
                if parsed.tzinfo is not None and parsed.utcoffset() is not None:
                    known_days.add(parsed.astimezone(timezone.utc).date())
            time_options = [
                EvidenceTimeOption(
                    label=f"{day.isoformat()} UTC",
                    start_utc=datetime.combine(day, datetime_time.min, timezone.utc),
                    end_utc=datetime.combine(day + timedelta(days=1), datetime_time.min, timezone.utc),
                )
                for day in sorted(known_days)
            ]
            time_options.append(EvidenceTimeOption(label="Any time", start_utc=None, end_utc=None))
            conversations.append(VisibleEvidenceConversation(
                choice=choice, label=f"Conversation {choice}", time_options=tuple(time_options),
            ))
        return EvidenceOptionsResponse(
            selection_generation=selection.generation, conversations=tuple(conversations),
        )

    @app.get(
        "/v1/evidence/music-preference",
        response_model=EvidenceSearchResponse,
    )
    def search_music_preference(
        request: Request,
        request_id: str | None = Query(default=None, min_length=1, max_length=256),
        item_order: int | None = Query(default=None, ge=0),
        source_id: str | None = Query(default=None, min_length=1, max_length=256),
        source_revision: str | None = Query(default=None, min_length=1, max_length=128),
        source_sha256: str | None = Query(default=None, pattern=r"^[0-9a-f]{64}$"),
        embedding_version: str | None = Query(default=None, min_length=1, max_length=128),
        result_id: str | None = Query(default=None, pattern=r"^esr_[0-9a-f]{64}$"),
        conversation_choice: int | None = Query(default=None, ge=1),
        selection_generation: int | None = Query(default=None, ge=1),
        query_text: str | None = Query(default=None, min_length=1, max_length=512),
        start_utc: datetime | None = Query(default=None),
        end_utc: datetime | None = Query(default=None),
        principal: Principal = Depends(current_principal),
        repository: PostgresRepository = Depends(_repository),
    ) -> EvidenceSearchResponse:
        request.state.search_metrics_eligible = principal.synthetic_demo
        visible_selection = conversation_choice is not None or selection_generation is not None
        if visible_selection:
            if not principal.synthetic_demo:
                raise HTTPException(403, "synthetic demo session required")
            if (
                conversation_choice is None or selection_generation is None or query_text is None
                or any(value is not None for value in (
                    request_id, item_order, source_id, source_revision, source_sha256,
                    embedding_version, result_id,
                ))
            ):
                raise HTTPException(422, "visible selection is incomplete or contains storage identifiers")
            if (start_utc is None) != (end_utc is None):
                raise HTTPException(422, "invalid UTC bounds")
            if start_utc is not None and (
                start_utc.utcoffset() is None or end_utc is None or end_utc.utcoffset() is None
                or end_utc <= start_utc
            ):
                raise HTTPException(422, "invalid UTC bounds")
            selection = repository.get_active_import_selection(principal.tenant_id)
            if selection is None or selection.generation != selection_generation:
                raise HTTPException(404, "visible selection is stale or unavailable")
            if conversation_choice > len(selection.aliases):
                raise HTTPException(404, "visible conversation is unavailable")
            request_id, item_order, selected_import_id = selection.aliases[conversation_choice - 1]
            stored = repository.get_request_import(principal.tenant_id, request_id, item_order)
            if stored is None or str(stored["import"]["import_id"]) != str(selected_import_id):
                raise HTTPException(404, "visible conversation is unavailable")
            imported = stored["import"]
            source_id = imported.get("source_id")
            source_revision = imported.get("source_revision")
            source_sha256 = stored.get("request_provenance", {}).get("source_sha256")
            if not all(isinstance(value, str) and value for value in (source_id, source_revision, source_sha256)):
                raise HTTPException(404, "visible conversation is unavailable")
            result = repository.search_music_preference_evidence(
                principal.tenant_id, request_id, item_order,
                source_id=source_id, source_revision=source_revision, source_sha256=source_sha256,
                embedding_version=demo_embedding_version if source_id.startswith("chatgpt-native:") else None,
                start_utc=start_utc, end_utc=end_utc,
            )
            if result is None:
                raise HTTPException(404, "visible evidence is stale or unavailable")
            if query_text.strip().casefold() != "do i enjoy music?":
                request.state.search_metric_outcome = "abstain"
                return EvidenceSearchResponse(
                    result_id=None, decision="abstain", claim=None,
                    evidence=(), unknown_time_evidence=(), reason="unsupported",
                )
            request.state.search_metric_outcome = (
                "direct" if result.decision == "supported" else "abstain"
            )
            return EvidenceSearchResponse(
                result_id=result.result_id, decision=result.decision, claim=result.claim,
                evidence=tuple(EvidenceSearchSpanResponse(**span) for span in result.evidence),
                unknown_time_evidence=tuple(
                    EvidenceSearchSpanResponse(**span) for span in result.unknown_time_evidence
                ), reason=result.reason,
            )

        if not all(value is not None for value in (request_id, item_order, source_id, source_revision, source_sha256)):
            raise HTTPException(422, "request identity is incomplete")
        if (start_utc is None) != (end_utc is None):
            raise HTTPException(422, "invalid UTC bounds")
        assert request_id is not None and item_order is not None and source_id is not None
        assert source_revision is not None and source_sha256 is not None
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
        request.state.search_metric_outcome = "direct" if result.decision == "supported" else "abstain"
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

    @app.post("/v1/evidence/search", response_model=VisibleFusionSearchResponse)
    def search_visible_synthetic_evidence(
        request: Request,
        request_body: VisibleFusionSearchRequest,
        principal: Principal = Depends(current_principal),
        repository: PostgresRepository = Depends(_repository),
    ) -> VisibleFusionSearchResponse:
        request.state.search_metrics_eligible = principal.synthetic_demo
        if not principal.synthetic_demo:
            raise HTTPException(403, "synthetic demo session required")
        rights_bytes = getattr(app.state, "synthetic_rights_manifest", None)
        if rights_bytes is None:
            raise HTTPException(503, "synthetic evidence search is not configured")
        if request_body.conversation_choice < 1 or request_body.selection_generation < 1:
            raise HTTPException(422, "visible selection is invalid")
        start_utc, end_utc = request_body.start_utc, request_body.end_utc
        if (start_utc is None) != (end_utc is None):
            raise HTTPException(422, "invalid UTC bounds")
        if start_utc is not None and (
            start_utc.utcoffset() is None or end_utc is None or end_utc.utcoffset() is None
            or end_utc <= start_utc
        ):
            raise HTTPException(422, "invalid UTC bounds")
        selection = repository.get_active_import_selection(principal.tenant_id)
        if selection is None or selection.generation != request_body.selection_generation:
            raise HTTPException(404, "visible selection is stale or unavailable")
        if request_body.conversation_choice > len(selection.aliases):
            raise HTTPException(404, "visible conversation is unavailable")
        request_id, item_order, selected_import_id = selection.aliases[request_body.conversation_choice - 1]
        stored = repository.get_request_import(principal.tenant_id, request_id, item_order)
        if stored is None or str(stored["import"]["import_id"]) != str(selected_import_id):
            raise HTTPException(404, "visible conversation is unavailable")
        imported = stored["import"]
        source_id = imported.get("source_id")
        source_revision = imported.get("source_revision")
        source_sha256 = stored.get("request_provenance", {}).get("source_sha256")
        if (not isinstance(source_id, str) or not source_id.startswith("chatgpt-native:")
                or not isinstance(source_revision, str) or not isinstance(source_sha256, str)):
            raise HTTPException(404, "visible synthetic source is unavailable")
        result = repository.search_keyword_vector_fusion(
            principal.tenant_id, request_id, item_order,
            source_id=source_id, source_revision=source_revision, source_sha256=source_sha256,
            query_text=request_body.query_text, embedding_version="local-lexical-hash-v1",
            rights_manifest_bytes=rights_bytes, start_utc=start_utc, end_utc=end_utc,
        )
        if not result.matches:
            request.state.search_metric_outcome = "abstain"
            return VisibleFusionSearchResponse(
                decision="abstain", source="approved_synthetic", reason=result.decision,
                matches=(),
            )
        request.state.search_metric_outcome = result.decision
        matches = tuple(VisibleFusionMatchResponse(
            match_number=index, slot_id=hit.slot_id, exact_text=hit.exact_text, source_role="user",
            start_offset=hit.start_offset, end_offset=hit.end_offset,
            direct_match=hit.direct_match, similarity=hit.similarity,
            brightness=hit.brightness, reason="approved_synthetic_evidence",
        ) for index, hit in enumerate(result.matches, start=1))
        return VisibleFusionSearchResponse(
            decision=result.decision, source="approved_synthetic", reason=None, matches=matches,
        )

    app.mount(
        "/ui",
        _OptionalStaticFiles(directory=_UI_ASSET_DIRECTORY, html=True, check_dir=False),
        name="ui",
    )

    return app


app = create_app()
