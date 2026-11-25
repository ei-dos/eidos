"""Framework-neutral, synthetic-only import coordination ports.

This module is an integration contract/helper, not a production upload path.
Provider field paths and host authentication wiring remain unverified. Concrete
auth, consent, adapter, source-time mapping, and lifecycle implementations must
be injected by a separately reviewed integration.
"""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
from typing import Any, Mapping, Protocol, Sequence

from eidos.ingestion.import_outcomes import (
    SAFE_ERROR_CATEGORIES,
    ImportOutcome,
    summarize_import_outcome,
)
from eidos.ingestion.synthetic_export_metadata import audit_synthetic_export_metadata
from eidos.ingestion.upload_preflight import UploadPreflightLimits, preflight_zip_upload


@dataclass(frozen=True)
class TrustedPrincipal:
    """Host-authenticated principal resolved from trusted request context."""

    tenant_id: str
    authenticated: bool


@dataclass(frozen=True)
class ConsentGrant:
    consent_record_id: str
    consent_version: str
    scopes: tuple[str, ...]


@dataclass(frozen=True)
class AdaptedBatch:
    """Synthetic adapter output; records may contain text and stay internal."""

    accepted_records: tuple[Mapping[str, Any], ...]
    rejected_count: int = 0
    unsupported_count: int = 0
    error_categories: tuple[str, ...] = ()
    warning_categories: tuple[str, ...] = ()
    quarantined_records: tuple[Mapping[str, Any], ...] = ()


class PrincipalResolver(Protocol):
    def resolve(self, trusted_host_context: object) -> TrustedPrincipal | None: ...


class ConsentVerifier(Protocol):
    contract_version: str

    def verify(self, principal: TrustedPrincipal, required_scope: str) -> ConsentGrant | None: ...


class SyntheticAdapter(Protocol):
    synthetic_fixture_only: bool
    version: str

    def adapt(self, archive_bytes: bytes) -> AdaptedBatch: ...


class SourceTimeMapper(Protocol):
    """Maps adapter-supplied time candidates to provenance fields."""

    def map_times(
        self,
        records: Sequence[Mapping[str, Any]],
        *,
        source_digest: str,
    ) -> Sequence[Mapping[str, Any]]: ...


@dataclass(frozen=True)
class LifecycleStart:
    disposition: str  # "new", "replay", or "conflict"
    handle: object | None = None
    prior_outcome: ImportOutcome | None = None
    source_import_id: str | None = None


class ImportLifecycle(Protocol):
    """Persistence port; concrete repository behavior is not wired here.

    ``begin_import`` must create non-visible staging state. ``commit_import``
    must atomically persist all records and the terminal outcome. A failed
    commit must leave no partially visible message records. Quarantined records
    stay separate from accepted records and cannot become evidence automatically.
    """

    def begin_import(
        self,
        *,
        tenant_id: str,
        idempotency_key: str,
        source_digest: str,
        consent_record_id: str,
        consent_version: str,
        consent_contract_version: str,
        adapter_version: str,
    ) -> LifecycleStart: ...

    def commit_import(
        self,
        handle: object,
        *,
        tenant_id: str,
        records: Sequence[Mapping[str, Any]],
        quarantined_records: Sequence[Mapping[str, Any]],
        outcome: ImportOutcome,
    ) -> None: ...

    def fail_import(self, handle: object, outcome: ImportOutcome) -> None: ...


def _rejected(category: str) -> ImportOutcome:
    return summarize_import_outcome(
        accepted_count=0,
        rejected_count=1,
        unsupported_count=0,
        error_categories=(category,),
    )


def _valid_batch(batch: AdaptedBatch) -> bool:
    return (
        isinstance(batch, AdaptedBatch)
        and isinstance(batch.accepted_records, tuple)
        and all(isinstance(record, Mapping) for record in batch.accepted_records)
        and isinstance(batch.rejected_count, int)
        and not isinstance(batch.rejected_count, bool)
        and batch.rejected_count >= 0
        and isinstance(batch.unsupported_count, int)
        and not isinstance(batch.unsupported_count, bool)
        and batch.unsupported_count >= 0
        and isinstance(batch.quarantined_records, tuple)
        and len(batch.quarantined_records) == batch.unsupported_count
        and all(isinstance(record, Mapping) for record in batch.quarantined_records)
        and isinstance(batch.error_categories, tuple)
        and all(
            isinstance(category, str) and category in SAFE_ERROR_CATEGORIES
            for category in batch.error_categories
        )
        and isinstance(batch.warning_categories, tuple)
        and all(
            isinstance(category, str) and category in SAFE_ERROR_CATEGORIES
            for category in batch.warning_categories
        )
    )


def _safe_prior_outcome(outcome: ImportOutcome) -> ImportOutcome | None:
    try:
        return summarize_import_outcome(
            accepted_count=outcome.accepted_count,
            rejected_count=outcome.rejected_count,
            unsupported_count=outcome.unsupported_count,
            error_categories=outcome.error_categories,
            warning_categories=outcome.warning_categories,
        )
    except (AttributeError, TypeError, ValueError):
        return None


