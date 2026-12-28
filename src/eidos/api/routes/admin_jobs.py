"""Authenticated Admin operations for synthetic Native import jobs."""
from __future__ import annotations

import base64
import binascii
from uuid import UUID

from fastapi import BackgroundTasks, Depends, FastAPI, HTTPException, Path, Request, Response

from eidos.api.auth import current_pilot_principal, is_same_origin_loopback_request
from eidos.api.schemas import (
    PilotAdminJobBatchCreateRequest,
    PilotAdminJobCreateRequest,
    PilotAdminJobListResponse,
    PilotAdminJobRecoveryResponse,
    PilotAdminJobResponse,
)
from eidos.application import admin_jobs
from eidos.storage.admin_jobs import PilotAdminJobConflict, PilotAdminJobError
from eidos.storage.pilot_identity import (
    APPROVED_PILOT_PROFILE_ID,
    PILOT_ADMIN_TENANT_ID,
    PilotPrincipal,
)

_REQUEST_STATUSES = frozenset({
    "received", "completed", "completed_with_errors", "quarantined",
    "cancelled", "deleted", "source_deleted",
})


def _require_admin(principal: PilotPrincipal) -> None:
    if (principal.role != "developer_admin"
            or principal.tenant_id != PILOT_ADMIN_TENANT_ID
            or principal.profile_id != APPROVED_PILOT_PROFILE_ID):
        raise HTTPException(403, "developer Admin permission required")


def _require_same_origin_mutation(request: Request) -> None:
    if not is_same_origin_loopback_request(request):
        raise HTTPException(403, "same-origin local Admin mutation required")


def _response(target_user_id: str, job) -> PilotAdminJobResponse:
    checkpoint = job.checkpoint if isinstance(job.checkpoint, dict) else {}
    return PilotAdminJobResponse(
        job_id=job.job_id,
        target_user_id=target_user_id,
        state=job.state,
        attempt=job.attempt,
        failure_code=job.failure_code,
        phase=checkpoint.get("phase") if isinstance(checkpoint.get("phase"), str) else None,
        items_total=checkpoint.get("items_total") if isinstance(checkpoint.get("items_total"), int) else None,
        items_completed=(checkpoint.get("items_completed")
                         if isinstance(checkpoint.get("items_completed"), int) else None),
        result_status=(checkpoint.get("request_status")
                       if checkpoint.get("request_status") in _REQUEST_STATUSES else None),
        accepted_items=(checkpoint.get("accepted_items")
                        if isinstance(checkpoint.get("accepted_items"), int) else None),
        quarantined_items=(checkpoint.get("quarantined_items")
                           if isinstance(checkpoint.get("quarantined_items"), int) else None),
    )


def _lookup_error(exc: Exception) -> HTTPException:
    if isinstance(exc, LookupError):
        return HTTPException(404, "pilot job or user not found")
    if isinstance(exc, PermissionError):
        return HTTPException(403, "developer Admin permission required")
    if isinstance(exc, PilotAdminJobConflict):
        return HTTPException(409, "pilot job state does not allow this operation")
    if isinstance(exc, PilotAdminJobError):
        return HTTPException(422, "pilot job request is invalid")
    if isinstance(exc, ValueError):
        return HTTPException(422, "pilot job request is invalid")
    raise exc


