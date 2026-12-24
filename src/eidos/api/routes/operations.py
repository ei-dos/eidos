"""Separate synthetic analytics and batch operations."""
from __future__ import annotations

import os
import secrets
from pathlib import Path as FilePath

from fastapi import Depends, FastAPI, HTTPException, Query
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from eidos.analytics.aggregation import AnalyticsGateError
from eidos.analytics.query import AnalyticsFilterError, read_current_aggregate
from eidos.api.auth import Principal, current_principal
from eidos.api.schemas import AnalyticsAggregateResponse, BatchOperationsStatusResponse
from eidos.batch.api_status import read_operations

_analytics_bearer = HTTPBearer(auto_error=False)


def register_operations_routes(app: FastAPI, engine, principals, analytics_tokens, batch_metadata_url, batch_output_root, batch_manifest, batch_payload) -> None:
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
