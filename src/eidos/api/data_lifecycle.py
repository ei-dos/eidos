"""Synthetic-only application boundary for tenant-wide data deletion lifecycle."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
import hashlib
import json
from typing import Any, Protocol

from eidos.api.imports import ApplicationResponse
from eidos.ingestion.synthetic_import_coordinator import TrustedPrincipal
from eidos.storage.repositories import RecordConflict, RecordNotFound, StorageValidationError


DELETE_DATA_ROUTE = "/v1/data"
REACTIVATION_ROUTE = "/v1/data/reactivation"


class DataLifecycleStorage(Protocol):
    def begin_tenant_deletion(self, user_id: str, *, idempotency_key: str, request_digest: str) -> dict[str, Any]: ...
    def get_tenant_deletion(self, user_id: str) -> dict[str, Any] | None: ...
    def reactivate_tenant(
        self, user_id: str, *, consent_record_id: str, consent_version: str,
        consent_scope_ids: Sequence[str], idempotency_key: str, request_digest: str,
        authenticated: bool,
    ) -> dict[str, Any]: ...


class VersionedConsentVerifier(Protocol):
    def verify_fresh(self, principal: TrustedPrincipal, consent: Mapping[str, Any]) -> Mapping[str, Any] | None: ...


def _digest(value: Mapping[str, Any]) -> str:
    try:
        encoded = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    except (TypeError, ValueError):
        raise ValueError("INVALID_CANONICAL_REQUEST") from None
    return hashlib.sha256(encoded).hexdigest()


def _principal_ok(principal: TrustedPrincipal) -> bool:
    return isinstance(principal, TrustedPrincipal) and principal.authenticated and bool(principal.tenant_id)


class DataLifecycleApplication:
    """Expose fixed, content-free API semantics over tenant-scoped storage ports."""

    def __init__(self, *, storage: DataLifecycleStorage, consent_verifier: VersionedConsentVerifier) -> None:
        self.storage = storage
        self.consent_verifier = consent_verifier

    def delete_data(self, *, principal: TrustedPrincipal, idempotency_key: str) -> ApplicationResponse:
        if not _principal_ok(principal):
            return ApplicationResponse(401, {"error": "principal_required"})
        if not isinstance(idempotency_key, str) or not idempotency_key.strip() or len(idempotency_key) > 256:
            return ApplicationResponse(400, {"error": "input_validation"})
        result = self.storage.begin_tenant_deletion(
            principal.tenant_id, idempotency_key=idempotency_key,
            request_digest=_digest({"method": "DELETE", "route": DELETE_DATA_ROUTE}),
        )
        if result.get("state") == "pending" and isinstance(result.get("operation_id"), str):
            return ApplicationResponse(202, {"operation_id": result["operation_id"], "state": "pending"})
        return ApplicationResponse(204, {})

    def get_deletion_status(self, *, principal: TrustedPrincipal, operation_id: str) -> ApplicationResponse:
        if not _principal_ok(principal):
            return ApplicationResponse(401, {"error": "principal_required"})
        if not isinstance(operation_id, str) or not operation_id:
            return ApplicationResponse(404, {"error": "not_found"})
        result = self.storage.get_tenant_deletion(principal.tenant_id)
        if not isinstance(result, Mapping) or result.get("operation_id") != operation_id:
            return ApplicationResponse(404, {"error": "not_found"})
        return ApplicationResponse(202, {"operation_id": operation_id, "state": "pending"})

    def reactivate_data(
        self, *, principal: TrustedPrincipal, idempotency_key: str, consent: Mapping[str, Any]
    ) -> ApplicationResponse:
        if not _principal_ok(principal):
            return ApplicationResponse(401, {"error": "principal_required"})
        if not isinstance(idempotency_key, str) or not idempotency_key.strip() or len(idempotency_key) > 256:
            return ApplicationResponse(400, {"error": "input_validation"})
        if not isinstance(consent, Mapping):
            return ApplicationResponse(422, {"error": "consent_required"})
        try:
            verified = self.consent_verifier.verify_fresh(principal, consent)
        except (ValueError, PermissionError):
            verified = None
        if not isinstance(verified, Mapping):
            return ApplicationResponse(422, {"error": "consent_required"})
        try:
            request_digest = _digest({
                "method": "POST", "route": REACTIVATION_ROUTE, "consent": dict(consent)
            })
        except ValueError:
            return ApplicationResponse(422, {"error": "consent_required"})
        try:
            result = self.storage.reactivate_tenant(
                principal.tenant_id,
                consent_record_id=verified["consent_record_id"],
                consent_version=verified["consent_version"],
                consent_scope_ids=verified["consent_scope_ids"],
                idempotency_key=idempotency_key,
                request_digest=request_digest,
                authenticated=True,
            )
        except RecordConflict:
            return ApplicationResponse(409, {"error": "idempotency_conflict"})
        except StorageValidationError:
            return ApplicationResponse(422, {"error": "consent_required"})
        except RecordNotFound:
            return ApplicationResponse(409, {"error": "lifecycle_conflict"})
        if result.get("state") != "active":
            return ApplicationResponse(409, {"error": "lifecycle_conflict"})
        return ApplicationResponse(204, {})
