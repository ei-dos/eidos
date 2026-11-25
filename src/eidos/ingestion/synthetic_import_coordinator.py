"""Framework-neutral, synthetic-only import coordination ports.

This module is an integration contract/helper, not a production upload path.
Provider field paths and host authentication wiring remain unverified. Concrete
auth, consent, adapter, source-time mapping, and lifecycle implementations must
be injected by a separately reviewed integration.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
import hashlib
from secrets import randbits
from uuid import UUID

from eidos.ingestion.synthetic import _message_digest


def _uuid7() -> str:
    timestamp = int(datetime.now(timezone.utc).timestamp() * 1000) & ((1 << 48) - 1)
    random_bits = randbits(74)
    value = (timestamp << 80) | (7 << 76) | ((random_bits >> 62) << 64) | (2 << 62) | (random_bits & ((1 << 62) - 1))
    return str(UUID(int=value))
from typing import Any, Mapping, Protocol, Sequence

from eidos.ingestion.import_outcomes import (
    SAFE_ERROR_CATEGORIES,
    ImportOutcome,
    summarize_import_outcome,
)
from eidos.ingestion.synthetic_export_metadata import audit_synthetic_export_metadata
from eidos.ingestion.upload_preflight import (
    UploadPreflightLimits,
    UploadPreflightRejected,
    preflight_zip_upload,
)
from eidos.observations.fixture_extractor import DeterministicFixtureGenerator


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
    rejected_counts_by_conversation: Mapping[str, int] = field(default_factory=dict)
    unsupported_count: int = 0
    error_categories: tuple[str, ...] = ()
    warning_categories: tuple[str, ...] = ()
    quarantined_records: tuple[Mapping[str, Any], ...] = ()
    conversation_ids: tuple[str, ...] = ()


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


def _canonical_message(record: Mapping[str, Any], *, tenant_id: str, source_import_id: str,
                       observed_at: str, recorded_at: str) -> dict[str, Any]:
    parts = []
    for part in record["content_parts"]:
        item = {"content_part_id": _uuid7(), **dict(part)}
        parts.append(item)
    message = {
        "message_id": _uuid7(), "user_id": tenant_id, "source_import_id": source_import_id,
        "conversation_id": record["conversation_id"], "source_message_id": record["source_message_id"],
        "source_record_locator": dict(record["source_record_locator"]), "role": record["role"],
        "original_role": record["original_role"], "sequence": record["sequence"],
        "content_parts": parts, "event_time": dict(record["event_time"]),
        "observed_at": observed_at, "recorded_at": recorded_at,
        "parser_version": record["source_record_locator"]["parser_version"],
        "content_digest": _message_digest(record["original_role"], record["sequence"], parts),
        "provenance": {"source_import_id": source_import_id, "adapter_version": record["source_record_locator"]["parser_version"]},
        "schema_version": "1",
    }
    return message


def _quarantine_for_record(record: Mapping[str, Any]) -> dict[str, Any]:
    # Accept already-redacted adapter output only; never forward arbitrary payload fields.
    allowed = {"conversation_id", "source_record_index", "locator_parser_version", "original_role",
               "reason", "unsupported_type", "unsupported_count"}
    if not set(record).issuperset(allowed):
        raise ValueError("INVALID_QUARANTINE_METADATA")
    result = {key: record[key] for key in allowed}
    result["original_role"] = result["original_role"] if result["original_role"] in {"system", "developer", "user", "assistant", "tool"} else "unknown"
    result["unsupported_type"] = result["unsupported_type"] if result["unsupported_type"] in {
        "text", "image", "audio", "video", "file", "refusal", "tool_call"
    } else "other"
    return result


def _source_time_sidecar(record: Mapping[str, Any], message: Mapping[str, Any], *, tenant_id: str) -> dict[str, Any]:
    metadata = record.get("source_time_metadata")
    if not isinstance(metadata, Mapping):
        metadata = {"status": "unknown", "source_field_path": ["unknown"]}
    status = metadata.get("status")
    if status not in {"present", "missing", "unknown", "unparsed"}:
        status = "unknown"
    raw_timestamp = metadata.get("raw_timestamp") if status in {"present", "unparsed"} else None
    if status == "present" and (not isinstance(raw_timestamp, str) or not raw_timestamp):
        status, raw_timestamp = "unknown", None
    timezone_present = metadata.get("timezone_present") if status == "present" else None
    fractional_precision = metadata.get("fractional_precision") if status == "present" else None
    if status == "present" and (not isinstance(timezone_present, bool) or not isinstance(fractional_precision, int)):
        status, raw_timestamp, timezone_present, fractional_precision = "unknown", None, None, None
    path = metadata.get("source_field_path", ["unknown"])
    if not isinstance(path, list) or not path or any(not isinstance(part, str) or not part for part in path):
        path = ["unknown"]
    return {
        "contract_version": "1", "user_id": tenant_id, "source_import_id": message["source_import_id"],
        "message_id": message["message_id"], "adapter_version": message["parser_version"],
        "source_field_path": path, "raw_timestamp": raw_timestamp, "status": status,
        "timezone_present": timezone_present, "fractional_precision": fractional_precision,
        "parsed_instant": None, "semantics_evidence_ref": None,
    }


class SyntheticImportWorker:
    """Lease-driven synthetic fixture worker; no hosted provider dispatch is implemented."""

    def __init__(self, storage, adapter: SyntheticAdapter, *, job_version: str = "synthetic-ingest-v1") -> None:
        if getattr(adapter, "synthetic_fixture_only", False) is not True:
            raise ValueError("SYNTHETIC_FIXTURE_ADAPTER_REQUIRED")
        self.storage, self.adapter, self.job_version = storage, adapter, job_version

    def process_ingest_job(self, user_id: str, job: Mapping[str, Any], archive_bytes: bytes) -> list[str]:
        job_id, token = job.get("job_id"), job.get("lease_token")
        self.storage.validate_job_dispatch(user_id, job_id, token)
        expected_hash = self.storage.get_leased_job_source_hash(user_id, job_id, token)
        actual_hash = "sha256:raw-v1:" + hashlib.sha256(archive_bytes).hexdigest()
        if actual_hash != expected_hash:
            raise ValueError("SOURCE_CONTENT_HASH_MISMATCH")
        batch = self.adapter.adapt(archive_bytes)
        if not _valid_batch(batch):
            raise ValueError("INVALID_ADAPTER_BATCH")
        conversations = sorted(set(batch.conversation_ids) | {str(record["conversation_id"]) for record in batch.accepted_records}
                               | {str(record["conversation_id"]) for record in batch.quarantined_records})
        jobs = [{"conversation_id": cid, "job_type": "ingest_conversation", "job_version": self.job_version,
                 "idempotency_key": f"conversation:{cid}"} for cid in conversations]
        return self.storage.fanout_import_job(user_id, job_id, token, jobs)

    def process_conversation_job(self, user_id: str, job: Mapping[str, Any], archive_bytes: bytes) -> dict[str, Any]:
        job_id, token = job.get("job_id"), job.get("lease_token")
        self.storage.validate_job_dispatch(user_id, job_id, token)
        expected_hash = self.storage.get_leased_job_source_hash(user_id, job_id, token)
        actual_hash = "sha256:raw-v1:" + hashlib.sha256(archive_bytes).hexdigest()
        if actual_hash != expected_hash:
            raise ValueError("SOURCE_CONTENT_HASH_MISMATCH")
        batch = self.adapter.adapt(archive_bytes)
        conversation_id = job.get("conversation_id")
        accepted = [record for record in batch.accepted_records if record.get("conversation_id") == conversation_id]
        quarantined = [_quarantine_for_record(record) for record in batch.quarantined_records
                       if record.get("conversation_id") == conversation_id]
        now = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
        source_import_id = job["source_import_id"]
        messages = [_canonical_message(record, tenant_id=user_id, source_import_id=source_import_id,
                                       observed_at=now, recorded_at=now) for record in accepted]
        sidecars = [_source_time_sidecar(record, message, tenant_id=user_id)
                    for record, message in zip(accepted, messages, strict=True)]
        extraction_run = None
        candidates: list[dict[str, Any]] = []
        evidence_spans: list[dict[str, Any]] = []
        if messages:
            source_import = self.storage.get_source_import(user_id, source_import_id)
            if (
                not isinstance(source_import, Mapping)
                or source_import.get("user_id") != user_id
                or source_import.get("source_import_id") != source_import_id
                or source_import.get("status") != "processing"
                or source_import.get("consent_status") != "verified"
            ):
                raise ValueError("SOURCE_IMPORT_NOT_ACTIVE")
            extraction_run, candidates, evidence_spans, _holds = DeterministicFixtureGenerator().generate_for_messages(
                source_import,
                messages,
                id_factory=_uuid7,
                started_at=now,
                finished_at=now,
            )
        rejected_count = batch.rejected_counts_by_conversation.get(conversation_id, 0)
        counts = {"accepted": len(messages), "rejected": rejected_count,
                  "unsupported": len(quarantined), "quarantined": len(quarantined)}
        return self.storage.commit_conversation_job(
            user_id, job_id, token, messages=messages, source_time_sidecars=sidecars,
            quarantines=quarantined, counts=counts,
            safe_error_categories=("unsupported_content",) if quarantined else (),
            extraction_run=extraction_run,
            observation_candidates=candidates,
            evidence_spans=evidence_spans,
        )


def _rejected(category: str) -> ImportOutcome:
    return summarize_import_outcome(
        accepted_count=0,
        rejected_count=1,
        unsupported_count=0,
        error_categories=(category,),
    )


def accept_synthetic_upload(
    archive_bytes: bytes, *, trusted_host_context: object, idempotency_key: str,
    principal_resolver: PrincipalResolver | None, consent_verifier: ConsentVerifier | None,
    adapter: SyntheticAdapter | None, storage, preflight_limits: UploadPreflightLimits,
    route: str = "/synthetic-fixture-imports",
    required_consent_scope: str = "synthetic_fixture_processing",
) -> dict[str, Any]:
    """Accept a synthetic archive and enqueue exactly one ingest job before parsing it."""
    if not isinstance(archive_bytes, bytes) or not idempotency_key:
        raise ValueError("INVALID_UPLOAD")
    if principal_resolver is None or consent_verifier is None or adapter is None:
        raise ValueError("IMPORT_DEPENDENCY_REQUIRED")
    if route not in {"/synthetic-fixture-imports", "/v1/imports"}:
        raise ValueError("INVALID_IMPORT_ROUTE")
    principal = principal_resolver.resolve(trusted_host_context)
    if not isinstance(principal, TrustedPrincipal) or not principal.authenticated or not principal.tenant_id:
        raise ValueError("PRINCIPAL_REQUIRED")
    grant = consent_verifier.verify(principal, required_consent_scope)
    if not isinstance(grant, ConsentGrant) or required_consent_scope not in grant.scopes:
        raise ValueError("CONSENT_REQUIRED")
    if getattr(adapter, "synthetic_fixture_only", False) is not True:
        raise ValueError("SYNTHETIC_FIXTURE_ADAPTER_REQUIRED")
    preflight = preflight_zip_upload(archive_bytes, preflight_limits)
    if not preflight.accepted:
        raise UploadPreflightRejected(preflight.error_codes)
    audit_synthetic_export_metadata(archive_bytes, preflight_limits=preflight_limits, synthetic_fixture_only=True)
    adapter_version = getattr(adapter, "version", None)
    if not isinstance(adapter_version, str) or not adapter_version:
        raise ValueError("SYNTHETIC_ADAPTER_VERSION_REQUIRED")
    now = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
    source_import_id = _uuid7()
    source_import = {
        "source_import_id": source_import_id, "user_id": principal.tenant_id,
        "source_type": "synthetic_fixture_export",
        "source_content_hash": "sha256:raw-v1:" + hashlib.sha256(archive_bytes).hexdigest(),
        "consent_record_id": grant.consent_record_id, "consent_version": grant.consent_version,
        "consent_scope_ids": list(grant.scopes), "consent_status": "verified", "status": "processing",
        "observed_at": now, "recorded_at": now, "source_locator": "synthetic-fixture://archive",
        "parser_name": "synthetic-export-adapter", "parser_version": adapter_version,
        "failure_code": None, "schema_version": "1",
    }
    return storage.accept_import_and_enqueue_jobs(
        principal.tenant_id, source_import, route=route,
        request_idempotency_key=idempotency_key,
        jobs=[{"conversation_id": None, "job_type": "ingest_import", "job_version": "synthetic-ingest-v1",
               "idempotency_key": "ingest:" + idempotency_key}],
    )


def _valid_batch(batch: AdaptedBatch) -> bool:
    return (
        isinstance(batch, AdaptedBatch)
        and isinstance(batch.accepted_records, tuple)
        and all(isinstance(record, Mapping) for record in batch.accepted_records)
        and isinstance(batch.rejected_count, int)
        and not isinstance(batch.rejected_count, bool)
        and batch.rejected_count >= 0
        and isinstance(batch.rejected_counts_by_conversation, Mapping)
        and isinstance(batch.conversation_ids, tuple)
        and all(isinstance(value, str) and value for value in batch.conversation_ids)
        and len(set(batch.conversation_ids)) == len(batch.conversation_ids)
        and all(isinstance(cid, str) and cid and isinstance(count, int) and not isinstance(count, bool) and count >= 0
                for cid, count in batch.rejected_counts_by_conversation.items())
        and set(batch.rejected_counts_by_conversation) == set(batch.conversation_ids)
        and sum(batch.rejected_counts_by_conversation.values()) == batch.rejected_count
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
