"""Single FastAPI composition root for all EIDOS interfaces."""
from __future__ import annotations

import hashlib
import json
import os
import secrets
from contextlib import asynccontextmanager
from pathlib import Path as FilePath

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from sqlalchemy import create_engine
from starlette.responses import Response
from starlette.staticfiles import StaticFiles

from eidos import application
from eidos.api.auth import Principal, load_principals
from eidos.api.routes.ingestion import register_import_routes
from eidos.api.routes.moonphase import register_moonphase_routes
from eidos.api.routes.operations import register_operations_routes
from eidos.api.routes.search import register_search_routes
from eidos.api.routes.session import register_session_routes
from eidos.api.search_metrics import SearchMetrics
from eidos.hlm.embedding import LocalQwenEmbedding
from eidos.paths import UI_ASSET_DIRECTORY
from eidos.storage import PostgresRepository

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
    register_operations_routes(app, engine, principals, analytics_tokens, batch_metadata_url,
                               batch_output_root, batch_manifest, batch_payload)
    register_import_routes(app)
    register_moonphase_routes(app, engine, demo_embedding_version)
    register_search_routes(app, demo_embedding_version)

    app.mount(
        "/ui",
        _OptionalStaticFiles(directory=_UI_ASSET_DIRECTORY, html=True, check_dir=False),
        name="ui",
    )

    return app


app = create_app()
