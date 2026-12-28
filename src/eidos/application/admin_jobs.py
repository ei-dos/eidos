"""Admin job registration and execution through the existing Native import path."""
from __future__ import annotations

import base64
import hashlib
from datetime import datetime, timezone
from pathlib import Path
from threading import Lock, RLock
from typing import Any
from uuid import UUID

from eidos.application.native_import import delete_import_request_item, import_native_exports
from eidos.application.source_policy import (
    E92_RIGHTS_MANIFEST_SHA256,
    E92_SOURCE_FILENAME,
    E92_SOURCE_SHA256,
    is_authorized_native_source,
)
from eidos.storage.admin_jobs import PilotAdminJobConflict, PilotAdminJobError
from eidos.storage.pilot_identity import (
    APPROVED_PILOT_PROFILE_ID,
    PILOT_ADMIN_TENANT_ID,
    PilotPrincipal,
)

_MAX_SOURCE_BYTES = 12_000
_IMPORT_INTENT = "eidos-v08-admin-job-v1"
_job_locks_guard = Lock()
_job_locks: dict[tuple[str, UUID], RLock] = {}


class PilotAdminJobRightsError(ValueError):
    """Pinned synthetic rights or bytes are unavailable for this job."""


def _job_lock(tenant_id: str, job_id: UUID) -> RLock:
    key = (tenant_id, job_id)
    with _job_locks_guard:
        return _job_locks.setdefault(key, RLock())


def _require_admin(principal: PilotPrincipal) -> None:
    if (principal.role != "developer_admin"
            or principal.tenant_id != PILOT_ADMIN_TENANT_ID
            or principal.profile_id != APPROVED_PILOT_PROFILE_ID):
        raise PermissionError("developer Admin permission required")


def register_import_job(
    identity_store: Any,
    job_store: Any,
    principal: PilotPrincipal,
    *,
    target_user_id: str,
    idempotency_key: str,
    filename: str,
    content: bytes,
    rights_manifest_bytes: bytes | None,
):
    """Resolve the issued target server-side and persist a replay-safe job."""
    _require_admin(principal)
    target = identity_store.resolve_issued_user(
        target_user_id, profile_id=APPROVED_PILOT_PROFILE_ID,
    )
    if target is None:
        raise LookupError("pilot user not found")
    if (not isinstance(filename, str) or filename in {".", ".."}
            or not filename or Path(filename).name != filename
            or "/" in filename or "\\" in filename):
        raise ValueError("filename must be a plain file name")
    if not isinstance(content, bytes) or not 1 <= len(content) <= _MAX_SOURCE_BYTES:
        raise ValueError("synthetic source size is outside the pilot job limit")
    source_digest = hashlib.sha256(content).hexdigest()
    if (filename != E92_SOURCE_FILENAME or source_digest != E92_SOURCE_SHA256
            or not is_authorized_native_source(
                rights_manifest_bytes,
                {"source_sha256": source_digest, "source_locator": filename + "#/0"},
            )):
        raise PilotAdminJobRightsError("approved synthetic source or rights are unavailable")
    request_digest = hashlib.sha256(
        f"{target.tenant_id}\0{target.profile_id}\0{idempotency_key}".encode("utf-8")
    ).hexdigest()[:32]
    request_id = f"eidos-v08-admin-{request_digest}"
    intent = {
        "kind": "native_import",
        "filename": filename,
        "content_base64": base64.b64encode(content).decode("ascii"),
        "source_sha256": source_digest,
        "rights_manifest_sha256": E92_RIGHTS_MANIFEST_SHA256,
        "request_id": request_id,
        "export_namespace": request_id,
        "import_intent": _IMPORT_INTENT,
    }
    job = job_store.register_job(
        tenant_id=target.tenant_id,
        profile_id=target.profile_id,
        idempotency_key=idempotency_key,
        intent=intent,
    )
    return target, job


def find_target_job(identity_store: Any, job_store: Any, target_user_id: str, job_id: UUID):
    target = identity_store.resolve_issued_user(
        target_user_id, profile_id=APPROVED_PILOT_PROFILE_ID,
    )
    if target is None:
        raise LookupError("pilot user not found")
    job = job_store.get_job(target.tenant_id, job_id)
    if job is None or job.profile_id != target.profile_id:
        raise LookupError("pilot job not found")
    return target, job


