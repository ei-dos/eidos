"""Issued-user file and all-data deletion preview and confirmation API."""
from __future__ import annotations

from dataclasses import asdict
from pathlib import PurePosixPath
from typing import Literal
from uuid import NAMESPACE_URL, uuid5

from fastapi import Depends, FastAPI, HTTPException, Path, Request
from pydantic import BaseModel, ConfigDict, Field
from starlette.responses import JSONResponse, Response

from eidos.api.auth import current_pilot_principal, is_same_origin_loopback_request
from eidos.api.dependencies import _repository
from eidos.storage.pilot_identity import APPROVED_PILOT_PROFILE_ID, PilotPrincipal
from eidos.storage.pilot_deletion import PilotDeletionLedgerUnavailable
from eidos.storage.repository import PostgresRepository


class PilotDeletionFile(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    file_id: str = Field(pattern=r"^[0-9a-f]{32}$")
    display_name: str = Field(min_length=1, max_length=200)


class PilotDeletionFilesResponse(BaseModel):
    model_config = ConfigDict(frozen=True)

    files: tuple[PilotDeletionFile, ...]


class PilotDeletionImpactResponse(BaseModel):
    model_config = ConfigDict(frozen=True)

    scope: Literal["file", "all_data"]
    file_count: int = Field(ge=0)
    request_count: int = Field(ge=0)
    request_item_count: int = Field(ge=0)
    import_count: int = Field(ge=0)
    retained_import_count: int = Field(ge=0)
    quarantine_count: int = Field(ge=0)
    active_item_count: int = Field(ge=0)
    job_count: int = Field(ge=0)
    pending_outbox_count: int = Field(ge=0)
    confirmation_generation: str = Field(pattern=r"^[0-9a-f]{64}$")


class PilotDeletionConfirmRequest(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    confirmation_generation: str = Field(pattern=r"^[0-9a-f]{64}$")


def _require_issued_user(principal: PilotPrincipal) -> None:
    if principal.role != "user" or principal.profile_id != APPROVED_PILOT_PROFILE_ID:
        raise HTTPException(403, "issued-user permission required")


def _file_id(tenant_id: str, source_sha256: str) -> str:
    return uuid5(
        NAMESPACE_URL, f"eidos-pilot-deletion-file-v1:{tenant_id}:{source_sha256}"
    ).hex


def _display_name(source_locator: str | None) -> str:
    if not isinstance(source_locator, str) or not source_locator:
        return "Imported file"
    basename = PurePosixPath(source_locator.split("#", 1)[0].replace("\\", "/")).name
    if not basename or any(ord(character) < 32 for character in basename):
        return "Imported file"
    return basename[:200]


def _resolve_file(tenant_id: str, file_id: str, repository: PostgresRepository) -> str:
    for target in repository.list_pilot_deletion_files(tenant_id):
        if _file_id(tenant_id, target.source_sha256) == file_id:
            return target.source_sha256
    raise HTTPException(404, "file is unavailable")


def _require_same_origin(request: Request) -> None:
    if not is_same_origin_loopback_request(request):
        raise HTTPException(403, "same-origin local deletion required")


def register_pilot_deletion_routes(app: FastAPI) -> None:
    @app.exception_handler(PilotDeletionLedgerUnavailable)
    async def deletion_fence_unavailable(_request: Request, _error: PilotDeletionLedgerUnavailable):
        return JSONResponse(
            status_code=503, content={"detail": "deletion safety storage is unavailable"},
            headers={"Cache-Control": "no-store"},
        )

    def invalidate_detail_cache(tenant_id: str) -> None:
        service = getattr(app.state, "animal_observation_detail_service", None)
        if service is not None:
            service.invalidate_tenant(tenant_id)

    @app.get("/v1/pilot/deletion/files", response_model=PilotDeletionFilesResponse)
    def list_files(
        principal: PilotPrincipal = Depends(current_pilot_principal),
        repository: PostgresRepository = Depends(_repository),
    ) -> PilotDeletionFilesResponse:
        _require_issued_user(principal)
        files = tuple(
            PilotDeletionFile(
                file_id=_file_id(principal.tenant_id, target.source_sha256),
                display_name=_display_name(target.source_locator),
            )
            for target in repository.list_pilot_deletion_files(principal.tenant_id)
        )
        return PilotDeletionFilesResponse(files=files)

    @app.post(
        "/v1/pilot/deletion/files/{file_id}/preview",
        response_model=PilotDeletionImpactResponse,
    )
    def preview_file(
        request: Request,
        file_id: str = Path(pattern=r"^[0-9a-f]{32}$"),
        principal: PilotPrincipal = Depends(current_pilot_principal),
        repository: PostgresRepository = Depends(_repository),
    ) -> PilotDeletionImpactResponse:
        _require_issued_user(principal)
        _require_same_origin(request)
        source_sha256 = _resolve_file(principal.tenant_id, file_id, repository)
        preview = repository.preview_file_deletion(
            principal.tenant_id, source_sha256=source_sha256,
        )
        if preview is None:
            raise HTTPException(404, "file is unavailable")
        return PilotDeletionImpactResponse(**asdict(preview))

    @app.post(
        "/v1/pilot/deletion/all-data/preview",
        response_model=PilotDeletionImpactResponse,
    )
    def preview_all_data(
        request: Request,
        principal: PilotPrincipal = Depends(current_pilot_principal),
        repository: PostgresRepository = Depends(_repository),
    ) -> PilotDeletionImpactResponse:
        _require_issued_user(principal)
        _require_same_origin(request)
        preview = repository.preview_all_data_deletion(principal.tenant_id)
        return PilotDeletionImpactResponse(**asdict(preview))

    @app.post("/v1/pilot/deletion/files/{file_id}/confirm", status_code=204)
    def confirm_file(
        body: PilotDeletionConfirmRequest,
        request: Request,
        file_id: str = Path(pattern=r"^[0-9a-f]{32}$"),
        principal: PilotPrincipal = Depends(current_pilot_principal),
        repository: PostgresRepository = Depends(_repository),
    ) -> Response:
        _require_issued_user(principal)
        _require_same_origin(request)
        source_sha256 = _resolve_file(principal.tenant_id, file_id, repository)
        if not repository.confirm_file_deletion(
            principal.tenant_id,
            source_sha256=source_sha256,
            expected_generation=body.confirmation_generation,
        ):
            raise HTTPException(409, "deletion preview is stale")
        invalidate_detail_cache(principal.tenant_id)
        return Response(status_code=204)

    @app.post("/v1/pilot/deletion/all-data/confirm", status_code=204)
    def confirm_all_data(
        body: PilotDeletionConfirmRequest,
        request: Request,
        principal: PilotPrincipal = Depends(current_pilot_principal),
        repository: PostgresRepository = Depends(_repository),
    ) -> Response:
        _require_issued_user(principal)
        _require_same_origin(request)
        if not repository.confirm_all_data_deletion(
            principal.tenant_id, expected_generation=body.confirmation_generation,
        ):
            raise HTTPException(409, "deletion preview is stale")
        invalidate_detail_cache(principal.tenant_id)
        return Response(status_code=204)
