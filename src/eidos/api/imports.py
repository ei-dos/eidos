"""Application adapter for the synthetic ``/v1/imports`` resource.

The storage status contract exposes safe error categories but has no warning or
retryability fields; this adapter intentionally does not invent or return them.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Protocol

from eidos.ingestion.synthetic_import_coordinator import (
    ConsentVerifier,
    SyntheticAdapter,
    TrustedPrincipal,
    accept_synthetic_upload,
)
from eidos.ingestion.synthetic import ImportFormatError
from eidos.ingestion.upload_preflight import UploadPreflightLimits, UploadPreflightRejected
from eidos.storage.repositories import RecordConflict, RecordNotFound, StorageValidationError


API_IMPORT_ROUTE = "/v1/imports"
API_IMPORT_CANCEL_ROUTE = "/v1/imports/{id}/cancel"
LEGACY_SYNTHETIC_ROUTE = "/synthetic-fixture-imports"
ALLOWED_IMPORT_ROUTES = frozenset({API_IMPORT_ROUTE, LEGACY_SYNTHETIC_ROUTE})
SAFE_IMPORT_STATUSES = frozenset({
    "created", "validating", "processing", "completed", "completed_with_errors", "failed", "cancelled",
    "deletion_pending", "deleted",
})
SAFE_RECEIPT_STATUSES = frozenset({
    "created", "validating", "processing", "completed", "completed_with_errors", "failed", "cancelled",
})
SAFE_JOB_STATES = frozenset({
    "queued", "running", "retryable_failed", "terminal_failed", "succeeded", "cancelled",
})
SAFE_ERROR_CATEGORIES = frozenset({
    "input_validation", "unsupported_content", "schema_validation", "consent",
    "storage", "transient_infrastructure", "permanent_processing",
})
SAFE_COUNT_KEYS = ("accepted", "rejected", "unsupported", "quarantined")
SIZE_LIMIT_ERROR_CODES = frozenset({
    "ARCHIVE_SIZE_LIMIT_EXCEEDED",
    "ARCHIVE_MEMBER_SIZE_LIMIT_EXCEEDED",
    "ARCHIVE_TOTAL_SIZE_LIMIT_EXCEEDED",
    "SYNTHETIC_METADATA_KEY_TOO_LARGE",
    "SYNTHETIC_EXPORT_DATA_TOO_LARGE",
})


@dataclass(frozen=True)
class ApplicationResponse:
    status_code: int
    body: Mapping[str, Any]


class ImportStorage(Protocol):
    """Tenant-scoped repository operations used by the application adapter."""

    def accept_import_and_enqueue_jobs(
        self, user_id: str, record: Mapping[str, Any], *, route: str,
        request_idempotency_key: str, jobs: list[Mapping[str, Any]],
    ) -> dict[str, Any]: ...

    def get_import_status(self, user_id: str, source_import_id: str) -> dict[str, Any] | None: ...

    def cancel_source_import(
        self, user_id: str, source_import_id: str, *, idempotency_key: str, route: str,
    ) -> dict[str, Any]: ...

    def get_import_acceptance_receipt(
        self, user_id: str, source_import_id: str
    ) -> dict[str, Any] | None: ...


class _TrustedPrincipalResolver:
    """Adapt an already trusted principal to the legacy coordinator port."""

    def __init__(self, principal: TrustedPrincipal) -> None:
        self.principal = principal

    def resolve(self, _trusted_context: object) -> TrustedPrincipal:
        return self.principal


def _status_body(record: Mapping[str, Any]) -> dict[str, Any]:
    status = record.get("status")
    counts = record.get("counts")
    job_states = record.get("job_state_counts")
    categories = record.get("safe_error_categories")
    source_import_id = record.get("source_import_id")
    updated_at = record.get("updated_at")
    if (
        status not in SAFE_IMPORT_STATUSES
        or not isinstance(source_import_id, str)
        or not isinstance(updated_at, datetime)
        or updated_at.utcoffset() is None
        or not isinstance(counts, Mapping)
        or not isinstance(job_states, Mapping)
        or not isinstance(categories, list)
    ):
        raise ValueError("INVALID_SAFE_IMPORT_STATUS")
    safe_counts = {key: counts.get(key) for key in SAFE_COUNT_KEYS}
    safe_states = {key: job_states.get(key) for key in sorted(SAFE_JOB_STATES)}
    if any(not isinstance(value, int) or isinstance(value, bool) or value < 0
           for value in (*safe_counts.values(), *safe_states.values())):
        raise ValueError("INVALID_SAFE_IMPORT_STATUS")
    if any(not isinstance(category, str) for category in categories):
        raise ValueError("INVALID_SAFE_IMPORT_STATUS")
    updated_at_value = updated_at.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")
    return {
        "source_import_id": source_import_id,
        "status": status,
        "updated_at": updated_at_value,
        "counts": safe_counts,
        "job_state_counts": safe_states,
        "safe_error_categories": sorted(set(categories) & SAFE_ERROR_CATEGORIES),
    }


class ImportApplication:
    """Compose synthetic upload acceptance and tenant-scoped status lookup."""

    def __init__(
        self,
        *,
        consent_verifier: ConsentVerifier,
        adapter: SyntheticAdapter,
        storage: ImportStorage,
        preflight_limits: UploadPreflightLimits,
    ) -> None:
        self.consent_verifier = consent_verifier
        self.adapter = adapter
        self.storage = storage
        self.preflight_limits = preflight_limits

    def post_import(
        self,
        archive_bytes: bytes,
        *,
        principal: TrustedPrincipal,
        idempotency_key: str,
    ) -> ApplicationResponse:
        """Return an allowlisted acceptance receipt; never accept tenant from body."""
        if not isinstance(principal, TrustedPrincipal) or not principal.authenticated or not principal.tenant_id:
            return ApplicationResponse(401, {"error": "principal_required"})
        if not isinstance(idempotency_key, str) or not idempotency_key or len(idempotency_key) > 256:
            return ApplicationResponse(400, {"error": "input_validation"})
        try:
            accepted = accept_synthetic_upload(
                archive_bytes,
                trusted_host_context=principal,
                idempotency_key=idempotency_key,
                principal_resolver=_TrustedPrincipalResolver(principal),
                consent_verifier=self.consent_verifier,
                adapter=self.adapter,
                storage=self.storage,
                preflight_limits=self.preflight_limits,
                route=API_IMPORT_ROUTE,
            )
        except RecordConflict as error:
            if str(error) == "IDEMPOTENCY_KEY_REUSED_WITH_DIFFERENT_REQUEST":
                return ApplicationResponse(409, {"error": "idempotency_conflict"})
            raise
        except UploadPreflightRejected as error:
            if any(code in SIZE_LIMIT_ERROR_CODES for code in error.error_codes):
                return ApplicationResponse(413, {
                    "error": "payload_too_large",
                    "retryable": False,
                    "user_action": "reduce_upload_size",
                })
            return ApplicationResponse(422, {
                "error": "invalid_or_unsupported_input",
                "retryable": False,
                "user_action": "check_archive_format_and_integrity",
            })
        except ImportFormatError as error:
            if error.code in SIZE_LIMIT_ERROR_CODES:
                return ApplicationResponse(413, {
                    "error": "payload_too_large",
                    "retryable": False,
                    "user_action": "reduce_upload_size",
                })
            return ApplicationResponse(422, {
                "error": "invalid_or_unsupported_input",
                "retryable": False,
                "user_action": "check_archive_format_and_integrity",
            })
        import_id = accepted.get("source_import_id")
        if accepted.get("disposition") not in {"new", "replay"} or not isinstance(import_id, str):
            raise ValueError("INVALID_IMPORT_ACCEPTANCE_RESULT")
        receipt = self.storage.get_import_acceptance_receipt(principal.tenant_id, import_id)
        if not isinstance(receipt, Mapping):
            return ApplicationResponse(404, {"error": "not_found"})
        receipt_import_id = receipt.get("source_import_id")
        job_id = receipt.get("job_id")
        status = receipt.get("status")
        consent_version = receipt.get("consent_version")
        schema_version = receipt.get("schema_version")
        accepted_at = receipt.get("accepted_at")
        if (
            receipt_import_id != import_id
            or not isinstance(job_id, str)
            or status not in SAFE_RECEIPT_STATUSES
            or not isinstance(consent_version, str) or not consent_version
            or not isinstance(schema_version, str) or not schema_version
            or not isinstance(accepted_at, datetime)
            or accepted_at.tzinfo is None
        ):
            return ApplicationResponse(404, {"error": "not_found"})
        accepted_at_value = accepted_at.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")
        return ApplicationResponse(202, {
            "source_import_id": receipt_import_id,
            "job_id": job_id,
            "status": status,
            "consent_version": consent_version,
            "accepted_at": accepted_at_value,
            "schema_version": schema_version,
        })

    def get_import(self, source_import_id: str, *, principal: TrustedPrincipal) -> ApplicationResponse:
        """Project only tenant-scoped status, counts, states, and safe categories."""
        if not isinstance(principal, TrustedPrincipal) or not principal.authenticated or not principal.tenant_id:
            return ApplicationResponse(401, {"error": "principal_required"})
        record = self.storage.get_import_status(principal.tenant_id, source_import_id)
        if record is None:
            return ApplicationResponse(404, {"error": "not_found"})
        return ApplicationResponse(200, _status_body(record))

    def post_cancel_import(
        self, source_import_id: str, *, principal: TrustedPrincipal, idempotency_key: str
    ) -> ApplicationResponse:
        """Cancel one tenant-owned import without purging its accepted content."""
        if not isinstance(principal, TrustedPrincipal) or not principal.authenticated or not principal.tenant_id:
            return ApplicationResponse(401, {"error": "principal_required"})
        if not isinstance(source_import_id, str) or not source_import_id:
            return ApplicationResponse(404, {"error": "not_found"})
        if not isinstance(idempotency_key, str) or not idempotency_key or len(idempotency_key) > 256:
            return ApplicationResponse(400, {"error": "input_validation"})
        try:
            result = self.storage.cancel_source_import(
                principal.tenant_id,
                source_import_id,
                idempotency_key=idempotency_key,
                route=API_IMPORT_CANCEL_ROUTE,
            )
        except RecordConflict as error:
            if str(error) == "IDEMPOTENCY_KEY_REUSED_WITH_DIFFERENT_REQUEST":
                return ApplicationResponse(409, {"error": "idempotency_conflict"})
            raise
        except RecordNotFound:
            return ApplicationResponse(404, {"error": "not_found"})
        except StorageValidationError:
            return ApplicationResponse(404, {"error": "not_found"})

        status = result.get("status")
        updated_at = result.get("updated_at")
        if (
            result.get("source_import_id") != source_import_id
            or status not in SAFE_IMPORT_STATUSES
            or not isinstance(updated_at, datetime)
            or updated_at.tzinfo is None
        ):
            return ApplicationResponse(404, {"error": "not_found"})
        return ApplicationResponse(200, {
            "source_import_id": source_import_id,
            "status": status,
            "updated_at": updated_at.astimezone(timezone.utc).isoformat().replace("+00:00", "Z"),
        })