def recoverable_target_jobs(identity_store: Any, job_store: Any, target_user_id: str):
    """Resolve one issued target and find pending or expired-lease jobs to recover."""
    target = identity_store.resolve_issued_user(
        target_user_id, profile_id=APPROVED_PILOT_PROFILE_ID,
    )
    if target is None:
        raise LookupError("pilot user not found")
    now = datetime.now(timezone.utc)
    jobs = job_store.list_jobs(target.tenant_id, target.profile_id, limit=100)
    recoverable = tuple(
        job for job in jobs
        if job.state == "pending"
        or (job.state == "running" and job.lease_expires_at is not None
            and job.lease_expires_at.tzinfo is not None
            and job.lease_expires_at <= now)
    )
    return target, recoverable


def retry_target_job(identity_store: Any, job_store: Any, target_user_id: str, job_id: UUID):
    target = identity_store.resolve_issued_user(
        target_user_id, profile_id=APPROVED_PILOT_PROFILE_ID,
    )
    if target is None:
        raise LookupError("pilot user not found")
    with _job_lock(target.tenant_id, job_id):
        _target, job = find_target_job(identity_store, job_store, target_user_id, job_id)
        if job.state != "failed":
            raise PilotAdminJobConflict("only failed jobs can be retried")
        return target, job_store.retry_job(target.tenant_id, job_id)


def cancel_target_job(identity_store: Any, job_store: Any, target_user_id: str, job_id: UUID):
    target = identity_store.resolve_issued_user(
        target_user_id, profile_id=APPROVED_PILOT_PROFILE_ID,
    )
    if target is None:
        raise LookupError("pilot user not found")
    with _job_lock(target.tenant_id, job_id):
        _target, job = find_target_job(identity_store, job_store, target_user_id, job_id)
        if job.state not in {"pending", "failed"}:
            raise PilotAdminJobConflict("only pending or failed jobs can be cancelled")
        if not job_store.cancel_job(target.tenant_id, job_id):
            raise PilotAdminJobConflict("job is no longer cancellable")
        cancelled = job_store.get_job(target.tenant_id, job_id)
        if cancelled is None:
            raise LookupError("pilot job not found")
        return target, cancelled


def delete_target_job(
    identity_store: Any, job_store: Any, repository: Any,
    target_user_id: str, job_id: UUID,
):
    target = identity_store.resolve_issued_user(
        target_user_id, profile_id=APPROVED_PILOT_PROFILE_ID,
    )
    if target is None:
        raise LookupError("pilot user not found")
    with _job_lock(target.tenant_id, job_id):
        _target, job = find_target_job(identity_store, job_store, target_user_id, job_id)
        if job.state == "deleted":
            raise LookupError("pilot job not found")
        if job.state in {"pending", "running"}:
            raise PilotAdminJobConflict("pending or running jobs cannot be deleted")
        request_id = job.intent.get("request_id") if isinstance(job.intent, dict) else None
        if not isinstance(request_id, str) or not request_id:
            raise PilotAdminJobConflict("job request identity is unavailable for safe deletion")
        try:
            while True:
                request = repository.get_request(target.tenant_id, request_id)
                items = request.get("items") if isinstance(request, dict) else None
                if not items:
                    break
                item_order = items[0].get("item_order") if isinstance(items[0], dict) else None
                if not isinstance(item_order, int) or isinstance(item_order, bool) or item_order < 0:
                    raise PilotAdminJobConflict("Native request item identity is invalid")
                try:
                    delete_import_request_item(
                        repository, tenant_id=target.tenant_id,
                        request_id=request_id, item_order=item_order,
                    )
                except LookupError:
                    # A prior idempotent lifecycle pass may have removed this alias.
                    if _request_item_exists(repository, target.tenant_id, request_id, item_order):
                        raise
                    continue
                if _request_item_exists(repository, target.tenant_id, request_id, item_order):
                    raise PilotAdminJobConflict("Native result revocation did not remove the item")
        except PilotAdminJobConflict:
            raise
        except (RuntimeError, ValueError) as exc:
            raise PilotAdminJobConflict("Native result revocation must be retried") from exc
        if not job_store.delete_job(target.tenant_id, job_id):
            raise LookupError("pilot job not found")


