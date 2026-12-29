"""Single FastAPI composition root for all EIDOS interfaces."""
from __future__ import annotations

import os
from contextlib import asynccontextmanager
from pathlib import Path as FilePath

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from sqlalchemy import create_engine
from starlette.responses import Response
from starlette.staticfiles import StaticFiles

from eidos.api.auth import Principal, load_principals
from eidos.api.routes.ingestion import register_import_routes
from eidos.api.routes.moonphase import register_moonphase_routes
from eidos.api.routes.pilot_deletion import register_pilot_deletion_routes
from eidos.api.routes.search import register_search_routes
from eidos.api.routes.session import register_session_routes
from eidos.api.routes.admin_jobs import register_admin_job_routes
from eidos.api.search_metrics import SearchMetrics
from eidos.application.runtime_config import (
    load_owner_local_rights_config,
    load_projection_runtime,
)
from eidos.paths import UI_ASSET_DIRECTORY
from eidos.storage import PostgresRepository
from eidos.storage.admin_jobs import PilotAdminJobStore
from eidos.storage.pilot_identity import PilotIdentityStore

_UI_ASSET_DIRECTORY = UI_ASSET_DIRECTORY

class _OptionalStaticFiles(StaticFiles):
    """Serve a not-found response until the UI build directory is present."""

    async def __call__(self, scope, receive, send) -> None:
        if not self.directory or not FilePath(self.directory).is_dir():
            await Response(status_code=404)(scope, receive, send)
            return
        await super().__call__(scope, receive, send)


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
    app.state.pilot_identity_store = PilotIdentityStore(engine)
    app.state.pilot_admin_job_store = PilotAdminJobStore(engine)
    app.state.qwen_embedder, app.state.synthetic_rights_manifest = load_projection_runtime()
    app.state.owner_local_rights_config = load_owner_local_rights_config()
    if app.state.owner_local_rights_config is not None and app.state.synthetic_rights_manifest is not None:
        raise RuntimeError("owner-local and synthetic source rights cannot share a service")
    metrics_setting = os.environ.get("EIDOS_SEARCH_METRICS_ENABLED", "true").strip().casefold()
    if metrics_setting not in {"true", "false"}:
        raise RuntimeError("EIDOS_SEARCH_METRICS_ENABLED must be true or false")
    app.state.search_metrics = SearchMetrics(enabled=metrics_setting == "true")
    demo_session_token = os.environ.get("EIDOS_API_DEMO_SESSION_TOKEN")
    configured_demo_principal = principals.get(demo_session_token) if demo_session_token else None
    configured_demo_tenant = os.environ.get("EIDOS_API_DEMO_TENANT")
    demo_principal = (
        Principal(tenant_id=configured_demo_principal.tenant_id, synthetic_demo=True)
        if configured_demo_principal is not None
        and configured_demo_tenant == configured_demo_principal.tenant_id else None
    )
    if app.state.owner_local_rights_config is not None and (demo_session_token or configured_demo_tenant):
        raise RuntimeError("owner-local service cannot enable synthetic sessions")
    app.state.demo_principal = demo_principal
    app.state.demo_sessions = {}
    demo_embedding_version = os.environ.get("EIDOS_API_SYNTHETIC_EMBEDDING_VERSION", "synthetic-sha-v1")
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

    register_session_routes(app, demo_principal)
    register_pilot_deletion_routes(app)
    register_admin_job_routes(app, engine)
    register_import_routes(app)
    register_moonphase_routes(app, engine, demo_embedding_version)
    register_search_routes(app, demo_embedding_version, enable_legacy_fixture=demo_principal is not None)

    app.mount(
        "/ui",
        _OptionalStaticFiles(directory=_UI_ASSET_DIRECTORY, html=True, check_dir=False),
        name="ui",
    )

    return app


app = create_app()
