"""Authenticated Admin operations for synthetic Native import jobs."""
from __future__ import annotations

import base64
import binascii
from datetime import date
from uuid import UUID

from fastapi import BackgroundTasks, Depends, FastAPI, HTTPException, Path, Request, Response
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import Engine

from eidos.api.auth import current_pilot_principal, is_same_origin_loopback_request
from eidos.api.dependencies import _snapshot_summary
from eidos.api.models import SnapshotProjectResponse
from eidos.api.schemas import (
    PilotAdminJobBatchCreateRequest,
    PilotAdminJobCreateRequest,
    PilotAdminJobListResponse,
    PilotAdminJobRecoveryResponse,
    PilotAdminJobResponse,
    PilotPartialMoonphaseResponse,
    CellSummary,
)
from eidos.application import admin_jobs
from eidos.application.partial_preview import committed_partial_preview
from eidos.application import projection as native_projection
from eidos.application.owner_local_rights import owner_local_grant_provider
from eidos.moonphase import utc_bounds_for_local_dates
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


class PilotJobFinalizeRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    start_date: date
    end_date: date
    timezone_name: str = Field(min_length=1, max_length=128)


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


def register_admin_job_routes(app: FastAPI, engine: Engine) -> None:
    @app.get("/v1/pilot/import-progress", response_model=PilotAdminJobListResponse)
    def own_import_progress(
        principal: PilotPrincipal = Depends(current_pilot_principal),
    ) -> PilotAdminJobListResponse:
        if (principal.role != "user"
                or principal.profile_id != APPROVED_PILOT_PROFILE_ID):
            raise HTTPException(403, "issued pilot account required")
        jobs = app.state.pilot_admin_job_store.list_jobs(
            principal.tenant_id, principal.profile_id,
        )
        return PilotAdminJobListResponse(
            jobs=tuple(_response(principal.user_id, job) for job in jobs),
        )

    @app.get(
        "/v1/pilot/import-progress/{job_id}/preview",
        response_model=PilotPartialMoonphaseResponse,
    )
    def own_committed_preview(
        job_id: UUID = Path(),
        principal: PilotPrincipal = Depends(current_pilot_principal),
    ) -> PilotPartialMoonphaseResponse:
        if principal.role != "user" or principal.profile_id != APPROVED_PILOT_PROFILE_ID:
            raise HTTPException(403, "issued pilot account required")
        job = app.state.pilot_admin_job_store.get_job(principal.tenant_id, job_id)
        if job is None or job.profile_id != principal.profile_id:
            raise HTTPException(404, "committed partial projection is unavailable")
        try:
            result = committed_partial_preview(
                app.state.repository, tenant_id=principal.tenant_id, job=job,
                rights_manifest_bytes=getattr(app.state, "synthetic_rights_manifest", None),
                owner_local_rights_provider=owner_local_grant_provider(
                    getattr(app.state, "owner_local_rights_config", None),
                ),
            )
        except (LookupError, ValueError) as exc:
            raise HTTPException(404, "committed partial projection is unavailable") from exc
        if result is None:
            selection = app.state.repository.get_active_import_selection(principal.tenant_id)
            checkpoint = job.checkpoint if isinstance(job.checkpoint, dict) else {}
            return PilotPartialMoonphaseResponse(
                status="unavailable", selection_generation=selection.generation if selection else 0,
                projected_items=0, accepted_items=checkpoint.get("accepted_items", 0),
                active_cell_count=0, start_utc=None, end_utc=None,
                geometry_version=None, cell_states=(),
            )
        snapshot, projected, accepted, generation = result
        return PilotPartialMoonphaseResponse(
            status="partial", selection_generation=generation,
            projected_items=projected, accepted_items=accepted,
            active_cell_count=snapshot.active_cell_count,
            start_utc=snapshot.start_utc, end_utc=snapshot.end_utc,
            geometry_version=snapshot.geometry_version,
            cell_states=tuple(CellSummary(
                slot_id=cell.slot_id, coordinates=cell.coordinates,
                frequency=cell.frequency, brightness=cell.brightness,
                observation_count=cell.observation_count,
            ) for cell in snapshot.cell_states),
        )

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
        "/v1/admin/jobs/{target_user_id}/{job_id}/finalize",
        response_model=SnapshotProjectResponse,
    )
    def finalize_admin_job(
        body: PilotJobFinalizeRequest,
        request: Request,
        target_user_id: str = Path(min_length=1, max_length=200),
        job_id: UUID = Path(),
        principal: PilotPrincipal = Depends(current_pilot_principal),
    ) -> SnapshotProjectResponse:
        _require_same_origin_mutation(request)
        _require_admin(principal)
        try:
            target, job = admin_jobs.find_target_job(
                app.state.pilot_identity_store, app.state.pilot_admin_job_store,
                target_user_id, job_id,
            )
            checkpoint = job.checkpoint if isinstance(job.checkpoint, dict) else {}
            request_ids = checkpoint.get("item_request_ids")
            completed = checkpoint.get("completed_item_orders")
            total = checkpoint.get("items_total")
            accepted_count = checkpoint.get("accepted_items")
            quarantined_count = checkpoint.get("quarantined_items")
            if (job.state != "completed" or checkpoint.get("phase") != "completed"
                    or not isinstance(total, int) or isinstance(total, bool) or total < 1
                    or not isinstance(request_ids, list) or len(request_ids) != total
                    or any(not isinstance(value, str) or not value for value in request_ids)
                    or len(set(request_ids)) != len(request_ids)
                    or not isinstance(accepted_count, int) or isinstance(accepted_count, bool)
                    or accepted_count < 0
                    or not isinstance(quarantined_count, int) or isinstance(quarantined_count, bool)
                    or quarantined_count < 0 or accepted_count + quarantined_count != total
                    or completed != list(range(total))):
                raise LookupError("completed local job is unavailable")
            aliases = []
            observed_quarantined = 0
            for native_request_id in request_ids:
                native_request = app.state.repository.get_request(target.tenant_id, native_request_id)
                items = native_request.get("items") if isinstance(native_request, dict) else None
                if (native_request is None or not isinstance(items, list) or len(items) != 1
                        or items[0].get("item_order") != 0):
                    raise LookupError("completed local job is unavailable")
                request_status = native_request["request"]["status"]
                item_status = items[0].get("item_status")
                if (item_status == "accepted" and request_status in {
                        "completed", "completed_with_errors",
                    }):
                    aliases.append((native_request_id, 0))
                elif item_status == "quarantined" and request_status == "quarantined":
                    observed_quarantined += 1
                else:
                    raise LookupError("completed local job is unavailable")
            if len(aliases) != accepted_count or observed_quarantined != quarantined_count:
                raise PilotAdminJobConflict("stored Native outcomes do not match the job checkpoint")
            if not aliases:
                raise PilotAdminJobConflict("completed job has no accepted Native aliases")
            if body.end_date < body.start_date:
                raise ValueError("date bounds must be increasing")
            start_utc, end_utc = utc_bounds_for_local_dates(
                body.start_date, body.end_date, body.timezone_name,
            )
            embedder = getattr(app.state, "qwen_embedder", None)
            if embedder is None:
                raise HTTPException(503, "approved native projection is not configured")
            selection = app.state.repository.get_active_import_selection(target.tenant_id)
            result = native_projection.project_selected_native_batch(
                app.state.repository,
                tenant_id=target.tenant_id,
                selection_generation=selection.generation if selection else None,
                replacement_aliases=tuple(aliases),
                start_utc=start_utc,
                end_utc=end_utc,
                timezone_name=body.timezone_name,
                embedding=embedder,
                meaning_vector_engine=engine,
                rights_manifest_bytes=getattr(app.state, "synthetic_rights_manifest", None),
                owner_local_rights_provider=owner_local_grant_provider(
                    getattr(app.state, "owner_local_rights_config", None),
                ),
            )
        except HTTPException:
            raise
        except (PermissionError, LookupError, PilotAdminJobError) as exc:
            raise _lookup_error(exc) from exc
        except ValueError as exc:
            raise HTTPException(422, "invalid local date range or job selection") from exc
        return SnapshotProjectResponse(
            stored_snapshot_id=result.stored_snapshot_id,
            replayed=result.replayed,
            summary=_snapshot_summary(result.stored_snapshot_id, result.snapshot),
        )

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