def coordinate_synthetic_import(
    archive_bytes: bytes,
    *,
    trusted_host_context: object,
    idempotency_key: str,
    principal_resolver: PrincipalResolver | None,
    consent_verifier: ConsentVerifier | None,
    adapter: SyntheticAdapter | None,
    source_time_mapper: SourceTimeMapper | None,
    lifecycle: ImportLifecycle | None,
    preflight_limits: UploadPreflightLimits,
    required_consent_scope: str = "synthetic_fixture_processing",
) -> ImportOutcome:
    """Run injected synthetic import ports and return only a safe summary.

    The authenticated principal is derived only from trusted host context; the
    upload object is never consulted for tenancy. All external adapter and
    persistence implementations remain injectable and this is not production
    authentication or provider-schema support.
    """
    if (
        not isinstance(archive_bytes, bytes)
        or not isinstance(idempotency_key, str)
        or not idempotency_key
        or not isinstance(required_consent_scope, str)
        or not required_consent_scope
    ):
        return _rejected("invalid_upload")
    if principal_resolver is None:
        return _rejected("principal_required")
    try:
        principal = principal_resolver.resolve(trusted_host_context)
    except Exception:
        return _rejected("principal_required")
    if (
        not isinstance(principal, TrustedPrincipal)
        or not principal.authenticated
        or not isinstance(principal.tenant_id, str)
        or not principal.tenant_id
    ):
        return _rejected("principal_required")

    if (
        consent_verifier is None
        or not isinstance(getattr(consent_verifier, "contract_version", None), str)
        or not getattr(consent_verifier, "contract_version", "")
    ):
        return _rejected("consent_required")
    try:
        grant = consent_verifier.verify(principal, required_consent_scope)
    except Exception:
        return _rejected("consent_required")
    if (
        not isinstance(grant, ConsentGrant)
        or not isinstance(grant.consent_record_id, str)
        or not grant.consent_record_id
        or not isinstance(grant.consent_version, str)
        or not grant.consent_version
        or not isinstance(grant.scopes, tuple)
        or any(not isinstance(scope, str) for scope in grant.scopes)
        or required_consent_scope not in grant.scopes
    ):
        return _rejected("consent_required")

    preflight = preflight_zip_upload(archive_bytes, preflight_limits)
    if not preflight.accepted:
        return _rejected("archive_rejected")
    try:
        audit_synthetic_export_metadata(
            archive_bytes,
            preflight_limits=preflight_limits,
            synthetic_fixture_only=True,
        )
    except Exception:
        return _rejected("unsupported_format")
    if adapter is None or getattr(adapter, "synthetic_fixture_only", False) is not True:
        return _rejected("unsupported_format")
    adapter_version = getattr(adapter, "version", None)
    if not isinstance(adapter_version, str) or not adapter_version:
        return _rejected("unsupported_format")
    if source_time_mapper is None or lifecycle is None:
        return _rejected("persistence_failed")

    source_digest = "sha256:" + hashlib.sha256(archive_bytes).hexdigest()
    try:
        batch = adapter.adapt(archive_bytes)
    except Exception:
        return _rejected("adapter_rejected")
    if not _valid_batch(batch) or not (
        batch.accepted_records or batch.rejected_count or batch.unsupported_count or batch.error_categories
    ):
        return _rejected("adapter_rejected")

    try:
        mapped = source_time_mapper.map_times(batch.accepted_records, source_digest=source_digest)
    except Exception:
        return _rejected("source_time_mapping_failed")
    if not isinstance(mapped, (tuple, list)):
        return _rejected("source_time_mapping_failed")
    mapped_records = tuple(mapped)
    if len(mapped_records) != len(batch.accepted_records) or any(
        not isinstance(record, Mapping) for record in mapped_records
    ):
        return _rejected("source_time_mapping_failed")
    try:
        trusted_records: tuple[dict[str, Any], ...] = tuple(
            {
                **{key: value for key, value in record.items() if key not in {"tenant_id", "user_id"}},
                "tenant_id": principal.tenant_id,
            }
            for record in mapped_records
        )
        trusted_quarantined: tuple[dict[str, Any], ...] = tuple(
            {
                **{key: value for key, value in record.items() if key not in {"tenant_id", "user_id"}},
                "tenant_id": principal.tenant_id,
            }
            for record in batch.quarantined_records
        )
    except Exception:
        return _rejected("source_time_mapping_failed")

    start: LifecycleStart | None = None
    try:
        start = lifecycle.begin_import(
            tenant_id=principal.tenant_id,
            idempotency_key=idempotency_key,
            source_digest=source_digest,
            consent_record_id=grant.consent_record_id,
            consent_version=grant.consent_version,
            consent_contract_version=consent_verifier.contract_version,
            adapter_version=adapter_version,
        )
        if not isinstance(start, LifecycleStart):
            return _rejected("persistence_failed")
        if start.disposition == "replay" and isinstance(start.prior_outcome, ImportOutcome):
            return _safe_prior_outcome(start.prior_outcome) or _rejected("persistence_failed")
        if start.disposition == "conflict":
            return _rejected("idempotency_conflict")
        if (
            start.disposition != "new"
            or start.handle is None
            or not isinstance(start.source_import_id, str)
            or not start.source_import_id
        ):
            return _rejected("persistence_failed")

        outcome = summarize_import_outcome(
            accepted_count=len(mapped_records),
            rejected_count=batch.rejected_count,
            unsupported_count=batch.unsupported_count,
            error_categories=batch.error_categories,
            warning_categories=batch.warning_categories,
        )
        scoped_records = tuple(
            {**record, "source_import_id": start.source_import_id}
            for record in trusted_records
        )
        scoped_quarantined = tuple(
            {**record, "source_import_id": start.source_import_id}
            for record in trusted_quarantined
        )
        lifecycle.commit_import(
            start.handle,
            tenant_id=principal.tenant_id,
            records=scoped_records,
            quarantined_records=scoped_quarantined,
            outcome=outcome,
        )
        return outcome
    except Exception:
        if start is not None and start.disposition == "new" and start.handle is not None:
            try:
                lifecycle.fail_import(start.handle, _rejected("persistence_failed"))
            except Exception:
                pass
        return _rejected("persistence_failed")