def register_admin_job_routes(app: FastAPI) -> None:
    @app.post(
        "/v1/admin/jobs/batch",
        status_code=202,
        response_model=PilotAdminJobResponse,
    )
    def create_synthetic_batch_job(
        body: PilotAdminJobBatchCreateRequest,
        background_tasks: BackgroundTasks,
        request: Request,
        principal: PilotPrincipal = Depends(current_pilot_principal),
    ) -> PilotAdminJobResponse:
        _require_same_origin_mutation(request)
        _require_admin(principal)
        try:
            files = tuple(
                (entry.filename, base64.b64decode(entry.content_base64, validate=True))
                for entry in body.files
            )
            target, job = admin_jobs.register_import_job_files(
                app.state.pilot_identity_store,
                app.state.pilot_admin_job_store,
                principal,
                target_user_id=body.target_user_id,
                idempotency_key=body.idempotency_key,
                files=files,
                rights_manifest_bytes=getattr(app.state, "synthetic_rights_manifest", None),
            )
        except (binascii.Error, ValueError, PermissionError, LookupError,
                PilotAdminJobError) as exc:
            raise _lookup_error(exc) from exc
        if job.state in {"pending", "running"}:
            background_tasks.add_task(
                admin_jobs.run_import_job,
                app.state.pilot_admin_job_store,
                app.state.repository,
                target.tenant_id,
                job.job_id,
                getattr(app.state, "synthetic_rights_manifest", None),
            )
        return _response(target.user_id, job)

    @app.post(
        "/v1/admin/jobs",
        status_code=202,
        response_model=PilotAdminJobResponse,
    )
    def create_admin_job(
        body: PilotAdminJobCreateRequest,
        background_tasks: BackgroundTasks,
        request: Request,
        principal: PilotPrincipal = Depends(current_pilot_principal),
    ) -> PilotAdminJobResponse:
        _require_same_origin_mutation(request)
        _require_admin(principal)
        try:
            content = base64.b64decode(body.content_base64, validate=True)
            target, job = admin_jobs.register_import_job(
                app.state.pilot_identity_store,
                app.state.pilot_admin_job_store,
                principal,
                target_user_id=body.target_user_id,
                idempotency_key=body.idempotency_key,
                filename=body.filename,
                content=content,
                rights_manifest_bytes=getattr(app.state, "synthetic_rights_manifest", None),
            )
        except (binascii.Error, ValueError, PermissionError, LookupError,
                PilotAdminJobError) as exc:
            raise _lookup_error(exc) from exc
        # The store's lease claim makes pending/replayed-running dispatch safe:
        # a live lease is fenced, while an expired lease can recover on replay.
        if job.state in {"pending", "running"}:
            background_tasks.add_task(
                admin_jobs.run_import_job,
                app.state.pilot_admin_job_store,
                app.state.repository,
                target.tenant_id,
                job.job_id,
                getattr(app.state, "synthetic_rights_manifest", None),
            )
        return _response(target.user_id, job)

    @app.get("/v1/admin/jobs/{target_user_id}", response_model=PilotAdminJobListResponse)
    def list_admin_jobs(
        target_user_id: str = Path(min_length=1, max_length=200),
        principal: PilotPrincipal = Depends(current_pilot_principal),
    ) -> PilotAdminJobListResponse:
        _require_admin(principal)
        try:
            target = app.state.pilot_identity_store.resolve_issued_user(
                target_user_id, profile_id=APPROVED_PILOT_PROFILE_ID,
            )
            if target is None:
                raise LookupError("pilot user not found")
            jobs = app.state.pilot_admin_job_store.list_jobs(
                target.tenant_id, target.profile_id,
            )
        except (PermissionError, LookupError, PilotAdminJobError) as exc:
            raise _lookup_error(exc) from exc
        return PilotAdminJobListResponse(
            jobs=tuple(_response(target.user_id, job) for job in jobs),
        )

    @app.post(
        "/v1/admin/jobs/{target_user_id}/recover",
        status_code=202,
        response_model=PilotAdminJobRecoveryResponse,
        summary="Recover pending or expired jobs after service restart",
    )
    def recover_admin_jobs(
        request: Request,
        background_tasks: BackgroundTasks,
        target_user_id: str = Path(min_length=1, max_length=200),
        principal: PilotPrincipal = Depends(current_pilot_principal),
    ) -> PilotAdminJobRecoveryResponse:
        _require_same_origin_mutation(request)
        _require_admin(principal)
        try:
            target, jobs = admin_jobs.recoverable_target_jobs(
                app.state.pilot_identity_store, app.state.pilot_admin_job_store,
                target_user_id,
            )
        except (PermissionError, LookupError, PilotAdminJobError) as exc:
            raise _lookup_error(exc) from exc
        rights = getattr(app.state, "synthetic_rights_manifest", None)
        for job in jobs:
            background_tasks.add_task(
                admin_jobs.run_import_job,
                app.state.pilot_admin_job_store,
                app.state.repository,
                target.tenant_id,
                job.job_id,
                rights,
            )
        return PilotAdminJobRecoveryResponse(scheduled_jobs=len(jobs))

    @app.get(
        "/v1/admin/jobs/{target_user_id}/{job_id}",
        response_model=PilotAdminJobResponse,
    )
    def read_admin_job(
        target_user_id: str = Path(min_length=1, max_length=200),
        job_id: UUID = Path(),
        principal: PilotPrincipal = Depends(current_pilot_principal),
    ) -> PilotAdminJobResponse:
        _require_admin(principal)
        try:
            target, job = admin_jobs.find_target_job(
                app.state.pilot_identity_store, app.state.pilot_admin_job_store,
                target_user_id, job_id,
            )
        except (PermissionError, LookupError, PilotAdminJobError) as exc:
            raise _lookup_error(exc) from exc
        return _response(target.user_id, job)

    @app.post(
        "/v1/admin/jobs/{target_user_id}/{job_id}/retry",
        status_code=202,
        response_model=PilotAdminJobResponse,
    )
    def retry_admin_job(
        request: Request,
        target_user_id: str,
        job_id: UUID,
        background_tasks: BackgroundTasks,
        principal: PilotPrincipal = Depends(current_pilot_principal),
    ) -> PilotAdminJobResponse:
        _require_same_origin_mutation(request)
        _require_admin(principal)
        try:
            target, job = admin_jobs.retry_target_job(
                app.state.pilot_identity_store, app.state.pilot_admin_job_store,
                target_user_id, job_id,
            )
        except (PermissionError, LookupError, PilotAdminJobError) as exc:
            raise _lookup_error(exc) from exc
        background_tasks.add_task(
            admin_jobs.run_import_job,
            app.state.pilot_admin_job_store,
            app.state.repository,
            target.tenant_id,
            job.job_id,
            getattr(app.state, "synthetic_rights_manifest", None),
        )
        return _response(target.user_id, job)

    @app.post(
        "/v1/admin/jobs/{target_user_id}/{job_id}/cancel",
        response_model=PilotAdminJobResponse,
    )
    def cancel_admin_job(
        request: Request,
        target_user_id: str,
        job_id: UUID,
        principal: PilotPrincipal = Depends(current_pilot_principal),
    ) -> PilotAdminJobResponse:
        _require_same_origin_mutation(request)
        _require_admin(principal)
        try:
            target, job = admin_jobs.cancel_target_job(
                app.state.pilot_identity_store, app.state.pilot_admin_job_store,
                target_user_id, job_id,
            )
        except (PermissionError, LookupError, PilotAdminJobError) as exc:
            raise _lookup_error(exc) from exc
        return _response(target.user_id, job)

    @app.delete("/v1/admin/jobs/{target_user_id}/{job_id}", status_code=204)
    def delete_admin_job(
        request: Request,
        target_user_id: str,
        job_id: UUID,
        principal: PilotPrincipal = Depends(current_pilot_principal),
    ) -> Response:
        _require_same_origin_mutation(request)
        _require_admin(principal)
        try:
            admin_jobs.delete_target_job(
                app.state.pilot_identity_store, app.state.pilot_admin_job_store,
                app.state.repository,
                target_user_id, job_id,
            )
        except (PermissionError, LookupError, PilotAdminJobError) as exc:
            raise _lookup_error(exc) from exc
        return Response(status_code=204)