def _request_item_exists(repository: Any, tenant_id: str, request_id: str, item_order: int) -> bool:
    latest = repository.get_request(tenant_id, request_id)
    items = latest.get("items", []) if isinstance(latest, dict) else []
    return any(item.get("item_order") == item_order for item in items if isinstance(item, dict))


def run_import_job(
    job_store: Any, repository: Any, tenant_id: str, job_id: UUID,
    rights_manifest_bytes: bytes | None,
) -> None:
    """Serialize local job execution against retry/cancel/delete operations."""
    with _job_lock(tenant_id, job_id):
        _run_import_job_locked(job_store, repository, tenant_id, job_id, rights_manifest_bytes)


def _run_import_job_locked(
    job_store: Any, repository: Any, tenant_id: str, job_id: UUID,
    rights_manifest_bytes: bytes | None,
) -> None:
    """Run one durable Native import with a lease and resumable checkpoint."""
    try:
        job = job_store.claim_job(tenant_id, job_id)
    except PilotAdminJobError:
        return
    lease_token = job.lease_token
    if lease_token is None:
        return
    try:
        intent = job.intent
        if intent.get("kind") != "native_import":
            raise ValueError("unsupported pilot job kind")
        filename = intent.get("filename")
        encoded = intent.get("content_base64")
        request_id = intent.get("request_id")
        export_namespace = intent.get("export_namespace")
        if (not isinstance(filename, str) or filename in {".", ".."}
                or Path(filename).name != filename
                or not isinstance(encoded, str) or not isinstance(request_id, str)
                or not isinstance(export_namespace, str)
                or intent.get("import_intent") != _IMPORT_INTENT):
            raise ValueError("stored pilot job intent is invalid")
        content = base64.b64decode(encoded, validate=True)
        if not 1 <= len(content) <= _MAX_SOURCE_BYTES:
            raise ValueError("stored pilot source is outside the job limit")
        source_digest = hashlib.sha256(content).hexdigest()
        if (filename != E92_SOURCE_FILENAME
                or source_digest != E92_SOURCE_SHA256
                or intent.get("source_sha256") != E92_SOURCE_SHA256
                or intent.get("rights_manifest_sha256") != E92_RIGHTS_MANIFEST_SHA256
                or not is_authorized_native_source(
                    rights_manifest_bytes,
                    {"source_sha256": source_digest, "source_locator": filename + "#/0"},
                )):
            raise PilotAdminJobRightsError("approved synthetic source or rights are unavailable")
        job_store.save_checkpoint(
            tenant_id, job_id, {"phase": "native_import", "items_total": 1,
                                "items_completed": 0}, lease_token=lease_token,
        )
        result = import_native_exports(
            [(filename, content)],
            export_namespace=export_namespace,
            tenant_id=tenant_id,
            request_id=request_id,
            repository=repository,
            import_intent=_IMPORT_INTENT,
        )
        job_store.save_checkpoint(
            tenant_id, job_id,
            {"phase": "completed", "items_total": len(result.outcomes),
             "items_completed": len(result.outcomes),
             "request_status": result.request.status,
             "accepted_items": sum(
                 outcome.item_outcome in {"accepted", "duplicate"}
                 for outcome in result.outcomes
             ),
             "quarantined_items": sum(
                 outcome.item_outcome == "quarantined" for outcome in result.outcomes
             )},
            lease_token=lease_token,
        )
        job_store.complete_job(tenant_id, job_id, lease_token)
    except PilotAdminJobConflict:
        # A concurrent cancellation or lease replacement fences this worker.
        return
    except PilotAdminJobRightsError:
        try:
            job_store.fail_job(tenant_id, job_id, lease_token, "rights_unavailable")
        except PilotAdminJobConflict:
            pass
    except Exception:
        try:
            job_store.fail_job(tenant_id, job_id, lease_token, "native_import_failed")
        except PilotAdminJobConflict:
            pass
