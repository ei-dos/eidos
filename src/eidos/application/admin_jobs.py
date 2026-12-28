"""Admin job registration and execution through the existing Native import path."""
from __future__ import annotations

import base64
import hashlib
import re
from datetime import datetime, timezone
from pathlib import Path
from threading import Lock, RLock
from typing import Any
from uuid import UUID

from eidos.application.native_import import (
    delete_import_request_item,
    import_native_prepared_item,
    prepare_native_export_items,
)
from eidos.application.source_policy import (
    E101_RIGHTS_MANIFEST_SHA256,
    E101_SOURCES,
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
_MAX_LOCAL_SOURCE_BYTES = 16_000_000
_IMPORT_INTENT = "eidos-v08-admin-job-v1"
_job_locks_guard = Lock()
_job_locks: dict[tuple[str, UUID], RLock] = {}


class PilotAdminJobRightsError(ValueError):
    """Pinned synthetic rights or bytes are unavailable for this job."""


def _job_lock(tenant_id: str, job_id: UUID) -> RLock:
    key = (tenant_id, job_id)
    with _job_locks_guard:
        return _job_locks.setdefault(key, RLock())


def _item_request_id(request_id: str, item_order: int) -> str:
    return f"{request_id}-item-{item_order:04d}"


def _request_id(target: Any, idempotency_key: str) -> str:
    digest = hashlib.sha256(
        f"{target.tenant_id}\0{target.profile_id}\0{idempotency_key}".encode("utf-8")
    ).hexdigest()[:32]
    return f"eidos-v08-admin-{digest}"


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
    """Preserve the accepted single-file Admin contract."""
    return register_import_job_files(
        identity_store, job_store, principal, target_user_id=target_user_id,
        idempotency_key=idempotency_key, files=((filename, content),),
        rights_manifest_bytes=rights_manifest_bytes,
    )


def register_import_job_files(
    identity_store: Any, job_store: Any, principal: PilotPrincipal, *,
    target_user_id: str, idempotency_key: str,
    files: tuple[tuple[str, bytes], ...], rights_manifest_bytes: bytes | None,
):
    """Register only pinned synthetic files through one resumable Native job."""
    _require_admin(principal)
    target = identity_store.resolve_issued_user(
        target_user_id, profile_id=APPROVED_PILOT_PROFILE_ID,
    )
    if target is None:
        raise LookupError("pilot user not found")
    if not isinstance(files, tuple) or len(files) not in {1, 2}:
        raise ValueError("only pinned synthetic file sets are available")
    records = []
    for filename, content in files:
        if (not isinstance(filename, str) or filename in {".", ".."}
                or not filename or Path(filename).name != filename
                or "/" in filename or "\\" in filename):
            raise ValueError("filename must be a plain file name")
        if not isinstance(content, bytes) or not 1 <= len(content) <= _MAX_SOURCE_BYTES:
            raise ValueError("synthetic source size is outside the pilot job limit")
        records.append({
            "filename": filename,
            "content_base64": base64.b64encode(content).decode("ascii"),
            "source_sha256": hashlib.sha256(content).hexdigest(),
        })
    rights_digest = (
        hashlib.sha256(rights_manifest_bytes).hexdigest()
        if isinstance(rights_manifest_bytes, bytes) else None
    )
    approved = (
        len(records) == 1
        and records[0]["filename"] == E92_SOURCE_FILENAME
        and records[0]["source_sha256"] == E92_SOURCE_SHA256
        and rights_digest == E92_RIGHTS_MANIFEST_SHA256
    ) or (
        len(records) == len(E101_SOURCES)
        and {row["filename"]: row["source_sha256"] for row in records} == E101_SOURCES
        and rights_digest == E101_RIGHTS_MANIFEST_SHA256
    )
    if not approved or any(not is_authorized_native_source(
        rights_manifest_bytes,
        {"source_sha256": row["source_sha256"],
         "source_locator": row["filename"] + "#/0"},
    ) for row in records):
        raise PilotAdminJobRightsError("approved synthetic source or rights are unavailable")
    request_id = _request_id(target, idempotency_key)
    intent = {
        "kind": "native_import",
        "request_id": request_id,
        "export_namespace": request_id,
        "import_intent": _IMPORT_INTENT,
    }
    if len(records) == 1:
        intent.update(records[0])
        intent["rights_manifest_sha256"] = E92_RIGHTS_MANIFEST_SHA256
    else:
        intent["kind"] = "native_import_batch"
        intent["files"] = records
        intent["rights_manifest_sha256"] = E101_RIGHTS_MANIFEST_SHA256
    job = job_store.register_job(
        tenant_id=target.tenant_id,
        profile_id=target.profile_id,
        idempotency_key=idempotency_key,
        intent=intent,
    )
    return target, job


def register_local_import_job(
    identity_store: Any, job_store: Any, principal: PilotPrincipal, *,
    target_user_id: str, idempotency_key: str,
    approved_sources: tuple[tuple[str, str], tuple[str, str]],
    rights_manifest_sha256: str,
):
    """Register metadata only; the private runner must recheck rights before opening files.

    This entry point is intentionally absent from the HTTP API. No path or source
    bytes are placed in the durable intent.
    """
    _require_admin(principal)
    target = identity_store.resolve_issued_user(
        target_user_id, profile_id=APPROVED_PILOT_PROFILE_ID,
    )
    if target is None:
        raise LookupError("pilot user not found")
    if (not isinstance(approved_sources, tuple) or len(approved_sources) != 2
            or not isinstance(rights_manifest_sha256, str)
            or not re.fullmatch(r"[0-9a-f]{64}", rights_manifest_sha256)):
        raise PilotAdminJobRightsError("approved local source metadata is unavailable")
    records = []
    for source_id, digest in approved_sources:
        if (not isinstance(source_id, str) or not source_id.strip()
                or not isinstance(digest, str) or not re.fullmatch(r"[0-9a-f]{64}", digest)):
            raise PilotAdminJobRightsError("approved local source metadata is invalid")
        records.append({"source_id": source_id, "source_sha256": digest})
    if len({row["source_id"] for row in records}) != 2:
        raise PilotAdminJobRightsError("approved local source IDs are not distinct")
    request_id = _request_id(target, idempotency_key)
    job = job_store.register_job(
        tenant_id=target.tenant_id,
        profile_id=target.profile_id,
        idempotency_key=idempotency_key,
        intent={
            "kind": "native_local_import",
            "files": records,
            "rights_manifest_sha256": rights_manifest_sha256,
            "request_id": request_id,
            "export_namespace": request_id,
            "import_intent": _IMPORT_INTENT,
        },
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
        request_ids = job.checkpoint.get("item_request_ids") if isinstance(job.checkpoint, dict) else None
        if request_ids is None:
            request_ids = [request_id]
        if (not isinstance(request_ids, list)
                or any(not isinstance(value, str) or not value for value in request_ids)
                or len(set(request_ids)) != len(request_ids)):
            raise PilotAdminJobConflict("Native batch request identities are invalid")
        try:
            for native_request_id in request_ids:
                while True:
                    request = repository.get_request(target.tenant_id, native_request_id)
                    items = request.get("items") if isinstance(request, dict) else None
                    if not items:
                        break
                    item_order = items[0].get("item_order") if isinstance(items[0], dict) else None
                    if not isinstance(item_order, int) or isinstance(item_order, bool) or item_order < 0:
                        raise PilotAdminJobConflict("Native request item identity is invalid")
                    try:
                        delete_import_request_item(
                            repository, tenant_id=target.tenant_id,
                            request_id=native_request_id, item_order=item_order,
                        )
                    except LookupError:
                        # A prior idempotent lifecycle pass may have removed this alias.
                        if _request_item_exists(
                            repository, target.tenant_id, native_request_id, item_order,
                        ):
                            raise
                        continue
                    if _request_item_exists(
                        repository, target.tenant_id, native_request_id, item_order,
                    ):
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


def run_local_import_job(
    job_store: Any, repository: Any, tenant_id: str, job_id: UUID,
    source_loader: Any | None,
) -> None:
    """Run a local job only through a callback that rechecks private rights first."""
    with _job_lock(tenant_id, job_id):
        _run_import_job_locked(
            job_store, repository, tenant_id, job_id, None,
            local_source_loader=source_loader,
        )


def _run_import_job_locked(
    job_store: Any, repository: Any, tenant_id: str, job_id: UUID,
    rights_manifest_bytes: bytes | None,
    *, local_source_loader: Any | None = None,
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
        if intent.get("kind") not in {"native_import", "native_import_batch", "native_local_import"}:
            raise ValueError("unsupported pilot job kind")
        request_id = intent.get("request_id")
        export_namespace = intent.get("export_namespace")
        if (not isinstance(request_id, str)
                or not isinstance(export_namespace, str)
                or intent.get("import_intent") != _IMPORT_INTENT):
            raise ValueError("stored pilot job intent is invalid")
        if intent["kind"] == "native_local_import":
            records = intent.get("files")
            if (local_source_loader is None or not callable(local_source_loader)
                    or not isinstance(records, list) or len(records) != 2):
                raise PilotAdminJobRightsError("approved local source loader is unavailable")
            current_rights_digest, loaded = local_source_loader()
            if current_rights_digest != intent.get("rights_manifest_sha256"):
                raise PilotAdminJobRightsError("approved local rights changed")
            if not isinstance(loaded, tuple) or len(loaded) != 2:
                raise PilotAdminJobRightsError("approved local source set changed")
            exports = []
            for record, loaded_file in zip(records, loaded, strict=True):
                if (not isinstance(record, dict) or not isinstance(loaded_file, tuple)
                        or len(loaded_file) != 2):
                    raise PilotAdminJobRightsError("approved local source set changed")
                source_id, content = loaded_file
                if (source_id != record.get("source_id") or not isinstance(content, bytes)
                        or not 1 <= len(content) <= _MAX_LOCAL_SOURCE_BYTES
                        or hashlib.sha256(content).hexdigest() != record.get("source_sha256")):
                    raise PilotAdminJobRightsError("approved local source bytes changed")
                exports.append((source_id, content))
            if not isinstance(intent.get("rights_manifest_sha256"), str):
                raise PilotAdminJobRightsError("approved local rights are unavailable")
        else:
            is_batch = intent["kind"] == "native_import_batch"
            records = intent.get("files") if is_batch else [intent]
            approved_sources = E101_SOURCES if is_batch else {E92_SOURCE_FILENAME: E92_SOURCE_SHA256}
            expected_rights = E101_RIGHTS_MANIFEST_SHA256 if is_batch else E92_RIGHTS_MANIFEST_SHA256
            rights_digest = (
                hashlib.sha256(rights_manifest_bytes).hexdigest()
                if isinstance(rights_manifest_bytes, bytes) else None
            )
            if (not isinstance(records, list) or len(records) != len(approved_sources)
                    or intent.get("rights_manifest_sha256") != expected_rights
                    or rights_digest != expected_rights):
                raise PilotAdminJobRightsError("approved synthetic source or rights are unavailable")
            exports = []
            for record in records:
                if not isinstance(record, dict):
                    raise ValueError("stored pilot source record is invalid")
                filename, encoded = record.get("filename"), record.get("content_base64")
                if (not isinstance(filename, str) or filename not in approved_sources
                        or not isinstance(encoded, str)):
                    raise PilotAdminJobRightsError("approved synthetic source or rights are unavailable")
                content = base64.b64decode(encoded, validate=True)
                source_digest = hashlib.sha256(content).hexdigest()
                if (not 1 <= len(content) <= _MAX_SOURCE_BYTES
                        or source_digest != approved_sources[filename]
                        or record.get("source_sha256") != source_digest
                        or not is_authorized_native_source(
                            rights_manifest_bytes,
                            {"source_sha256": source_digest, "source_locator": filename + "#/0"},
                        )):
                    raise PilotAdminJobRightsError("approved synthetic source or rights are unavailable")
                exports.append((filename, content))
            if len({filename for filename, _ in exports}) != len(approved_sources):
                raise PilotAdminJobRightsError("approved synthetic source or rights are unavailable")
        batch, native_items = prepare_native_export_items(
            exports, export_namespace=export_namespace,
            import_intent=_IMPORT_INTENT,
        )
        item_request_ids = [
            _item_request_id(request_id, item_order) for item_order in range(len(native_items))
        ]
        checkpoint = job.checkpoint if isinstance(job.checkpoint, dict) else {}
        saved_request_ids = checkpoint.get("item_request_ids")
        if saved_request_ids is not None and saved_request_ids != item_request_ids:
            raise ValueError("stored Native batch request identities do not match the source")
        completed_item_orders = checkpoint.get("completed_item_orders", [])
        if (not isinstance(completed_item_orders, list)
                or any(not isinstance(order, int) or isinstance(order, bool)
                       or order < 0 or order >= len(native_items)
                       for order in completed_item_orders)
                or len(set(completed_item_orders)) != len(completed_item_orders)):
            raise ValueError("stored Native batch checkpoint is invalid")
        completed = set(completed_item_orders)
        accepted_items = checkpoint.get("accepted_items", 0)
        quarantined_items = checkpoint.get("quarantined_items", 0)
        if (not isinstance(accepted_items, int) or isinstance(accepted_items, bool)
                or accepted_items < 0 or not isinstance(quarantined_items, int)
                or isinstance(quarantined_items, bool) or quarantined_items < 0):
            raise ValueError("stored Native batch progress is invalid")
        for item_order in sorted(completed):
            status = repository.get_request_item_status(
                tenant_id, item_request_ids[item_order], 0,
            )
            if status is None or status.item_outcome not in {
                "accepted", "duplicate", "quarantined",
            }:
                raise RuntimeError("checkpointed Native item is no longer available")

        def save_progress(phase: str) -> None:
            job_store.save_checkpoint(
                tenant_id, job_id,
                {
                    "phase": phase,
                    "items_total": len(native_items),
                    "items_completed": len(completed),
                    "completed_item_orders": sorted(completed),
                    "item_request_ids": item_request_ids,
                    "request_status": (
                        "completed_with_errors" if accepted_items and quarantined_items
                        else "completed" if accepted_items else "quarantined"
                    ) if completed else None,
                    "accepted_items": accepted_items,
                    "quarantined_items": quarantined_items,
                },
                lease_token=lease_token,
            )

        save_progress("native_import")
        for item_order, (native_item, parser_outcome) in enumerate(
            zip(native_items, batch.outcomes, strict=True)
        ):
            if item_order in completed:
                continue
            result = import_native_prepared_item(
                native_item, parser_outcome,
                tenant_id=tenant_id,
                request_id=item_request_ids[item_order],
                repository=repository,
            )
            item_outcome = result.outcomes[0].item_outcome
            if item_outcome in {"accepted", "duplicate"}:
                accepted_items += 1
            elif item_outcome == "quarantined":
                quarantined_items += 1
            else:
                raise RuntimeError("Native batch item returned an unknown status")
            completed.add(item_order)
            save_progress("native_import")
        job_store.save_checkpoint(
            tenant_id, job_id, {
                **job.checkpoint,
                "phase": "completed",
                "items_total": len(native_items),
                "items_completed": len(completed),
                "completed_item_orders": sorted(completed),
                "item_request_ids": item_request_ids,
                "request_status": (
                    "completed_with_errors" if accepted_items and quarantined_items
                    else "completed" if accepted_items else "quarantined"
                ),
                "accepted_items": accepted_items,
                "quarantined_items": quarantined_items,
            }, lease_token=lease_token,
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
