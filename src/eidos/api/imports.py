"""Application adapter for the synthetic ``/v1/imports`` resource."""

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
from eidos.ingestion.upload_preflight import UploadPreflightLimits
from eidos.storage.repositories import RecordConflict


API_IMPORT_ROUTE = "/v1/imports"
LEGACY_SYNTHETIC_ROUTE = "/synthetic-fixture-imports"
ALLOWED_IMPORT_ROUTES = frozenset({API_IMPORT_ROUTE, LEGACY_SYNTHETIC_ROUTE})
SAFE_IMPORT_STATUSES = frozenset({
    "processing", "completed", "completed_with_errors", "failed", "cancelled",
    "deletion_pending", "deleted",
})
SAFE_JOB_STATES = frozenset({
    "queued", "running", "retryable_failed", "terminal_failed", "succeeded", "cancelled",
})
SAFE_ERROR_CATEGORIES = frozenset({
    "input_validation", "unsupported_content", "schema_validation", "consent",
    "storage", "transient_infrastructure", "permanent_processing",
})
SAFE_COUNT_KEYS = ("accepted", "rejected", "unsupported", "quarantined")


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

    def get_import_lifecycle(self, user_id: str, source_import_id: str) -> dict[str, Any] | None: ...

    def get_source_import(self, user_id: str, source_import_id: str) -> dict[str, Any] | None: ...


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
    if (
        status not in SAFE_IMPORT_STATUSES
        or not isinstance(source_import_id, str)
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
    return {
        "source_import_id": source_import_id,
        "status": status,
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
        if not isinstance(idempotency_key, str) or not idempotency_key:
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
        disposition = accepted.get("disposition")
        import_id = accepted.get("source_import_id")
        job_ids = accepted.get("job_ids")
        status = accepted.get("import_status")
        if (
            disposition not in {"new", "replay"}
            or not isinstance(import_id, str)
            or not isinstance(job_ids, list)
            or len(job_ids) != 1
            or not isinstance(job_ids[0], str)
            or status not in SAFE_IMPORT_STATUSES
        ):
            raise ValueError("INVALID_IMPORT_ACCEPTANCE_RESULT")
        if disposition == "replay":
            current_status = self.storage.get_import_status(principal.tenant_id, import_id)
            if current_status is None:
                return ApplicationResponse(404, {"error": "not_found"})
            if current_status.get("status") in {"deletion_pending", "deleted"}:
                # Do not read receipt metadata through a lifecycle fence. Return
                # only the already-safe status view; this is not an acceptance.
                return ApplicationResponse(200, _status_body(current_status))
        source_import = self.storage.get_source_import(principal.tenant_id, import_id)
        if not isinstance(source_import, Mapping):
            raise ValueError("IMPORT_RECEIPT_METADATA_UNAVAILABLE")
        consent_version = source_import.get("consent_version")
        schema_version = source_import.get("schema_version")
        if (
            not isinstance(consent_version, str) or not consent_version
            or not isinstance(schema_version, str) or not schema_version
        ):
            raise ValueError("IMPORT_RECEIPT_METADATA_UNAVAILABLE")
        lifecycle = self.storage.get_import_lifecycle(principal.tenant_id, import_id)
        if not isinstance(lifecycle, Mapping) or not isinstance(lifecycle.get("accepted_at"), datetime):
            raise ValueError("IMPORT_ACCEPTED_AT_UNAVAILABLE")
        accepted_at = lifecycle["accepted_at"]
        if accepted_at.tzinfo is None:
            raise ValueError("IMPORT_ACCEPTED_AT_UNAVAILABLE")
        accepted_at_value = accepted_at.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")
        return ApplicationResponse(202, {
            "source_import_id": import_id,
            "job_id": job_ids[0],
            "disposition": disposition,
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
