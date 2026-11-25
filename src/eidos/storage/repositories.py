"""Tenant-scoped repositories for canonical EIDOS contract v1 records."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from contextlib import contextmanager
from copy import deepcopy
from dataclasses import dataclass
from datetime import datetime, timedelta
import hashlib
import json
import math
import re
import secrets
from typing import Any, Iterator
from uuid import UUID, uuid4

import psycopg
from psycopg.types.json import Jsonb

from eidos.observations.evidence import validate_evidence_span

ConnectionFactory = Callable[[], psycopg.Connection[Any]]


class StorageError(RuntimeError):
    """Base class for safe storage-boundary errors."""


class OwnershipError(StorageError):
    """Raised when a record's tenant differs from the authenticated tenant."""


class RecordNotFound(StorageError):
    """Raised when a tenant-scoped parent or record is not available."""


class RecordConflict(StorageError):
    """Raised when an immutable identifier or revision conflicts with stored data."""


class StorageValidationError(StorageError):
    """Raised when a canonical record is internally inconsistent."""


class LeaseLost(StorageError):
    """Raised when a lease token is missing, expired, or superseded."""


@dataclass(frozen=True)
class RetryPolicy:
    """Bounded retry policy with an initial attempt and at most five retries."""

    max_attempts: int
    base_delay: timedelta
    max_delay: timedelta

    def __post_init__(self) -> None:
        if (
            not isinstance(self.max_attempts, int)
            or isinstance(self.max_attempts, bool)
            or self.max_attempts < 1
            or self.max_attempts > 6
        ):
            raise StorageValidationError("INVALID_MAX_ATTEMPTS")
        if (
            not isinstance(self.base_delay, timedelta)
            or not isinstance(self.max_delay, timedelta)
            or self.base_delay <= timedelta(0)
            or self.max_delay < self.base_delay
        ):
            raise StorageValidationError("INVALID_RETRY_DELAY_BOUNDS")

    def delay_for_attempt(self, attempt: int) -> timedelta:
        """Return the capped exponential delay ceiling for a failed attempt."""
        if not isinstance(attempt, int) or isinstance(attempt, bool) or attempt < 1:
            raise StorageValidationError("INVALID_ATTEMPT")
        delay = self.base_delay
        for _ in range(attempt - 1):
            if delay >= self.max_delay:
                break
            delay = self.max_delay if delay >= self.max_delay - delay else delay + delay
        return delay

    def jittered_delay_for_attempt(self, attempt: int) -> timedelta:
        """Return full jitter in [0, capped exponential delay] for transient retry."""
        ceiling = self.delay_for_attempt(attempt)
        ceiling_microseconds = (
            ceiling.days * 86_400_000_000
            + ceiling.seconds * 1_000_000
            + ceiling.microseconds
        )
        return timedelta(microseconds=secrets.randbelow(ceiling_microseconds + 1))


@dataclass(frozen=True)
class ExtractionRunLease:
    """A claimed run and its private fencing token."""

    run: dict[str, Any]
    lease_owner: str
    lease_token: str
    lease_expires_at: datetime


def _positive_duration(value: timedelta, error_code: str) -> timedelta:
    if not isinstance(value, timedelta) or value <= timedelta(0):
        raise StorageValidationError(error_code)
    return value


def _lease_token_value(value: str) -> str:
    if not isinstance(value, str):
        raise StorageValidationError("INVALID_LEASE_TOKEN")
    try:
        parsed = UUID(value)
    except ValueError as error:
        raise StorageValidationError("INVALID_LEASE_TOKEN") from error
    if str(parsed) != value:
        raise StorageValidationError("INVALID_LEASE_TOKEN")
    return value


def validate_replay_tuple(run: Mapping[str, Any]) -> dict[str, Any]:
    """Validate and return the complete, ordered canonical extraction replay tuple."""
    input_ids = run.get("input_message_ids")
    if (
        not isinstance(input_ids, list)
        or not input_ids
        or any(not isinstance(item, str) for item in input_ids)
        or len(set(input_ids)) != len(input_ids)
    ):
        raise StorageValidationError("INVALID_REPLAY_INPUT_MESSAGE_IDS")
    key = run.get("idempotency_key")
    if not isinstance(key, Mapping):
        raise StorageValidationError("INVALID_REPLAY_TUPLE")
    parser_version = key.get("parser_version")
    if not isinstance(parser_version, str) or not parser_version:
        raise StorageValidationError("INVALID_REPLAY_TUPLE")
    expected = {
        "source_import_id": run.get("source_import_id"),
        "operation": "observation_extraction",
        "input_message_ids": input_ids,
        "parser_version": parser_version,
        "extractor_name": _required_text(run, "extractor_name"),
        "extractor_version": _required_text(run, "extractor_version"),
        "schema_version": run.get("schema_version"),
    }
    if dict(key) != expected:
        raise StorageValidationError("REPLAY_TUPLE_MISMATCH")
    return deepcopy(expected)


def _required_text(record: Mapping[str, Any], key: str) -> str:
    value = record.get(key)
    if not isinstance(value, str) or not value:
        raise StorageValidationError("INVALID_" + key.upper())
    return value


def _record_id(record: Mapping[str, Any], key: str) -> str:
    value = _required_text(record, key)
    try:
        parsed = UUID(value)
    except ValueError as error:
        raise StorageValidationError("INVALID_" + key.upper()) from error
    if str(parsed) != value or parsed.version != 7:
        raise StorageValidationError("INVALID_" + key.upper())
    return value


def _internal_id(value: str, key: str) -> str:
    """Validate opaque storage IDs that are not canonical contract entity IDs."""
    if not isinstance(value, str):
        raise StorageValidationError("INVALID_" + key.upper())
    try:
        parsed = UUID(value)
    except ValueError as error:
        raise StorageValidationError("INVALID_" + key.upper()) from error
    if str(parsed) != value or parsed.variant != RFC_4122:
        raise StorageValidationError("INVALID_" + key.upper())
    return value


def _owner_record(user_id: str, record: Mapping[str, Any]) -> dict[str, Any]:
    _require_user(user_id)
    if not isinstance(record, Mapping):
        raise StorageValidationError("INVALID_CANONICAL_RECORD")
    if record.get("user_id") != user_id:
        raise OwnershipError("TENANT_CONTEXT_MISMATCH")
    return deepcopy(dict(record))


def _require_user(user_id: str) -> None:
    if not isinstance(user_id, str) or not user_id:
        raise StorageValidationError("AUTHENTICATED_USER_REQUIRED")


def _set_tenant(connection: psycopg.Connection[Any], user_id: str) -> None:
    """Bind PostgreSQL row policies to the authenticated repository tenant."""
    connection.execute("SELECT set_config('eidos.tenant_id', %s, true)", (user_id,))


def _json_value(value: Any) -> Jsonb[Any] | None:
    return Jsonb(value) if value is not None else None


def _string_id(value: UUID | str) -> str:
    return str(value)


def _source_time_sidecar_record(
    user_id: str, record: Mapping[str, Any]
) -> dict[str, Any]:
    value = _owner_record(user_id, record)
    required = {
        "contract_version",
        "source_import_id",
        "message_id",
        "adapter_version",
        "source_field_path",
        "raw_timestamp",
        "status",
        "timezone_present",
        "fractional_precision",
        "parsed_instant",
        "semantics_evidence_ref",
    }
    if set(value) != required | {"user_id"}:
        raise StorageValidationError("INVALID_SOURCE_TIME_SIDECAR_FIELDS")
    if value["contract_version"] != "1":
        raise StorageValidationError("INVALID_SOURCE_TIME_SIDECAR_VERSION")
    _record_id(value, "source_import_id")
    _record_id(value, "message_id")
    adapter_version = value["adapter_version"]
    if not isinstance(adapter_version, str) or not 1 <= len(adapter_version) <= 128:
        raise StorageValidationError("INVALID_SOURCE_TIME_ADAPTER_VERSION")
    path = value["source_field_path"]
    if (
        not isinstance(path, list)
        or not path
        or any(not isinstance(part, str) or not part for part in path)
    ):
        raise StorageValidationError("INVALID_SOURCE_TIME_FIELD_PATH")

    status = value["status"]
    raw_timestamp = value["raw_timestamp"]
    timezone_present = value["timezone_present"]
    fractional_precision = value["fractional_precision"]
    if not isinstance(status, str) or status not in {
        "present", "missing", "unknown", "unparsed"
    }:
        raise StorageValidationError("INVALID_SOURCE_TIME_STATUS")
    if raw_timestamp is not None and (
        not isinstance(raw_timestamp, str) or len(raw_timestamp) > 512
    ):
        raise StorageValidationError("INVALID_RAW_SOURCE_TIMESTAMP")
    if timezone_present is not None and not isinstance(timezone_present, bool):
        raise StorageValidationError("INVALID_SOURCE_TIMEZONE_PRESENCE")
    if fractional_precision is not None and (
        not isinstance(fractional_precision, int)
        or isinstance(fractional_precision, bool)
        or not 0 <= fractional_precision <= 512
    ):
        raise StorageValidationError("INVALID_SOURCE_TIME_PRECISION")
    if value["parsed_instant"] is not None:
        raise StorageValidationError("SOURCE_TIME_INSTANT_NOT_APPROVED")

    if status == "present":
        valid_status_values = (
            isinstance(raw_timestamp, str)
            and bool(raw_timestamp)
            and isinstance(timezone_present, bool)
            and isinstance(fractional_precision, int)
            and not isinstance(fractional_precision, bool)
        )
    elif status == "unparsed":
        valid_status_values = (
            isinstance(raw_timestamp, str)
            and timezone_present is None
            and fractional_precision is None
        )
    else:
        valid_status_values = (
            raw_timestamp is None
            and timezone_present is None
            and fractional_precision is None
        )
    if not valid_status_values:
        raise StorageValidationError("SOURCE_TIME_STATUS_VALUE_MISMATCH")

    evidence_ref = value["semantics_evidence_ref"]
    if evidence_ref is not None and (
        not isinstance(evidence_ref, str)
        or not evidence_ref.strip()
        or len(evidence_ref) > 2048
    ):
        raise StorageValidationError("INVALID_SOURCE_TIME_SEMANTICS_REF")
    if status in {"missing", "unknown"} and evidence_ref is not None:
        raise StorageValidationError("SOURCE_TIME_STATUS_VALUE_MISMATCH")
    return value


def _message_record(user_id: str, record: Mapping[str, Any]) -> dict[str, Any]:
    """Validate the stored subset of a canonical Message v1 record."""
    value = _owner_record(user_id, record)
    required = {
        "message_id", "user_id", "source_import_id", "conversation_id", "source_message_id",
        "source_record_locator", "role", "original_role", "sequence", "content_parts",
        "event_time", "observed_at", "recorded_at", "parser_version", "content_digest",
        "provenance", "schema_version",
    }
    if set(value) != required:
        raise StorageValidationError("INVALID_MESSAGE_FIELDS")
    _record_id(value, "message_id")
    _record_id(value, "source_import_id")
    if value["schema_version"] != "1":
        raise StorageValidationError("INVALID_MESSAGE_VERSION")
    if value["role"] not in {"user", "assistant", "tool", "system", "developer", "unknown"}:
        raise StorageValidationError("INVALID_MESSAGE_ROLE")
    for key in ("conversation_id", "original_role", "observed_at", "recorded_at", "parser_version"):
        if not isinstance(value[key], str) or not value[key]:
            raise StorageValidationError("INVALID_MESSAGE_" + key.upper())
    if len(value["conversation_id"]) > 256 or len(value["original_role"]) > 128 or len(value["parser_version"]) > 128:
        raise StorageValidationError("INVALID_MESSAGE_FIELD_LENGTH")
    if value["source_message_id"] is not None and not isinstance(value["source_message_id"], str):
        raise StorageValidationError("INVALID_SOURCE_MESSAGE_ID")
    if not isinstance(value["sequence"], int) or isinstance(value["sequence"], bool) or value["sequence"] < 0:
        raise StorageValidationError("INVALID_MESSAGE_SEQUENCE")
    if not isinstance(value["content_digest"], str) or not re.fullmatch(
        r"sha256:jcs-rfc8785-message-v1:[0-9a-f]{64}", value["content_digest"]
    ):
        raise StorageValidationError("INVALID_MESSAGE_CONTENT_DIGEST")
    locator = value["source_record_locator"]
    if (not isinstance(locator, Mapping) or locator.get("conversation_id") != value["conversation_id"]
        or not isinstance(locator.get("record_index"), int) or isinstance(locator.get("record_index"), bool)
        or locator["record_index"] < 0 or not isinstance(locator.get("parser_version"), str)
        or not locator["parser_version"]):
        raise StorageValidationError("INVALID_SOURCE_RECORD_LOCATOR")
    parts = value["content_parts"]
    if not isinstance(parts, list) or not parts:
        raise StorageValidationError("INVALID_CONTENT_PARTS")
    for part in parts:
        if not isinstance(part, Mapping) or set(part) not in ({"content_part_id", "type", "text"}, {"content_part_id", "type", "reference"}):
            raise StorageValidationError("UNSUPPORTED_CONTENT_PART_SHAPE")
        _record_id(part, "content_part_id")
        if part["type"] == "text":
            if set(part) != {"content_part_id", "type", "text"} or not isinstance(part["text"], str):
                raise StorageValidationError("UNSUPPORTED_CONTENT_PART_SHAPE")
        elif set(part) != {"content_part_id", "type", "reference"} or (part["reference"] is not None and not isinstance(part["reference"], str)):
            raise StorageValidationError("UNSUPPORTED_CONTENT_PART_SHAPE")
    if not isinstance(value["provenance"], Mapping) or not isinstance(value["event_time"], Mapping):
        raise StorageValidationError("INVALID_MESSAGE_PROVENANCE")
    return value


class CanonicalStorage:
    """PostgreSQL repositories; every public operation is tenant-scoped."""

    def __init__(
        self,
        database_url: str | None = None,
        *,
        connect: ConnectionFactory | None = None,
    ) -> None:
        if connect is None:
            if not database_url:
                raise ValueError("DATABASE_URL_REQUIRED")
            self._connect = lambda: psycopg.connect(database_url)
        else:
            self._connect = connect

    @staticmethod
    def _validate_lease_owner(user_id: str, worker_id: str) -> None:
        _require_user(user_id)
        if not isinstance(worker_id, str) or not worker_id.strip():
            raise StorageValidationError("WORKER_ID_REQUIRED")

    @contextmanager
    def _transaction(self, user_id: str) -> Iterator[psycopg.Connection[Any]]:
        _require_user(user_id)
        with self._connect() as connection:
            with connection.transaction():
                connection.execute(
                    "SELECT set_config('eidos.tenant_id', %s, true)", (user_id,)
                )
                yield connection

    def create_source_import(
        self,
        user_id: str,
        record: Mapping[str, Any],
        *,
        idempotency_key: str | None = None,
    ) -> dict[str, Any]:
        value = _owner_record(user_id, record)
        source_import_id = _record_id(value, "source_import_id")
        _record_id(value, "consent_record_id")
        key_digest: str | None = None
        request_digest: str | None = None
        if idempotency_key is not None:
            if not isinstance(idempotency_key, str) or not idempotency_key.strip():
                raise StorageValidationError("INVALID_IDEMPOTENCY_KEY")
            key_digest = hashlib.sha256(idempotency_key.encode("utf-8")).hexdigest()
            request_fields = (
                "source_type",
                "source_content_hash",
                "consent_record_id",
                "consent_version",
                "consent_scope_ids",
                "consent_status",
                "parser_name",
                "parser_version",
                "schema_version",
            )
            request = {key: value.get(key) for key in request_fields}
            request_digest = hashlib.sha256(
                json.dumps(request, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
            ).hexdigest()
        with self._transaction(user_id) as connection:
            if key_digest is not None:
                lock_name = f"{user_id}:{key_digest}"
                connection.execute(
                    "SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))",
                    (lock_name,),
                )
                prior = connection.execute(
                    """
                    SELECT source_import_id, request_digest
                    FROM source_import_idempotency
                    WHERE user_id = %s AND idempotency_key_digest = %s
                    """,
                    (user_id, key_digest),
                ).fetchone()
                if prior is not None:
                    if prior[1] != request_digest:
                        raise RecordConflict("IDEMPOTENCY_KEY_REUSED_WITH_DIFFERENT_REQUEST")
                    stored = self._get_source_import(connection, user_id, _string_id(prior[0]))
                    if stored is None:
                        raise RecordNotFound("SOURCE_IMPORT_NOT_FOUND")
                    return stored

            cursor = connection.execute(
                """
                INSERT INTO source_imports (
                    user_id, source_import_id, source_type, source_content_hash,
                    consent_record_id, consent_version, consent_scope_ids, consent_status,
                    status, observed_at, recorded_at, source_locator, parser_name,
                    parser_version, failure_code, failure_code_present, schema_version
                ) VALUES (
                    %s, %s, %s, %s, %s, %s, %s, %s,
                    %s, %s, %s, %s, %s, %s, %s, %s, %s
                )
                ON CONFLICT DO NOTHING
                RETURNING source_import_id
                """,
                (
                    user_id,
                    source_import_id,
                    value["source_type"],
                    value["source_content_hash"],
                    value["consent_record_id"],
                    value["consent_version"],
                    Jsonb(value["consent_scope_ids"]),
                    value["consent_status"],
                    value["status"],
                    value["observed_at"],
                    value["recorded_at"],
                    value["source_locator"],
                    value["parser_name"],
                    value["parser_version"],
                    value.get("failure_code"),
                    "failure_code" in value,
                    value["schema_version"],
                ),
            )
            inserted = cursor.fetchone() is not None
            stored = self._get_source_import(connection, user_id, source_import_id)
            if stored is None:
                raise RecordNotFound("SOURCE_IMPORT_NOT_FOUND")
            if not inserted and stored != value:
                raise RecordConflict("SOURCE_IMPORT_ID_ALREADY_EXISTS")
            if key_digest is not None:
                connection.execute(
                    """
                    INSERT INTO source_import_idempotency (
                        user_id, idempotency_key_digest, request_digest, source_import_id
                    ) VALUES (%s, %s, %s, %s)
                    """,
                    (user_id, key_digest, request_digest, source_import_id),
                )
            return stored

    def get_source_import_retention(
        self, user_id: str, source_import_id: str
    ) -> dict[str, datetime] | None:
        """Return the immutable acceptance and one-year retention timestamps."""
        _require_user(user_id)
        _record_id({"source_import_id": source_import_id}, "source_import_id")
        with self._transaction(user_id) as connection:
            row = connection.execute(
                """
                SELECT accepted_at, retention_due_at
                FROM source_imports
                WHERE user_id = %s AND source_import_id = %s
                """,
                (user_id, source_import_id),
            ).fetchone()
            if row is None:
                return None
            return {"accepted_at": row[0], "retention_due_at": row[1]}

    def request_source_import_deletion(
        self, user_id: str, source_import_id: str
    ) -> dict[str, Any] | None:
        """Fence a tenant import and cancel active extraction leases atomically.

        This starts deletion and blocks normal tenant access through RLS. It
        does not purge data or mark the import deleted.
        """
        _require_user(user_id)
        _record_id({"source_import_id": source_import_id}, "source_import_id")
        with self._transaction(user_id) as connection:
            connection.execute(
                "SELECT set_config('eidos.operation', 'deletion_fence', true)"
            )
            prior = connection.execute(
                """
                SELECT requested_at, status
                FROM source_import_deletion_requests
                WHERE user_id = %s AND source_import_id = %s
                """,
                (user_id, source_import_id),
            ).fetchone()
            if prior is not None:
                return {
                    "source_import_id": source_import_id,
                    "status": prior[1],
                    "requested_at": prior[0],
                }

            source = connection.execute(
                """
                SELECT status FROM source_imports
                WHERE user_id = %s AND source_import_id = %s
                FOR UPDATE
                """,
                (user_id, source_import_id),
            ).fetchone()
            if source is None:
                prior = connection.execute(
                    """
                    SELECT requested_at, status
                    FROM source_import_deletion_requests
                    WHERE user_id = %s AND source_import_id = %s
                    """,
                    (user_id, source_import_id),
                ).fetchone()
                if prior is None:
                    return None
                return {
                    "source_import_id": source_import_id,
                    "status": prior[1],
                    "requested_at": prior[0],
                }

            connection.execute(
                """
                UPDATE extraction_runs
                SET status = 'cancelled',
                    finished_at = to_char(clock_timestamp() AT TIME ZONE 'UTC',
                        'YYYY-MM-DD"T"HH24:MI:SS.MS"Z"'),
                    failure_code = NULL
                WHERE user_id = %s AND source_import_id = %s
                  AND status IN ('queued', 'running', 'retryable_failed')
                """,
                (user_id, source_import_id),
            )
            connection.execute(
                """
                UPDATE extraction_run_leases AS lease
                SET lease_owner = NULL, lease_token = NULL, lease_expires_at = NULL,
                    available_at = clock_timestamp()
                FROM extraction_runs AS run
                WHERE lease.user_id = run.user_id
                  AND lease.extraction_run_id = run.extraction_run_id
                  AND run.user_id = %s AND run.source_import_id = %s
                """,
                (user_id, source_import_id),
            )
            request = connection.execute(
                """
                INSERT INTO source_import_deletion_requests (user_id, source_import_id)
                VALUES (%s, %s)
                ON CONFLICT (user_id, source_import_id) DO NOTHING
                RETURNING requested_at, status
                """,
                (user_id, source_import_id),
            ).fetchone()
            if request is None:
                request = connection.execute(
                    """
                    SELECT requested_at, status
                    FROM source_import_deletion_requests
                    WHERE user_id = %s AND source_import_id = %s
                    """,
                    (user_id, source_import_id),
                ).fetchone()
            updated = connection.execute(
                """
                UPDATE source_imports SET status = 'deletion_pending'
                WHERE user_id = %s AND source_import_id = %s
                """,
                (user_id, source_import_id),
            )
            if updated.rowcount != 1 or request is None:
                raise RecordNotFound("SOURCE_IMPORT_NOT_FOUND")
            return {
                "source_import_id": source_import_id,
                "status": request[1],
                "requested_at": request[0],
            }

    def get_source_import(self, user_id: str, source_import_id: str) -> dict[str, Any] | None:
        _require_user(user_id)
        with self._transaction(user_id) as connection:
            return self._get_source_import(connection, user_id, source_import_id)

    def get_import_acceptance_receipt(
        self, user_id: str, source_import_id: str
    ) -> dict[str, Any] | None:
        """Return a minimal acceptance receipt only while its import is active."""
        _require_user(user_id)
        _record_id({"source_import_id": source_import_id}, "source_import_id")
        with self._transaction() as connection:
            _set_tenant(connection, user_id)
            _epoch, disabled, *_ = self._lock_tenant_control(connection, user_id)
            if disabled:
                return None
            locked = connection.execute(
                """SELECT 1 FROM source_imports
                   WHERE user_id = %s AND source_import_id = %s FOR UPDATE""",
                (user_id, source_import_id),
            ).fetchone()
            if locked is None:
                return None
            rows = connection.execute(
                """SELECT i.source_import_id, j.job_id, i.status, i.consent_version,
                          i.schema_version, i.accepted_at,
                          i.retention_due_at > clock_timestamp()
                   FROM source_imports i JOIN conversation_jobs j
                     ON j.user_id = i.user_id AND j.source_import_id = i.source_import_id
                   WHERE i.user_id = %s AND i.source_import_id = %s
                     AND j.job_type = 'ingest_import' AND j.conversation_id IS NULL""",
                (user_id, source_import_id),
            ).fetchall()
            if len(rows) != 1:
                return None
            row = rows[0]
            if row[2] not in {
                "created", "validating", "processing", "completed",
                "completed_with_errors", "failed", "cancelled",
            } or not row[6]:
                return None
            return {
                "source_import_id": _string_id(row[0]),
                "job_id": _string_id(row[1]),
                "status": row[2],
                "consent_version": row[3],
                "schema_version": row[4],
                "accepted_at": row[5],
            }

    def request_import_deletion(
        self, user_id: str, source_import_id: str, *, reason: str = "user_requested"
    ) -> None:
        """Atomically fence an import from reads and further derived writes."""
        _require_user(user_id)
        if reason not in {"user_requested", "consent_revoked", "retention_expired"}:
            raise StorageValidationError("INVALID_DELETION_REASON")
        with self._transaction() as connection:
            _set_tenant(connection, user_id)
            _epoch, disabled, tenant_state, *_ = self._lock_tenant_control(connection, user_id)
            if disabled:
                if tenant_state != "pending" or reason != "user_requested":
                    raise RecordConflict("TENANT_DATA_DISABLED")
                connection.execute("SELECT set_config('eidos.tenant_delete_transition', 'on', true)")
                connection.execute(
                    """INSERT INTO source_import_deletion_requests
                       (user_id, source_import_id, reason) VALUES (%s,%s,%s)
                       ON CONFLICT (user_id, source_import_id) DO NOTHING""",
                    (user_id, source_import_id, reason),
                )
                return
            connection.execute("SELECT set_config('eidos.tenant_delete_transition', 'on', true)")
            updated = connection.execute(
                """UPDATE source_imports SET status = 'deletion_pending'
                   WHERE user_id = %s AND source_import_id = %s
                     AND status NOT IN ('deletion_pending', 'deleted')
                   RETURNING source_import_id""",
                (user_id, source_import_id),
            ).fetchone()
            exists = updated is not None or connection.execute(
                "SELECT 1 FROM source_imports WHERE user_id = %s AND source_import_id = %s",
                (user_id, source_import_id),
            ).fetchone() is not None
            if not exists:
                raise RecordNotFound("SOURCE_IMPORT_NOT_FOUND")
            connection.execute(
                """INSERT INTO source_import_deletion_requests
                   (user_id, source_import_id, reason) VALUES (%s, %s, %s)
                   ON CONFLICT (user_id, source_import_id) DO NOTHING""",
                (user_id, source_import_id, reason),
            )

    def enqueue_conversation_job(
        self, user_id: str, source_import_id: str, *, conversation_id: str | None,
        job_type: str, job_version: str, idempotency_key: str,
    ) -> dict[str, Any]:
        """Create a durable tenant job and content-free outbox event atomically."""
        _require_user(user_id)
        _record_id({"source_import_id": source_import_id}, "source_import_id")
        if conversation_id is not None and (
            not isinstance(conversation_id, str) or not conversation_id or len(conversation_id) > 256
        ):
            raise StorageValidationError("INVALID_CONVERSATION_ID")
        for field, value in (("job_type", job_type), ("job_version", job_version),
                             ("idempotency_key", idempotency_key)):
            if not isinstance(value, str) or not value or len(value) > 256:
                raise StorageValidationError("INVALID_" + field.upper())
        with self._transaction() as connection:
            _set_tenant(connection, user_id)
            _epoch, disabled, *_ = self._lock_tenant_control(connection, user_id)
            if disabled:
                raise RecordConflict("TENANT_DATA_DISABLED")
            parent = connection.execute(
                """SELECT status FROM source_imports
                   WHERE user_id = %s AND source_import_id = %s FOR UPDATE""",
                (user_id, source_import_id),
            ).fetchone()
            active_after_lock = None if parent is None else connection.execute(
                """SELECT retention_due_at > clock_timestamp()
                   FROM source_imports WHERE user_id = %s AND source_import_id = %s""",
                (user_id, source_import_id),
            ).fetchone()[0]
            if parent is None or parent[0] in {"deletion_pending", "deleted"} or not active_after_lock:
                raise RecordNotFound("ACTIVE_SOURCE_IMPORT_NOT_FOUND")
            row = connection.execute(
                """INSERT INTO conversation_jobs
                   (user_id, source_import_id, conversation_id, job_type, job_version, idempotency_key)
                   VALUES (%s, %s, %s, %s, %s, %s)
                   ON CONFLICT (user_id, source_import_id, idempotency_key) DO NOTHING
                   RETURNING job_id, state, attempts, available_at""",
                (user_id, source_import_id, conversation_id, job_type, job_version, idempotency_key),
            ).fetchone()
            if row is None:
                row = connection.execute(
                    """SELECT job_id, state, attempts, available_at FROM conversation_jobs
                       WHERE user_id = %s AND source_import_id = %s AND idempotency_key = %s""",
                    (user_id, source_import_id, idempotency_key),
                ).fetchone()
                existing = connection.execute(
                    """SELECT conversation_id, job_type, job_version FROM conversation_jobs
                       WHERE user_id = %s AND job_id = %s""", (user_id, row[0]),
                ).fetchone()
                if existing != (conversation_id, job_type, job_version):
                    raise RecordConflict("JOB_IDEMPOTENCY_KEY_REUSED")
            job_id = row[0]
            connection.execute(
                """INSERT INTO job_outbox_events
                   (user_id, source_import_id, job_id, event_type, idempotency_key)
                   VALUES (%s, %s, %s, 'conversation_job_queued', %s)
                   ON CONFLICT (user_id, idempotency_key) DO NOTHING""",
                (user_id, source_import_id, job_id, "job:" + str(job_id)),
            )
            return {"job_id": str(job_id), "state": row[1], "attempts": row[2], "available_at": row[3]}

    def fanout_import_job(
        self, user_id: str, job_id: str, lease_token: str, jobs: Sequence[Mapping[str, Any]]
    ) -> list[str]:
        """Atomically replace the leased ingest job with conversation jobs."""
        _require_user(user_id)
        _record_id({"job_id": job_id}, "job_id")
        _internal_id(lease_token, "lease_token")
        if not isinstance(jobs, Sequence) or isinstance(jobs, (str, bytes)) or not jobs:
            raise StorageValidationError("INVALID_CONVERSATION_JOBS")
        normalized: list[tuple[str, str, str]] = []
        seen: set[str] = set()
        for job in jobs:
            if not isinstance(job, Mapping) or set(job) != {"conversation_id", "job_type", "job_version", "idempotency_key"}:
                raise StorageValidationError("INVALID_CONVERSATION_JOB_SPEC")
            conversation_id = job["conversation_id"]
            if not isinstance(conversation_id, str) or not conversation_id or len(conversation_id) > 256:
                raise StorageValidationError("INVALID_CONVERSATION_ID")
            for key in ("job_type", "job_version", "idempotency_key"):
                limit = 128 if key in {"job_type", "job_version"} else 256
                if not isinstance(job[key], str) or not job[key] or len(job[key]) > limit:
                    raise StorageValidationError("INVALID_CONVERSATION_JOB_SPEC")
            if job["job_type"] != "ingest_conversation" or job["idempotency_key"] in seen:
                raise StorageValidationError("INVALID_CONVERSATION_JOB_SPEC")
            seen.add(job["idempotency_key"])
            normalized.append((conversation_id, job["job_version"], job["idempotency_key"]))
        if len({item[0] for item in normalized}) != len(normalized):
            raise StorageValidationError("DUPLICATE_CONVERSATION_JOB")
        with self._transaction() as connection:
            _set_tenant(connection, user_id)
            _epoch, _tenant_disabled, *_ = self._lock_tenant_control(connection, user_id)
            if _tenant_disabled:
                raise RecordConflict("TENANT_DATA_DISABLED")
            source = connection.execute(
                """SELECT i.source_import_id, i.status, i.consent_status
                   FROM source_imports i JOIN conversation_jobs j
                     ON j.user_id = i.user_id AND j.source_import_id = i.source_import_id
                   WHERE j.user_id = %s AND j.job_id = %s FOR UPDATE OF i""",
                (user_id, job_id),
            ).fetchone()
            if source is None or source[1] != "processing" or source[2] != "verified":
                raise RecordConflict("IMPORT_FENCE_ACTIVE")
            lease = connection.execute(
                """SELECT state, lease_token, job_type
                   FROM conversation_jobs WHERE user_id = %s AND job_id = %s
                     AND source_import_id = %s AND lease_token = %s FOR UPDATE""",
                (user_id, job_id, source[0], lease_token),
            ).fetchone()
            if lease is None or lease[0] != "running" or str(lease[1]) != lease_token or lease[2] != "ingest_import":
                raise RecordConflict("JOB_LEASE_FENCED")
            live = connection.execute(
                """SELECT i.retention_due_at > clock_timestamp(),
                          j.lease_expires_at > clock_timestamp()
                   FROM source_imports i JOIN conversation_jobs j
                     ON j.user_id = i.user_id AND j.source_import_id = i.source_import_id
                   WHERE i.user_id = %s AND i.source_import_id = %s AND j.job_id = %s""",
                (user_id, source[0], job_id),
            ).fetchone()
            if live is None or not live[0]:
                raise RecordConflict("IMPORT_FENCE_ACTIVE")
            if not live[1]:
                raise RecordConflict("JOB_LEASE_FENCED")
            job_ids: list[str] = []
            existing_children = connection.execute(
                """SELECT conversation_id FROM conversation_jobs
                   WHERE user_id = %s AND source_import_id = %s AND job_type = 'ingest_conversation'
                     AND state <> 'cancelled' ORDER BY conversation_id""", (user_id, source[0]),
            ).fetchall()
            expected_conversations = sorted(item[0] for item in normalized)
            if existing_children and sorted(item[0] for item in existing_children) != expected_conversations:
                raise RecordConflict("IMPORT_FANOUT_ALREADY_COMMITTED")
            for conversation_id, version, key in normalized:
                row = connection.execute(
                    """INSERT INTO conversation_jobs
                       (user_id, source_import_id, conversation_id, job_type, job_version, idempotency_key)
                       VALUES (%s, %s, %s, 'ingest_conversation', %s, %s)
                       ON CONFLICT (user_id, source_import_id, idempotency_key) DO NOTHING
                       RETURNING job_id""", (user_id, source[0], conversation_id, version, key),
                ).fetchone()
                if row is None:
                    existing = connection.execute(
                        """SELECT job_id, conversation_id, job_type, job_version FROM conversation_jobs
                           WHERE user_id = %s AND source_import_id = %s AND idempotency_key = %s""",
                        (user_id, source[0], key),
                    ).fetchone()
                    if existing[1:] != (conversation_id, "ingest_conversation", version):
                        raise RecordConflict("JOB_IDEMPOTENCY_KEY_REUSED")
                    row = (existing[0],)
                child_id = str(row[0])
                connection.execute(
                    """INSERT INTO job_outbox_events
                       (user_id, source_import_id, job_id, event_type, idempotency_key)
                       VALUES (%s, %s, %s, 'conversation_job_queued', %s)
                       ON CONFLICT (user_id, idempotency_key) DO NOTHING""",
                    (user_id, source[0], child_id, "job:" + child_id),
                )
                connection.execute(
                    """INSERT INTO import_job_outcomes (user_id, source_import_id, job_id)
                       VALUES (%s, %s, %s) ON CONFLICT DO NOTHING""", (user_id, source[0], child_id),
                )
                job_ids.append(child_id)
            live_lease = connection.execute(
                "SELECT lease_expires_at > clock_timestamp() FROM conversation_jobs WHERE user_id = %s AND job_id = %s AND lease_token = %s",
                (user_id, job_id, lease_token),
            ).fetchone()
            if live_lease is None or not live_lease[0]:
                raise RecordConflict("JOB_LEASE_FENCED")
            live_import = connection.execute(
                "SELECT retention_due_at > clock_timestamp() FROM source_imports WHERE user_id = %s AND source_import_id = %s",
                (user_id, source[0]),
            ).fetchone()
            if live_import is None or not live_import[0]:
                raise RecordConflict("IMPORT_FENCE_ACTIVE")
            changed = connection.execute(
                """UPDATE conversation_jobs SET state = 'succeeded', lease_owner = NULL,
                   lease_token = NULL, lease_expires_at = NULL, finished_at = statement_timestamp(),
                   updated_at = statement_timestamp()
                   WHERE user_id = %s AND job_id = %s AND state = 'running' AND lease_token = %s
                     AND lease_expires_at > clock_timestamp()""", (user_id, job_id, lease_token),
            ).rowcount
            if not changed:
                raise RecordConflict("JOB_LEASE_FENCED")
            return job_ids

    def validate_job_dispatch(self, user_id: str, job_id: str, lease_token: str) -> None:
        """Recheck lease, active retention, and verified consent immediately before dispatch."""
        _require_user(user_id)
        _record_id({"job_id": job_id}, "job_id")
        _internal_id(lease_token, "lease_token")
        with self._transaction() as connection:
            _set_tenant(connection, user_id)
            _epoch, _tenant_disabled, *_ = self._lock_tenant_control(connection, user_id)
            if _tenant_disabled:
                raise RecordConflict("TENANT_DATA_DISABLED")
            row = connection.execute(
                """SELECT j.state, j.lease_token,
                          i.status, i.consent_status
                   FROM conversation_jobs j JOIN source_imports i
                     ON i.user_id = j.user_id AND i.source_import_id = j.source_import_id
                   WHERE j.user_id = %s AND j.job_id = %s AND j.lease_token = %s
                   FOR UPDATE OF i, j""", (user_id, job_id, lease_token),
            ).fetchone()
            if row is None or row[0] != "running" or str(row[1]) != lease_token or row[2:] != ("processing", "verified"):
                raise RecordConflict("JOB_DISPATCH_FENCED")
            live = connection.execute(
                """SELECT j.lease_expires_at > clock_timestamp(),
                          i.retention_due_at > clock_timestamp()
                   FROM conversation_jobs j JOIN source_imports i
                     ON i.user_id = j.user_id AND i.source_import_id = j.source_import_id
                   WHERE j.user_id = %s AND j.job_id = %s""", (user_id, job_id),
            ).fetchone()
            if live is None or not all(live):
                raise RecordConflict("JOB_DISPATCH_FENCED")

    def get_leased_job_source_hash(self, user_id: str, job_id: str, lease_token: str) -> str:
        """Return the accepted archive hash only while this tenant's job lease is live."""
        _require_user(user_id)
        _record_id({"job_id": job_id}, "job_id")
        _internal_id(lease_token, "lease_token")
        with self._transaction() as connection:
            _set_tenant(connection, user_id)
            _epoch, tenant_disabled, *_ = self._lock_tenant_control(connection, user_id)
            if tenant_disabled:
                raise RecordConflict("TENANT_DATA_DISABLED")
            row = connection.execute(
                """SELECT i.source_content_hash, j.state, j.lease_token, i.status, i.consent_status
                   FROM conversation_jobs j JOIN source_imports i
                     ON i.user_id = j.user_id AND i.source_import_id = j.source_import_id
                   WHERE j.user_id = %s AND j.job_id = %s AND j.lease_token = %s
                   FOR UPDATE OF i, j""", (user_id, job_id, lease_token),
            ).fetchone()
            if row is None or row[1] != "running" or str(row[2]) != lease_token or row[3:] != ("processing", "verified"):
                raise RecordConflict("JOB_DISPATCH_FENCED")
            live = connection.execute(
                """SELECT j.lease_expires_at > clock_timestamp(), i.retention_due_at > clock_timestamp()
                   FROM conversation_jobs j JOIN source_imports i
                     ON i.user_id = j.user_id AND i.source_import_id = j.source_import_id
                   WHERE j.user_id = %s AND j.job_id = %s""", (user_id, job_id),
            ).fetchone()
            if live is None or not all(live):
                raise RecordConflict("JOB_DISPATCH_FENCED")
            return str(row[0])

    def commit_conversation_job(
        self, user_id: str, job_id: str, lease_token: str, *,
        messages: Sequence[Mapping[str, Any]],
        source_time_sidecars: Sequence[Mapping[str, Any]],
        quarantines: Sequence[Mapping[str, Any]],
        counts: Mapping[str, int], safe_error_categories: Sequence[str] = (),
        extraction_run: Mapping[str, Any] | None = None,
        observation_candidates: Sequence[Mapping[str, Any]] = (),
        evidence_spans: Sequence[Mapping[str, Any]] = (),
    ) -> dict[str, Any]:
        """Atomically persist one conversation, optional observations and terminal state."""
        _require_user(user_id)
        _record_id({"job_id": job_id}, "job_id")
        _internal_id(lease_token, "lease_token")
        if not isinstance(messages, Sequence) or isinstance(messages, (str, bytes)):
            raise StorageValidationError("INVALID_MESSAGES")
        values = [_message_record(user_id, item) for item in messages]
        if not isinstance(observation_candidates, Sequence) or isinstance(observation_candidates, (str, bytes)):
            raise StorageValidationError("INVALID_OBSERVATION_CANDIDATES")
        if not isinstance(evidence_spans, Sequence) or isinstance(evidence_spans, (str, bytes)):
            raise StorageValidationError("INVALID_EVIDENCE_SPANS")
        candidate_values = [_owner_record(user_id, item) for item in observation_candidates]
        evidence_values = [_owner_record(user_id, item) for item in evidence_spans]
        run_value = _owner_record(user_id, extraction_run) if extraction_run is not None else None
        if (candidate_values or evidence_values) and run_value is None:
            raise StorageValidationError("OBSERVATION_EXTRACTION_RUN_REQUIRED")
        if run_value is not None:
            _record_id(run_value, "extraction_run_id")
            validate_replay_tuple(run_value)
            input_ids = run_value.get("input_message_ids")
            if input_ids != [item["message_id"] for item in values]:
                raise StorageValidationError("EXTRACTION_INPUT_MESSAGE_SCOPE_MISMATCH")
        candidate_by_id: dict[str, dict[str, Any]] = {}
        for candidate in candidate_values:
            candidate_id = _record_id(candidate, "observation_candidate_id")
            if candidate_id in candidate_by_id:
                raise StorageValidationError("DUPLICATE_OBSERVATION_CANDIDATE_ID")
            if run_value is None or candidate.get("extraction_run_id") != run_value.get("extraction_run_id"):
                raise StorageValidationError("OBSERVATION_CANDIDATE_RUN_MISMATCH")
            candidate_by_id[candidate_id] = candidate
        message_by_id = {item["message_id"]: item for item in values}
        for span in evidence_values:
            span_id = _record_id(span, "evidence_span_id")
            _record_id(span, "observation_candidate_id")
            _record_id(span, "message_id")
            candidate_id = span["observation_candidate_id"]
            if candidate_id not in candidate_by_id or span.get("message_id") not in message_by_id:
                raise StorageValidationError("EVIDENCE_OBSERVATION_SCOPE_MISMATCH")
            if span.get("source_import_id") != candidate_by_id[candidate_id].get("source_import_id"):
                raise StorageValidationError("EVIDENCE_IMPORT_SCOPE_MISMATCH")
        if not isinstance(source_time_sidecars, Sequence) or isinstance(source_time_sidecars, (str, bytes)):
            raise StorageValidationError("INVALID_SOURCE_TIME_SIDECARS")
        sidecars = [_source_time_sidecar_record(user_id, item) for item in source_time_sidecars]
        sidecar_ids = [item["message_id"] for item in sidecars]
        message_ids_for_sidecars = [item["message_id"] for item in values]
        if len(sidecar_ids) != len(set(sidecar_ids)) or set(sidecar_ids) != set(message_ids_for_sidecars):
            raise StorageValidationError("SOURCE_TIME_SIDECARS_REQUIRED_FOR_MESSAGES")
        if not isinstance(quarantines, Sequence) or isinstance(quarantines, (str, bytes)):
            raise StorageValidationError("INVALID_QUARANTINES")
        allowed_reasons = {"unsupported_content_part"}
        quarantine_values: list[dict[str, Any]] = []
        for item in quarantines:
            if not isinstance(item, Mapping) or set(item) != {
                "conversation_id", "source_record_index", "locator_parser_version",
                "original_role", "reason", "unsupported_type", "unsupported_count",
            }:
                raise StorageValidationError("INVALID_QUARANTINE_METADATA")
            if (not isinstance(item["conversation_id"], str) or not item["conversation_id"] or len(item["conversation_id"]) > 256
                or not isinstance(item["source_record_index"], int) or isinstance(item["source_record_index"], bool)
                or item["source_record_index"] < 0
                or not isinstance(item["locator_parser_version"], str) or not 1 <= len(item["locator_parser_version"]) <= 128
                or not isinstance(item["original_role"], str) or not 1 <= len(item["original_role"]) <= 128
                or not isinstance(item["reason"], str) or item["reason"] not in allowed_reasons
                or not isinstance(item["unsupported_type"], str) or not 1 <= len(item["unsupported_type"]) <= 128
                or not isinstance(item["unsupported_count"], int) or isinstance(item["unsupported_count"], bool)
                or item["unsupported_count"] < 1):
                raise StorageValidationError("INVALID_QUARANTINE_METADATA")
            if item["original_role"] not in {"system", "developer", "user", "assistant", "tool", "unknown"}:
                raise StorageValidationError("INVALID_QUARANTINE_METADATA")
            if item["unsupported_type"] not in {"text", "image", "audio", "video", "file", "refusal", "tool_call", "other"}:
                raise StorageValidationError("INVALID_QUARANTINE_METADATA")
            quarantine_values.append(dict(item))
        expected_count_keys = {"accepted", "rejected", "unsupported", "quarantined"}
        if not isinstance(counts, Mapping) or set(counts) != expected_count_keys or any(
            not isinstance(v, int) or isinstance(v, bool) or v < 0 for v in counts.values()
        ):
            raise StorageValidationError("INVALID_IMPORT_OUTCOME_COUNTS")
        if counts["accepted"] != len(values) or counts["quarantined"] != len(quarantine_values):
            raise StorageValidationError("IMPORT_OUTCOME_COUNT_MISMATCH")
        if counts["unsupported"] != sum(item["unsupported_count"] for item in quarantine_values):
            raise StorageValidationError("IMPORT_OUTCOME_COUNT_MISMATCH")
        categories = sorted(set(safe_error_categories))
        allowed_categories = {
            "input_validation", "unsupported_content", "schema_validation", "consent",
            "storage", "transient_infrastructure", "permanent_processing",
        }
        if any(not isinstance(item, str) or item not in allowed_categories for item in categories):
            raise StorageValidationError("INVALID_SAFE_ERROR_CATEGORY")
        if len({m["message_id"] for m in values}) != len(values):
            raise StorageValidationError("DUPLICATE_MESSAGE_ID")
        expected_content_keys = {"content_part_id", "type", "text"}
        expected_reference_keys = {"content_part_id", "type", "reference"}
        for value in values:
            for part in value["content_parts"]:
                if (part["type"] == "text" and set(part) != expected_content_keys) or (
                    part["type"] != "text" and set(part) != expected_reference_keys
                ):
                    raise StorageValidationError("UNSUPPORTED_CONTENT_PART_SHAPE")
        message_ids = {m["message_id"] for m in values}
        with self._transaction() as connection:
            _set_tenant(connection, user_id)
            _epoch, _tenant_disabled, *_ = self._lock_tenant_control(connection, user_id)
            if _tenant_disabled:
                raise RecordConflict("TENANT_DATA_DISABLED")
            job = connection.execute(
                """SELECT j.source_import_id, j.conversation_id, j.state, j.lease_token,
                          i.status, i.consent_status, j.job_type,
                          i.source_locator, i.parser_name, i.parser_version
                   FROM conversation_jobs j JOIN source_imports i
                     ON i.user_id = j.user_id AND i.source_import_id = j.source_import_id
                   WHERE j.user_id = %s AND j.job_id = %s FOR UPDATE OF i, j""", (user_id, job_id),
            ).fetchone()
            if job is None:
                raise RecordConflict("JOB_LEASE_FENCED")
            if job[4] != "processing" or job[5] != "verified":
                raise RecordConflict("IMPORT_FENCE_ACTIVE")
            if job[2] != "running" or str(job[3]) != lease_token:
                raise RecordConflict("JOB_LEASE_FENCED")
            if job[6] != "ingest_conversation":
                raise RecordConflict("CONVERSATION_JOB_REQUIRED")
            source_import_id, conversation_id = str(job[0]), job[1]
            canonical_source_import = {
                "source_import_id": source_import_id,
                "user_id": user_id,
                "source_locator": job[7],
                "parser_name": job[8],
                "parser_version": job[9],
            }
            live = connection.execute(
                """SELECT j.lease_expires_at > clock_timestamp(),
                          i.retention_due_at > clock_timestamp()
                   FROM conversation_jobs j JOIN source_imports i
                     ON i.user_id = j.user_id AND i.source_import_id = j.source_import_id
                   WHERE j.user_id = %s AND j.job_id = %s""", (user_id, job_id),
            ).fetchone()
            if live is None or not live[0]:
                raise RecordConflict("JOB_LEASE_FENCED")
            if not live[1]:
                raise RecordConflict("IMPORT_FENCE_ACTIVE")
            if not isinstance(conversation_id, str):
                raise RecordConflict("CONVERSATION_JOB_REQUIRED")
            if any(m["source_import_id"] != source_import_id or m["conversation_id"] != conversation_id for m in values):
                raise StorageValidationError("MESSAGE_JOB_SCOPE_MISMATCH")
            if run_value is not None:
                _record_id(run_value, "source_import_id")
                if run_value["source_import_id"] != source_import_id:
                    raise StorageValidationError("EXTRACTION_IMPORT_SCOPE_MISMATCH")
            for candidate in candidate_values:
                _record_id(candidate, "source_import_id")
                if candidate["source_import_id"] != source_import_id:
                    raise StorageValidationError("OBSERVATION_CANDIDATE_IMPORT_SCOPE_MISMATCH")
            for span in evidence_values:
                _record_id(span, "source_import_id")
                _record_id(span, "content_part_id")
                if span["source_import_id"] != source_import_id:
                    raise StorageValidationError("EVIDENCE_IMPORT_SCOPE_MISMATCH")
                message = message_by_id[span["message_id"]]
                if span["content_part_id"] not in {part["content_part_id"] for part in message["content_parts"]}:
                    raise StorageValidationError("EVIDENCE_CONTENT_PART_SCOPE_MISMATCH")
            for value in values:
                # Use the same insert shape as create_message, within this transaction.
                locator = value["source_record_locator"]
                inserted = connection.execute(
                    """INSERT INTO messages (
                        user_id, message_id, source_import_id, conversation_id, source_message_id,
                        source_record_index, locator_parser_version, role, original_role, sequence,
                        event_time, observed_at, recorded_at, parser_version, content_digest, provenance, schema_version
                    ) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
                    ON CONFLICT (user_id, message_id) DO NOTHING RETURNING message_id""",
                    (user_id, value["message_id"], source_import_id, conversation_id, value["source_message_id"],
                     locator["record_index"], locator["parser_version"], value["role"], value["original_role"],
                     value["sequence"], _json_value(value["event_time"]), value["observed_at"], value["recorded_at"],
                     value["parser_version"], value["content_digest"], Jsonb(dict(value["provenance"])), value["schema_version"]),
                )
                if inserted.fetchone() is not None:
                    for ordinal, part in enumerate(value["content_parts"]):
                        connection.execute(
                            """INSERT INTO message_content_parts
                               (user_id, message_id, content_part_id, ordinal, part_type, payload)
                               VALUES (%s,%s,%s,%s,%s,%s)""",
                            (user_id, value["message_id"], part["content_part_id"], ordinal, part["type"], Jsonb(dict(part))),
                        )
                stored = self._get_message(connection, user_id, value["message_id"])
                if stored is None or stored != value:
                    if stored is None:
                        raise RecordNotFound("MESSAGE_NOT_FOUND")
                    raise RecordConflict("MESSAGE_ID_ALREADY_EXISTS")
            for sidecar in sidecars:
                if sidecar["source_import_id"] != source_import_id or sidecar["message_id"] not in message_ids:
                    raise StorageValidationError("SOURCE_TIME_SIDECAR_JOB_SCOPE_MISMATCH")
                connection.execute(
                    """INSERT INTO message_source_time_sidecars (
                        user_id, source_import_id, message_id, contract_version, adapter_version,
                        source_field_path, raw_timestamp, status, timezone_present, fractional_precision,
                        parsed_instant, semantics_evidence_ref
                    ) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,NULL,%s) ON CONFLICT DO NOTHING""",
                    (user_id, source_import_id, sidecar["message_id"], sidecar["contract_version"],
                     sidecar["adapter_version"], sidecar["source_field_path"], sidecar["raw_timestamp"],
                     sidecar["status"], sidecar["timezone_present"], sidecar["fractional_precision"], sidecar["semantics_evidence_ref"]),
                )
                stored_sidecar = connection.execute(
                    """SELECT source_import_id::text, message_id::text, contract_version, adapter_version,
                              source_field_path, raw_timestamp, status, timezone_present,
                              fractional_precision, parsed_instant, semantics_evidence_ref
                       FROM active_message_source_time_sidecars
                       WHERE user_id = %s AND source_import_id = %s AND message_id = %s
                         AND contract_version = %s AND adapter_version = %s""",
                    (user_id, source_import_id, sidecar["message_id"], sidecar["contract_version"], sidecar["adapter_version"]),
                ).fetchone()
                expected_sidecar = (source_import_id, sidecar["message_id"], sidecar["contract_version"],
                                    sidecar["adapter_version"], sidecar["source_field_path"], sidecar["raw_timestamp"],
                                    sidecar["status"], sidecar["timezone_present"], sidecar["fractional_precision"],
                                    None, sidecar["semantics_evidence_ref"])
                if stored_sidecar is None or tuple(stored_sidecar) != expected_sidecar:
                    raise RecordConflict("SOURCE_TIME_SIDECAR_VERSION_CONFLICT")
            for quarantine in quarantine_values:
                if quarantine["conversation_id"] != conversation_id:
                    raise StorageValidationError("QUARANTINE_JOB_SCOPE_MISMATCH")
                connection.execute(
                    """INSERT INTO import_quarantine_records (
                        user_id, source_import_id, conversation_id, source_record_index,
                        locator_parser_version, original_role, reason, unsupported_type, unsupported_count
                    ) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING""",
                    (user_id, source_import_id, quarantine["conversation_id"], quarantine["source_record_index"],
                     quarantine["locator_parser_version"], quarantine["original_role"], quarantine["reason"],
                     quarantine["unsupported_type"], quarantine["unsupported_count"]),
                )
                stored_quarantine = connection.execute(
                    """SELECT conversation_id, source_record_index, locator_parser_version,
                              original_role, reason, unsupported_type, unsupported_count
                       FROM import_quarantine_records WHERE user_id = %s AND source_import_id = %s
                         AND conversation_id = %s AND source_record_index = %s""",
                    (user_id, source_import_id, quarantine["conversation_id"], quarantine["source_record_index"]),
                ).fetchone()
                expected_quarantine = tuple(quarantine[key] for key in (
                    "conversation_id", "source_record_index", "locator_parser_version", "original_role",
                    "reason", "unsupported_type", "unsupported_count",
                ))
                if stored_quarantine is None or tuple(stored_quarantine) != expected_quarantine:
                    raise RecordConflict("QUARANTINE_METADATA_CONFLICT")
            if run_value is not None:
                run_id = _record_id(run_value, "extraction_run_id")
                replay_tuple = validate_replay_tuple(run_value)
                inserted_run = connection.execute(
                    """INSERT INTO extraction_runs (
                        user_id, extraction_run_id, source_import_id, idempotency_key,
                        extractor_name, extractor_version, prompt_version, provider, model,
                        schema_version, started_at, finished_at, status, attempt,
                        failure_code, metrics
                    ) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
                    ON CONFLICT (user_id, idempotency_key) DO NOTHING
                    RETURNING extraction_run_id""",
                    (
                        user_id, run_id, source_import_id, Jsonb(replay_tuple),
                        run_value["extractor_name"], run_value["extractor_version"],
                        run_value.get("prompt_version"), run_value.get("provider"),
                        run_value.get("model"), run_value["schema_version"],
                        run_value.get("started_at"), run_value.get("finished_at"),
                        run_value["status"], run_value["attempt"],
                        run_value.get("failure_code"), Jsonb(run_value.get("metrics", {})),
                    ),
                ).fetchone()
                if inserted_run is None:
                    raise RecordConflict("EXTRACTION_RUN_ALREADY_EXISTS")
                for ordinal, input_message_id in enumerate(run_value["input_message_ids"]):
                    connection.execute(
                        """INSERT INTO extraction_run_inputs (
                            user_id, extraction_run_id, source_import_id, message_id, ordinal
                        ) VALUES (%s,%s,%s,%s,%s)""",
                        (user_id, run_id, source_import_id, input_message_id, ordinal),
                    )
                canonical_messages = [
                    self._get_message(connection, user_id, message_id)
                    for message_id in run_value["input_message_ids"]
                ]
                if any(message is None for message in canonical_messages):
                    raise RecordNotFound("EXTRACTION_INPUT_MESSAGE_NOT_FOUND")
                validated_evidence_values: list[dict[str, Any]] = []
                for span in evidence_values:
                    validated = validate_evidence_span(
                        span,
                        candidate_by_id[span["observation_candidate_id"]],
                        canonical_messages,
                        canonical_source_import,
                    )
                    validated.pop("attribution", None)
                    validated_evidence_values.append(validated)
                validated_by_candidate: dict[str, list[dict[str, Any]]] = {
                    candidate_id: [] for candidate_id in candidate_by_id
                }
                for span in validated_evidence_values:
                    validated_by_candidate[span["observation_candidate_id"]].append(span)
                for candidate_id, candidate in candidate_by_id.items():
                    linked = validated_by_candidate[candidate_id]
                    candidate["candidate_status"] = (
                        "evidence_validated"
                        if linked and all(
                            span["validation_status"] == "valid"
                            and span["attribution_status"] == "direct_evidence"
                            and span["attribution_reason"] == "USER_AUTHORED_SPAN"
                            and span["label_verification"] == "verified"
                            for span in linked
                        )
                        else "quarantined"
                    )
                for candidate in candidate_values:
                    candidate_id = _record_id(candidate, "observation_candidate_id")
                    if candidate.get("source_import_id") != source_import_id:
                        raise StorageValidationError("OBSERVATION_CANDIDATE_IMPORT_SCOPE_MISMATCH")
                    connection.execute(
                        """INSERT INTO observation_candidates (
                            user_id, observation_candidate_id, source_import_id, extraction_run_id,
                            dimension_id, dimension_registry_version, claim, epistemic_type,
                            confidence, event_time, candidate_status, created_at, schema_version
                        ) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
                        (
                            user_id, candidate_id, source_import_id, run_id,
                            candidate.get("dimension_id"), candidate.get("dimension_registry_version"),
                            candidate["claim"], candidate["epistemic_type"], candidate.get("confidence"),
                            _json_value(candidate.get("event_time")), candidate["candidate_status"],
                            candidate["created_at"], candidate["schema_version"],
                        ),
                    )
                for span in validated_evidence_values:
                    span_id = _record_id(span, "evidence_span_id")
                    if span.get("source_import_id") != source_import_id:
                        raise StorageValidationError("EVIDENCE_IMPORT_SCOPE_MISMATCH")
                    connection.execute(
                        """INSERT INTO evidence_spans (
                            user_id, evidence_span_id, source_import_id, observation_candidate_id,
                            message_id, content_part_id, start_offset, end_offset, offset_unit,
                            quote_digest, validation_status, attribution_status, attribution_reason,
                            label_verification, schema_version
                        ) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
                        (
                            user_id, span_id, source_import_id, span["observation_candidate_id"],
                            span["message_id"], span["content_part_id"], span["start_offset"],
                            span["end_offset"], span["offset_unit"], span.get("quote_digest"),
                            span["validation_status"], span["attribution_status"],
                            span["attribution_reason"], span["label_verification"],
                            span["schema_version"],
                        ),
                    )
            updated = connection.execute(
                """UPDATE import_job_outcomes SET accepted_count = %s, rejected_count = %s,
                   unsupported_count = %s, quarantined_count = %s, safe_error_categories = %s,
                   updated_at = statement_timestamp() WHERE user_id = %s AND job_id = %s""",
                (counts["accepted"], counts["rejected"], counts["unsupported"], counts["quarantined"], categories, user_id, job_id),
            )
            if updated.rowcount != 1:
                raise RecordNotFound("IMPORT_JOB_OUTCOME_NOT_FOUND")
            live_lease = connection.execute(
                "SELECT lease_expires_at > clock_timestamp() FROM conversation_jobs WHERE user_id = %s AND job_id = %s AND lease_token = %s",
                (user_id, job_id, lease_token),
            ).fetchone()
            if live_lease is None or not live_lease[0]:
                raise RecordConflict("JOB_LEASE_FENCED")
            changed = connection.execute(
                "SELECT lease_expires_at > clock_timestamp(), source_imports.retention_due_at > clock_timestamp() FROM conversation_jobs JOIN source_imports USING (user_id, source_import_id) WHERE conversation_jobs.user_id = %s AND job_id = %s AND lease_token = %s",
                (user_id, job_id, lease_token),
            ).fetchone()
            if changed is None or not changed[0]:
                raise RecordConflict("JOB_LEASE_FENCED")
            if not changed[1]:
                raise RecordConflict("IMPORT_FENCE_ACTIVE")
            changed = connection.execute(
                """UPDATE conversation_jobs SET state = 'succeeded', lease_owner = NULL,
                   lease_token = NULL, lease_expires_at = NULL, finished_at = statement_timestamp(),
                   updated_at = statement_timestamp() WHERE user_id = %s AND job_id = %s
                   AND state = 'running' AND lease_token = %s AND lease_expires_at > clock_timestamp()""",
                (user_id, job_id, lease_token),
            ).rowcount
            if not changed:
                raise RecordConflict("JOB_LEASE_FENCED")
            terminal_guard = connection.execute(
                """SELECT status FROM source_imports WHERE user_id = %s AND source_import_id = %s
                   AND status = 'processing' AND consent_status = 'verified'
                     AND retention_due_at > clock_timestamp() FOR UPDATE""", (user_id, source_import_id),
            ).fetchone()
            if terminal_guard is None:
                raise RecordConflict("IMPORT_FENCE_ACTIVE")
            connection.execute(
                """UPDATE source_imports SET status = CASE WHEN EXISTS (
                       SELECT 1 FROM conversation_jobs j WHERE j.user_id = %s AND j.source_import_id = %s
                         AND j.job_type = 'ingest_conversation' AND j.state NOT IN ('succeeded','terminal_failed','cancelled')
                   ) THEN status WHEN EXISTS (
                       SELECT 1 FROM import_job_outcomes o WHERE o.user_id = %s AND o.source_import_id = %s
                         AND (o.rejected_count > 0 OR o.unsupported_count > 0 OR o.quarantined_count > 0 OR cardinality(o.safe_error_categories) > 0)
                   ) OR EXISTS (
                       SELECT 1 FROM conversation_jobs j WHERE j.user_id = %s AND j.source_import_id = %s
                         AND j.job_type = 'ingest_conversation' AND j.state = 'terminal_failed'
                   ) THEN 'completed_with_errors' ELSE 'completed' END
                   WHERE user_id = %s AND source_import_id = %s AND status = 'processing'
                     AND consent_status = 'verified' AND retention_due_at > clock_timestamp()""",
                (user_id, source_import_id, user_id, source_import_id, user_id, source_import_id,
                 user_id, source_import_id),
            )
            return {"job_state": "succeeded", "source_import_id": source_import_id}

    def claim_next_job(self, user_id: str, worker_id: str, *, lease_seconds: int = 60) -> dict[str, Any] | None:
        """Claim one due job; returned lease token fences stale workers."""
        _require_user(user_id)
        if not isinstance(worker_id, str) or not worker_id or len(worker_id) > 128:
            raise StorageValidationError("INVALID_WORKER_ID")
        if not isinstance(lease_seconds, int) or not 1 <= lease_seconds <= 3600:
            raise StorageValidationError("INVALID_LEASE_SECONDS")
        token = uuid4()
        with self._transaction() as connection:
            _set_tenant(connection, user_id)
            _epoch, _tenant_disabled, *_ = self._lock_tenant_control(connection, user_id)
            if _tenant_disabled:
                raise RecordConflict("TENANT_DATA_DISABLED")
            connection.execute(
                """UPDATE conversation_jobs SET state = 'terminal_failed',
                   lease_owner = NULL, lease_token = NULL, lease_expires_at = NULL,
                   last_error_code = 'LEASE_EXPIRED_MAX_ATTEMPTS',
                   finished_at = statement_timestamp(), updated_at = statement_timestamp()
                   WHERE user_id = %s AND state = 'running' AND attempts >= max_attempts
                     AND lease_expires_at <= statement_timestamp()""",
                (user_id,),
            )
            row = connection.execute(
                """WITH candidate AS (
                    SELECT j.user_id, j.job_id FROM conversation_jobs j
                    JOIN source_imports i USING (user_id, source_import_id)
                    WHERE j.user_id = %s AND (
                        (j.state IN ('queued', 'retryable_failed') AND j.available_at <= statement_timestamp())
                        OR (j.state = 'running' AND j.lease_expires_at <= statement_timestamp())
                    ) AND j.attempts < j.max_attempts
                      AND i.status NOT IN ('deletion_pending', 'deleted')
                      AND i.retention_due_at > clock_timestamp()
                    ORDER BY j.available_at, j.created_at
                    FOR UPDATE OF i, j SKIP LOCKED LIMIT 1
                ) UPDATE conversation_jobs j SET state = 'running', attempts = attempts + 1,
                    lease_owner = %s, lease_token = %s,
                    lease_expires_at = statement_timestamp() + (%s * interval '1 second'),
                    updated_at = statement_timestamp()
                FROM candidate c WHERE j.user_id = c.user_id AND j.job_id = c.job_id
                RETURNING j.job_id, j.source_import_id, j.conversation_id, j.job_type,
                    j.job_version, j.attempts, j.lease_token, j.lease_expires_at""",
                (user_id, worker_id, token, lease_seconds),
            ).fetchone()
            if row is None:
                return None
            return {"job_id": str(row[0]), "source_import_id": str(row[1]),
                    "conversation_id": str(row[2]) if row[2] else None,
                    "job_type": row[3], "job_version": row[4], "attempts": row[5],
                    "lease_token": str(row[6]), "lease_expires_at": row[7]}

    def claim_next_outbox_event(
        self, user_id: str, worker_id: str, *, lease_seconds: int = 60
    ) -> dict[str, Any] | None:
        """Lease a content-free outbox event for at-least-once delivery."""
        _require_user(user_id)
        if not isinstance(worker_id, str) or not worker_id or len(worker_id) > 128:
            raise StorageValidationError("INVALID_WORKER_ID")
        if not isinstance(lease_seconds, int) or not 1 <= lease_seconds <= 3600:
            raise StorageValidationError("INVALID_LEASE_SECONDS")
        token = uuid4()
        with self._transaction() as connection:
            _set_tenant(connection, user_id)
            _epoch, _tenant_disabled, *_ = self._lock_tenant_control(connection, user_id)
            if _tenant_disabled:
                # Only deletion events may be claimed after the tenant fence.
                event = connection.execute(
                    """SELECT e.event_id, e.source_import_id, e.job_id, e.event_type,
                              e.idempotency_key, e.lease_token, e.lease_expires_at FROM job_outbox_events e
                       WHERE e.user_id=%s AND e.event_type='deletion_requested'
                         AND e.delivered_at IS NULL AND (e.lease_expires_at IS NULL
                              OR e.lease_expires_at <= statement_timestamp())
                       ORDER BY e.created_at FOR UPDATE SKIP LOCKED LIMIT 1""", (user_id,),
                ).fetchone()
                if event is None:
                    return None
                deletion_token = uuid4()
                connection.execute("SELECT set_config('eidos.tenant_delete_transition', 'on', true)")
                lease_until = connection.execute(
                    """UPDATE job_outbox_events SET lease_owner=%s, lease_token=%s,
                       lease_expires_at=statement_timestamp() + (%s * interval '1 second'),
                       delivery_attempts=delivery_attempts+1
                       WHERE user_id=%s AND event_id=%s AND delivered_at IS NULL
                       RETURNING lease_expires_at""",
                    (worker_id, deletion_token, lease_seconds, user_id, event[0]),
                ).fetchone()[0]
                return {"event_id": str(event[0]), "source_import_id": str(event[1]),
                        "job_id": str(event[2]) if event[2] else None, "event_type": event[3],
                        "idempotency_key": event[4], "lease_token": str(deletion_token),
                        "lease_expires_at": lease_until}
            row = connection.execute(
                """WITH candidate AS (
                    SELECT e.user_id, e.event_id FROM job_outbox_events e
                    JOIN source_imports i USING (user_id, source_import_id)
                    WHERE e.user_id = %s AND e.delivered_at IS NULL
                      AND e.available_at <= statement_timestamp()
                      AND (e.lease_expires_at IS NULL OR e.lease_expires_at <= statement_timestamp())
                      AND (i.status = 'deletion_pending' OR
                           (i.status <> 'deleted' AND i.retention_due_at > clock_timestamp()))
                    ORDER BY (e.event_type <> 'deletion_requested'), e.available_at, e.created_at
                    FOR UPDATE OF i, e SKIP LOCKED LIMIT 1
                ) UPDATE job_outbox_events e SET lease_owner = %s, lease_token = %s,
                    lease_expires_at = statement_timestamp() + (%s * interval '1 second'),
                    delivery_attempts = delivery_attempts + 1
                FROM candidate c WHERE e.user_id = c.user_id AND e.event_id = c.event_id
                RETURNING e.event_id, e.source_import_id, e.job_id, e.event_type,
                    e.idempotency_key, e.lease_token, e.lease_expires_at""",
                (user_id, worker_id, token, lease_seconds),
            ).fetchone()
            if row is None:
                return None
            return {"event_id": str(row[0]), "source_import_id": str(row[1]),
                    "job_id": str(row[2]) if row[2] else None, "event_type": row[3],
                    "idempotency_key": row[4], "lease_token": str(row[5]),
                    "lease_expires_at": row[6]}

    def mark_outbox_delivered(self, user_id: str, event_id: str, lease_token: str) -> None:
        """Acknowledge delivery once; expired or superseded leases cannot ack."""
        _require_user(user_id)
        _record_id({"event_id": event_id}, "event_id")
        _internal_id(lease_token, "lease_token")
        with self._transaction() as connection:
            _set_tenant(connection, user_id)
            _epoch, _tenant_disabled, *_ = self._lock_tenant_control(connection, user_id)
            if _tenant_disabled:
                event_row = connection.execute(
                    "SELECT event_type, lease_token FROM job_outbox_events WHERE user_id=%s AND event_id=%s",
                    (user_id, event_id),
                ).fetchone()
                if event_row is None or event_row[0] != "deletion_requested":
                    raise RecordConflict("TENANT_DATA_DISABLED")
                if str(event_row[1]) != lease_token:
                    raise RecordConflict("OUTBOX_LEASE_FENCED")
                connection.execute("SELECT set_config('eidos.tenant_delete_transition', 'on', true)")
            changed = connection.execute(
                """UPDATE job_outbox_events SET delivered_at = statement_timestamp(),
                   lease_owner = NULL, lease_token = NULL, lease_expires_at = NULL
                   WHERE user_id = %s AND event_id = %s AND lease_token = %s
                     AND lease_expires_at > statement_timestamp() AND delivered_at IS NULL""",
                (user_id, event_id, lease_token),
            ).rowcount
            if not changed:
                raise RecordConflict("OUTBOX_LEASE_FENCED")

    def renew_job_lease(
        self, user_id: str, job_id: str, lease_token: str, *, lease_seconds: int = 60
    ) -> None:
        """Extend a live lease only while its import remains active."""
        _require_user(user_id)
        _record_id({"job_id": job_id}, "job_id")
        _internal_id(lease_token, "lease_token")
        if not isinstance(lease_seconds, int) or not 1 <= lease_seconds <= 3600:
            raise StorageValidationError("INVALID_LEASE_SECONDS")
        with self._transaction() as connection:
            _set_tenant(connection, user_id)
            _epoch, _tenant_disabled, *_ = self._lock_tenant_control(connection, user_id)
            if _tenant_disabled:
                raise RecordConflict("TENANT_DATA_DISABLED")
            parent = connection.execute(
                """SELECT status
                   FROM source_imports WHERE user_id = %s AND source_import_id = (
                       SELECT source_import_id FROM conversation_jobs
                       WHERE user_id = %s AND job_id = %s)
                   FOR UPDATE""", (user_id, user_id, job_id),
            ).fetchone()
            active_after_lock = None if parent is None else connection.execute(
                """SELECT i.retention_due_at > clock_timestamp()
                   FROM source_imports i JOIN conversation_jobs j USING (user_id, source_import_id)
                   WHERE i.user_id = %s AND j.user_id = %s AND j.job_id = %s""",
                (user_id, user_id, job_id),
            ).fetchone()[0]
            if parent is None or parent[0] in {"deletion_pending", "deleted"} or not active_after_lock:
                raise RecordConflict("JOB_LEASE_FENCED")
            changed = connection.execute(
                """UPDATE conversation_jobs j SET
                   lease_expires_at = statement_timestamp() + (%s * interval '1 second'),
                   updated_at = statement_timestamp()
                   FROM source_imports i
                   WHERE j.user_id = %s AND j.job_id = %s AND j.state = 'running'
                     AND j.lease_token = %s AND j.lease_expires_at > statement_timestamp()
                     AND i.user_id = j.user_id AND i.source_import_id = j.source_import_id
                     AND i.status NOT IN ('deletion_pending', 'deleted')
                     AND i.retention_due_at > clock_timestamp()""",
                (lease_seconds, user_id, job_id, lease_token),
            ).rowcount
            if not changed:
                raise RecordConflict("JOB_LEASE_FENCED")

    def finish_job(
        self, user_id: str, job_id: str, lease_token: str, *,
        outcome: str, error_code: str | None = None,
    ) -> str:
        """Finish a leased attempt; transient failures get five retries after the initial run."""
        _require_user(user_id)
        _record_id({"job_id": job_id}, "job_id")
        _internal_id(lease_token, "lease_token")
        if outcome not in {"succeeded", "transient_failure", "permanent_failure"}:
            raise StorageValidationError("INVALID_JOB_OUTCOME")
        if error_code is not None and (not isinstance(error_code, str) or
                                       not re.fullmatch(r"[A-Z0-9_]{1,96}", error_code)):
            raise StorageValidationError("INVALID_JOB_ERROR_CODE")
        with self._transaction() as connection:
            _set_tenant(connection, user_id)
            _epoch, _tenant_disabled, *_ = self._lock_tenant_control(connection, user_id)
            if _tenant_disabled:
                raise RecordConflict("TENANT_DATA_DISABLED")
            row = connection.execute(
                """SELECT j.attempts, j.max_attempts, j.source_import_id, j.job_type,
                          j.lease_token, i.status, i.consent_status
                   FROM conversation_jobs j JOIN source_imports i
                     ON i.user_id = j.user_id AND i.source_import_id = j.source_import_id
                   WHERE j.user_id = %s AND j.job_id = %s
                   AND state = 'running' AND lease_token = %s
                   FOR UPDATE OF i, j""",
                (user_id, job_id, lease_token),
            ).fetchone()
            if row is None or str(row[4]) != lease_token:
                raise RecordConflict("JOB_LEASE_FENCED")
            attempts, max_attempts, source_import_id, job_type = row[:4]
            live = connection.execute(
                """SELECT j.lease_expires_at > clock_timestamp(), i.retention_due_at > clock_timestamp(),
                          i.status, i.consent_status
                   FROM conversation_jobs j JOIN source_imports i
                     ON i.user_id = j.user_id AND i.source_import_id = j.source_import_id
                   WHERE j.user_id = %s AND j.job_id = %s""", (user_id, job_id),
            ).fetchone()
            if live is None or not live[0]:
                raise RecordConflict("JOB_LEASE_FENCED")
            if job_type in {"ingest_import", "ingest_conversation"} and (
                not live[1] or live[2] != "processing" or live[3] != "verified"
            ):
                raise RecordConflict("IMPORT_FENCE_ACTIVE")
            if outcome == "succeeded":
                state, delay = "succeeded", 0
            elif outcome == "permanent_failure" or attempts >= max_attempts:
                state, delay = "terminal_failed", 0
            else:
                state = "retryable_failed"
                base = min(3600, 2 ** attempts * 30)
                jitter = int(hashlib.sha256(f"{job_id}:{attempts}".encode()).hexdigest()[:4], 16) % max(1, base // 4)
                delay = base + jitter
            connection.execute(
                """UPDATE conversation_jobs SET state = %s,
                   available_at = statement_timestamp() + (%s * interval '1 second'),
                   lease_owner = NULL, lease_token = NULL, lease_expires_at = NULL,
                   last_error_code = %s,
                   finished_at = CASE WHEN %s IN ('succeeded', 'terminal_failed')
                                      THEN statement_timestamp() ELSE NULL END,
                   updated_at = statement_timestamp()
                   WHERE user_id = %s AND job_id = %s""",
                (state, delay, error_code, state, user_id, job_id),
            )
            if state == "terminal_failed" and job_type == "ingest_import":
                connection.execute(
                    """UPDATE source_imports SET status = 'failed'
                       WHERE user_id = %s AND source_import_id = %s AND status = 'processing'
                         AND consent_status = 'verified' AND retention_due_at > clock_timestamp()""",
                    (user_id, source_import_id),
                )
            elif state == "terminal_failed" and job_type == "ingest_conversation":
                connection.execute(
                    """UPDATE source_imports SET status = 'completed_with_errors'
                       WHERE user_id = %s AND source_import_id = %s AND status = 'processing'
                         AND consent_status = 'verified' AND retention_due_at > clock_timestamp()
                         AND NOT EXISTS (SELECT 1 FROM conversation_jobs pending
                           WHERE pending.user_id = %s AND pending.source_import_id = %s
                             AND pending.job_type = 'ingest_conversation'
                             AND pending.state NOT IN ('succeeded', 'terminal_failed', 'cancelled'))""",
                    (user_id, source_import_id, user_id, source_import_id),
                )
            return state

    def get_deletion_manifest(self, user_id: str, source_import_id: str) -> list[dict[str, Any]]:
        """Read a tenant's deletion step status and evidence references."""
        _require_user(user_id)
        with self._transaction() as connection:
            _set_tenant(connection, user_id)
            control = self._lock_existing_tenant_control(connection, user_id)
            if control is not None and control[1]:
                return []
            rows = connection.execute(
                """SELECT step_name, state, attempts, last_error_code, evidence_ref, result_code
                   FROM import_deletion_steps WHERE user_id = %s AND source_import_id = %s
                   ORDER BY step_name""", (user_id, source_import_id),
            ).fetchall()
            return [dict(step_name=r[0], state=r[1], attempts=r[2], last_error_code=r[3],
                         evidence_ref=r[4], result_code=r[5]) for r in rows]

    def record_deletion_step(
        self, user_id: str, source_import_id: str, step_name: str, *,
        state: str, evidence_ref: str | None = None, result_code: str | None = None,
        error_code: str | None = None,
    ) -> None:
        """Record idempotent cleanup progress; verified status requires evidence."""
        _require_user(user_id)
        if step_name not in {"postgres_rows", "live_index_cache", "object_versions", "provider_copies", "backups"}:
            raise StorageValidationError("INVALID_DELETION_STEP")
        if state not in {"in_progress", "retryable_failed", "verified"}:
            raise StorageValidationError("INVALID_DELETION_STEP_STATE")
        if state == "verified" and (not evidence_ref or not result_code):
            raise StorageValidationError("DELETION_EVIDENCE_REQUIRED")
        with self._transaction() as connection:
            _set_tenant(connection, user_id)
            _epoch, _tenant_disabled, tenant_state, *_ = self._lock_tenant_control(connection, user_id)
            if _tenant_disabled and tenant_state != "pending":
                raise RecordConflict("TENANT_DATA_DISABLED")
            if _tenant_disabled and tenant_state == "pending":
                connection.execute("SELECT set_config('eidos.tenant_delete_transition', 'on', true)")
            parent = connection.execute(
                """SELECT status FROM source_imports
                   WHERE user_id = %s AND source_import_id = %s FOR UPDATE""",
                (user_id, source_import_id),
            ).fetchone()
            if _tenant_disabled and tenant_state == "pending":
                connection.execute("SELECT set_config('eidos.tenant_delete_transition', 'on', true)")
            if parent is None or parent[0] != "deletion_pending":
                raise RecordNotFound("DELETION_STEP_NOT_FOUND")
            updated = connection.execute(
                """UPDATE import_deletion_steps SET state = %s, attempts = attempts + 1,
                   evidence_ref = %s, result_code = %s, last_error_code = %s,
                   updated_at = transaction_timestamp()
                   WHERE user_id = %s AND source_import_id = %s AND step_name = %s
                   AND EXISTS (SELECT 1 FROM source_imports i WHERE i.user_id = %s
                     AND i.source_import_id = %s AND i.status = 'deletion_pending')""",
                (state, evidence_ref if state == "verified" else None,
                 result_code if state == "verified" else None,
                 error_code if state == "retryable_failed" else None,
                 user_id, source_import_id, step_name, user_id, source_import_id),
            ).rowcount
            if not updated:
                raise RecordNotFound("DELETION_STEP_NOT_FOUND")

    def finalize_import_deletion(self, user_id: str, source_import_id: str) -> None:
        """Set deleted only after every required step has evidence-backed verification."""
        _require_user(user_id)
        with self._transaction() as connection:
            _set_tenant(connection, user_id)
            _epoch, _tenant_disabled, tenant_state, *_ = self._lock_tenant_control(connection, user_id)
            if _tenant_disabled and tenant_state != "pending":
                raise RecordConflict("TENANT_DATA_DISABLED")
            if _tenant_disabled:
                connection.execute("SELECT set_config('eidos.tenant_delete_transition', 'on', true)")
            updated = connection.execute(
                """UPDATE source_imports SET status = 'deleted'
                   WHERE user_id = %s AND source_import_id = %s AND status = 'deletion_pending'
                   AND (SELECT count(*) FROM import_deletion_steps s
                        WHERE s.user_id = %s AND s.source_import_id = %s) = 5
                   AND NOT EXISTS (SELECT 1 FROM import_deletion_steps s
                        WHERE s.user_id = %s AND s.source_import_id = %s
                          AND (s.state <> 'verified' OR s.evidence_ref IS NULL OR s.result_code IS NULL))""",
                (user_id, source_import_id, user_id, source_import_id, user_id, source_import_id),
            ).rowcount
            if not updated:
                raise RecordConflict("DELETION_EVIDENCE_INCOMPLETE")

    def get_import_lifecycle(self, user_id: str, source_import_id: str) -> dict[str, Any] | None:
        """Return only lifecycle metadata, including for a fenced import."""
        _require_user(user_id)
        with self._transaction() as connection:
            _set_tenant(connection, user_id)
            control = self._lock_existing_tenant_control(connection, user_id)
            if control is not None and control[1]:
                return None
            row = connection.execute(
                """SELECT i.status, i.accepted_at, i.retention_due_at, d.requested_at, d.reason
                   FROM source_imports i LEFT JOIN source_import_deletion_requests d
                     ON d.user_id = i.user_id AND d.source_import_id = i.source_import_id
                   WHERE i.user_id = %s AND i.source_import_id = %s""",
                (user_id, source_import_id),
            ).fetchone()
            if row is None:
                return None
            return {
                "status": row[0], "accepted_at": row[1], "retention_due_at": row[2],
                "deletion_requested_at": row[3], "deletion_reason": row[4],
            }

    def mark_expired_imports_pending(self, user_id: str) -> int:
        """Fence only this tenant's imports whose UTC retention deadline has passed."""
        _require_user(user_id)
        with self._transaction() as connection:
            _set_tenant(connection, user_id)
            _epoch, _tenant_disabled, *_ = self._lock_tenant_control(connection, user_id)
            if _tenant_disabled:
                return 0
            connection.execute("SELECT set_config('eidos.tenant_delete_transition', 'on', true)")
            rows = connection.execute(
                """UPDATE source_imports SET status = 'deletion_pending'
                   WHERE user_id = %s AND retention_due_at <= clock_timestamp()
                     AND status NOT IN ('deletion_pending', 'deleted')
                   RETURNING source_import_id""",
                (user_id,),
            ).fetchall()
            for (import_id,) in rows:
                connection.execute(
                    """INSERT INTO source_import_deletion_requests
                       (user_id, source_import_id, reason) VALUES (%s, %s, 'retention_expired')
                       ON CONFLICT (user_id, source_import_id) DO NOTHING""",
                    (user_id, import_id),
                )
            return len(rows)

    def revoke_import_consent(self, user_id: str, consent_record_id: str) -> int:
        """Mark matching imports revoked and fenced; consent records remain owner-managed."""
        _require_user(user_id)
        _record_id({"consent_record_id": consent_record_id}, "consent_record_id")
        with self._transaction() as connection:
            _set_tenant(connection, user_id)
            _epoch, _tenant_disabled, *_ = self._lock_tenant_control(connection, user_id)
            if _tenant_disabled:
                return 0
            rows = connection.execute(
                """UPDATE source_imports SET consent_status = 'revoked', status = 'deletion_pending'
                   WHERE user_id = %s AND consent_record_id = %s
                     AND status NOT IN ('deletion_pending', 'deleted')
                   RETURNING source_import_id""",
                (user_id, consent_record_id),
            ).fetchall()
            for (import_id,) in rows:
                connection.execute(
                    """INSERT INTO source_import_deletion_requests
                       (user_id, source_import_id, reason) VALUES (%s, %s, 'consent_revoked')
                       ON CONFLICT (user_id, source_import_id) DO NOTHING""",
                    (user_id, import_id),
                )
            return len(rows)

    @staticmethod
    def _get_source_import(
        connection: psycopg.Connection[Any], user_id: str, source_import_id: str
    ) -> dict[str, Any] | None:
        row = connection.execute(
            """
            SELECT source_import_id, user_id, source_type, source_content_hash,
                   consent_record_id, consent_version, consent_scope_ids, consent_status,
                   status, observed_at, recorded_at, source_locator, parser_name,
                   parser_version, failure_code, failure_code_present, schema_version
            FROM source_imports
            WHERE user_id = %s AND source_import_id = %s
              AND status NOT IN ('deletion_pending', 'deleted')
              AND retention_due_at > clock_timestamp()
            """,
            (user_id, source_import_id),
        ).fetchone()
        if row is None:
            return None
        result = {
            "source_import_id": _string_id(row[0]),
            "user_id": row[1],
            "source_type": row[2],
            "source_content_hash": row[3],
            "consent_record_id": _string_id(row[4]),
            "consent_version": row[5],
            "consent_scope_ids": row[6],
            "consent_status": row[7],
            "status": row[8],
            "observed_at": row[9],
            "recorded_at": row[10],
            "source_locator": row[11],
            "parser_name": row[12],
            "parser_version": row[13],
            "schema_version": row[16],
        }
        if row[15]:
            result["failure_code"] = row[14]
        return result

    def create_message(self, user_id: str, record: Mapping[str, Any]) -> dict[str, Any]:
        value = _owner_record(user_id, record)
        message_id = _record_id(value, "message_id")
        source_import_id = _record_id(value, "source_import_id")
        parts = value.get("content_parts")
        if not isinstance(parts, list) or not parts:
            raise StorageValidationError("INVALID_CONTENT_PARTS")
        if any(not isinstance(part, Mapping) for part in parts):
            raise StorageValidationError("INVALID_CONTENT_PARTS")
        part_ids = [part.get("content_part_id") for part in parts]
        if any(not isinstance(part_id, str) for part_id in part_ids):
            raise StorageValidationError("INVALID_CONTENT_PART_ID")
        if len(set(part_ids)) != len(part_ids):
            raise StorageValidationError("DUPLICATE_CONTENT_PART_ID")
        for part in parts:
            _record_id(part, "content_part_id")

        locator = value["source_record_locator"]
        if not isinstance(locator, Mapping):
            raise StorageValidationError("INVALID_SOURCE_RECORD_LOCATOR")
        if locator.get("conversation_id") != value.get("conversation_id"):
            raise StorageValidationError("SOURCE_RECORD_LOCATOR_MISMATCH")
        if (
            not isinstance(locator.get("record_index"), int)
            or isinstance(locator.get("record_index"), bool)
            or locator["record_index"] < 0
            or not isinstance(locator.get("parser_version"), str)
            or not locator["parser_version"]
        ):
            raise StorageValidationError("INVALID_SOURCE_RECORD_LOCATOR")
        provenance = value["provenance"]
        if not isinstance(provenance, Mapping):
            raise StorageValidationError("INVALID_PROVENANCE")

        with self._transaction(user_id) as connection:
            cursor = connection.execute(
                """
                INSERT INTO messages (
                    user_id, message_id, source_import_id, conversation_id,
                    source_message_id, source_record_index, locator_parser_version,
                    role, original_role, sequence, event_time, observed_at, recorded_at,
                    parser_version, content_digest, provenance, schema_version
                ) VALUES (
                    %s, %s, %s, %s, %s, %s, %s,
                    %s, %s, %s, %s, %s, %s, %s, %s, %s, %s
                )
                ON CONFLICT (user_id, message_id) DO NOTHING
                RETURNING message_id
                """,
                (
                    user_id,
                    message_id,
                    source_import_id,
                    value["conversation_id"],
                    value["source_message_id"],
                    locator["record_index"],
                    locator["parser_version"],
                    value["role"],
                    value["original_role"],
                    value["sequence"],
                    _json_value(value["event_time"]),
                    value["observed_at"],
                    value["recorded_at"],
                    value["parser_version"],
                    value["content_digest"],
                    Jsonb(dict(provenance)),
                    value["schema_version"],
                ),
            )
            inserted = cursor.fetchone() is not None
            if inserted:
                for ordinal, part in enumerate(parts):
                    part_value = dict(part)
                    part_id = _record_id(part_value, "content_part_id")
                    connection.execute(
                        """
                        INSERT INTO message_content_parts (
                            user_id, message_id, content_part_id, ordinal, part_type, payload
                        ) VALUES (%s, %s, %s, %s, %s, %s)
                        """,
                        (user_id, message_id, part_id, ordinal, part_value["type"], Jsonb(part_value)),
                    )
            stored = self._get_message(connection, user_id, message_id)
            if stored is None:
                raise RecordNotFound("MESSAGE_NOT_FOUND")
            if not inserted and stored != value:
                raise RecordConflict("MESSAGE_ID_ALREADY_EXISTS")
            return stored

    def get_message(self, user_id: str, message_id: str) -> dict[str, Any] | None:
        _require_user(user_id)
        with self._transaction(user_id) as connection:
            return self._get_message(connection, user_id, message_id)

    def list_messages(self, user_id: str, source_import_id: str) -> list[dict[str, Any]]:
        _require_user(user_id)
        with self._transaction(user_id) as connection:
            rows = connection.execute(
                """SELECT m.message_id FROM messages m JOIN source_imports i
                   ON i.user_id = m.user_id AND i.source_import_id = m.source_import_id
                   WHERE m.user_id = %s AND m.source_import_id = %s
                     AND i.status NOT IN ('deletion_pending', 'deleted')
                     AND i.retention_due_at > clock_timestamp()
                   ORDER BY m.sequence, m.message_id""",
                (user_id, source_import_id),
            ).fetchall()
            records = [self._get_message(connection, user_id, _string_id(row[0])) for row in rows]
            return [record for record in records if record is not None]

    def create_source_time_sidecar(
        self, user_id: str, record: Mapping[str, Any]
    ) -> dict[str, Any]:
        """Persist immutable, versioned source-time provenance for one message."""
        value = _source_time_sidecar_record(user_id, record)
        with self._transaction() as connection:
            _set_tenant(connection, user_id)
            _epoch, _tenant_disabled, *_ = self._lock_tenant_control(connection, user_id)
            if _tenant_disabled:
                raise RecordConflict("TENANT_DATA_DISABLED")
            connection.execute(
                "SELECT set_config('eidos.tenant_id', %s, true)", (user_id,)
            )
            connection.execute(
                """INSERT INTO message_source_time_sidecars (
                       user_id, source_import_id, message_id, contract_version,
                       adapter_version, source_field_path, raw_timestamp, status,
                       timezone_present, fractional_precision, parsed_instant,
                       semantics_evidence_ref
                   ) VALUES (
                       %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, NULL, %s
                   )
                   ON CONFLICT DO NOTHING""",
                (
                    user_id,
                    value["source_import_id"],
                    value["message_id"],
                    value["contract_version"],
                    value["adapter_version"],
                    value["source_field_path"],
                    value["raw_timestamp"],
                    value["status"],
                    value["timezone_present"],
                    value["fractional_precision"],
                    value["semantics_evidence_ref"],
                ),
            )
            stored = self._get_source_time_sidecar(
                connection,
                user_id,
                value["source_import_id"],
                value["message_id"],
                value["contract_version"],
                value["adapter_version"],
            )
            if stored is None:
                raise RecordNotFound("SOURCE_TIME_SIDECAR_NOT_FOUND")
            if stored != value:
                raise RecordConflict("SOURCE_TIME_SIDECAR_VERSION_CONFLICT")
            return stored

    def list_source_time_sidecars(
        self, user_id: str, source_import_id: str, message_id: str
    ) -> list[dict[str, Any]]:
        """List only active sidecars for this tenant, import, and message."""
        _require_user(user_id)
        _record_id({"source_import_id": source_import_id}, "source_import_id")
        _record_id({"message_id": message_id}, "message_id")
        with self._transaction() as connection:
            _set_tenant(connection, user_id)
            _epoch, _tenant_disabled, *_ = self._lock_tenant_control(connection, user_id)
            if _tenant_disabled:
                return []
            connection.execute(
                "SELECT set_config('eidos.tenant_id', %s, true)", (user_id,)
            )
            rows = connection.execute(
                """SELECT source_import_id, message_id, contract_version,
                          adapter_version, source_field_path, raw_timestamp, status,
                          timezone_present, fractional_precision, parsed_instant,
                          semantics_evidence_ref
                   FROM active_message_source_time_sidecars
                   WHERE user_id = %s AND source_import_id = %s AND message_id = %s
                   ORDER BY contract_version, adapter_version""",
                (user_id, source_import_id, message_id),
            ).fetchall()
            return [self._sidecar_record(user_id, row) for row in rows]

    @staticmethod
    def _get_source_time_sidecar(
        connection: psycopg.Connection[Any],
        user_id: str,
        source_import_id: str,
        message_id: str,
        contract_version: str,
        adapter_version: str,
    ) -> dict[str, Any] | None:
        row = connection.execute(
            """SELECT source_import_id, message_id, contract_version,
                      adapter_version, source_field_path, raw_timestamp, status,
                      timezone_present, fractional_precision, parsed_instant,
                      semantics_evidence_ref
               FROM active_message_source_time_sidecars
               WHERE user_id = %s AND source_import_id = %s AND message_id = %s
                 AND contract_version = %s AND adapter_version = %s""",
            (user_id, source_import_id, message_id, contract_version, adapter_version),
        ).fetchone()
        return CanonicalStorage._sidecar_record(user_id, row) if row is not None else None

    @staticmethod
    def _sidecar_record(user_id: str, row: tuple[Any, ...]) -> dict[str, Any]:
        return {
            "contract_version": row[2],
            "user_id": user_id,
            "source_import_id": _string_id(row[0]),
            "message_id": _string_id(row[1]),
            "adapter_version": row[3],
            "source_field_path": list(row[4]),
            "raw_timestamp": row[5],
            "status": row[6],
            "timezone_present": row[7],
            "fractional_precision": row[8],
            "parsed_instant": row[9].isoformat() if row[9] is not None else None,
            "semantics_evidence_ref": row[10],
        }

    @staticmethod
    def _import_is_active_now(
        connection: psycopg.Connection[Any], user_id: str, source_import_id: str
    ) -> bool:
        return connection.execute(
            """SELECT status NOT IN ('deletion_pending', 'deleted')
                      AND retention_due_at > clock_timestamp()
               FROM source_imports
               WHERE user_id = %s AND source_import_id = %s""",
            (user_id, source_import_id),
        ).fetchone() == (True,)

    @staticmethod
    def _get_message(
        connection: psycopg.Connection[Any], user_id: str, message_id: str
    ) -> dict[str, Any] | None:
        row = connection.execute(
            """
            SELECT m.message_id, m.user_id, m.source_import_id, m.conversation_id, m.source_message_id,
                   m.source_record_index, m.locator_parser_version, m.role, m.original_role, m.sequence,
                   m.event_time, m.observed_at, m.recorded_at, m.parser_version, m.content_digest,
                   m.provenance, m.schema_version
            FROM messages m JOIN source_imports i
              ON i.user_id = m.user_id AND i.source_import_id = m.source_import_id
            WHERE m.user_id = %s AND m.message_id = %s
              AND i.status NOT IN ('deletion_pending', 'deleted')
              AND i.retention_due_at > clock_timestamp()
            FOR SHARE OF i
            """,
            (user_id, message_id),
        ).fetchone()
        if row is None:
            return None
        source_import_id = _string_id(row[2])
        if not CanonicalStorage._import_is_active_now(connection, user_id, source_import_id):
            return None
        part_rows = connection.execute(
            """
            SELECT p.payload FROM message_content_parts p
            JOIN messages m ON m.user_id = p.user_id AND m.message_id = p.message_id
            JOIN source_imports i ON i.user_id = m.user_id AND i.source_import_id = m.source_import_id
            WHERE p.user_id = %s AND p.message_id = %s
              AND i.status NOT IN ('deletion_pending', 'deleted')
              AND i.retention_due_at > clock_timestamp()
            ORDER BY p.ordinal
            """,
            (user_id, message_id),
        ).fetchall()
        if not CanonicalStorage._import_is_active_now(connection, user_id, source_import_id):
            return None
        return {
            "message_id": _string_id(row[0]),
            "user_id": row[1],
            "source_import_id": _string_id(row[2]),
            "conversation_id": row[3],
            "source_message_id": row[4],
            "source_record_locator": {
                "conversation_id": row[3],
                "record_index": row[5],
                "parser_version": row[6],
            },
            "role": row[7],
            "original_role": row[8],
            "sequence": row[9],
            "content_parts": [part_row[0] for part_row in part_rows],
            "event_time": row[10],
            "observed_at": row[11],
            "recorded_at": row[12],
            "parser_version": row[13],
            "content_digest": row[14],
            "provenance": row[15],
            "schema_version": row[16],
        }

    def create_or_get_extraction_run(
        self, user_id: str, record: Mapping[str, Any]
    ) -> tuple[dict[str, Any], bool]:
        value = _owner_record(user_id, record)
        run_id = _record_id(value, "extraction_run_id")
        source_import_id = _record_id(value, "source_import_id")
        replay_tuple = validate_replay_tuple(value)
        for message_id in value["input_message_ids"]:
            _record_id({"message_id": message_id}, "message_id")
        with self._transaction(user_id) as connection:
            cursor = connection.execute(
                """
                INSERT INTO extraction_runs (
                    user_id, extraction_run_id, source_import_id, idempotency_key,
                    extractor_name, extractor_version, prompt_version, provider, model,
                    schema_version, started_at, finished_at, status, attempt,
                    failure_code, metrics
                ) VALUES (
                    %s, %s, %s, %s, %s, %s, %s, %s, %s,
                    %s, %s, %s, %s, %s, %s, %s
                )
                ON CONFLICT (user_id, idempotency_key) DO NOTHING
                RETURNING extraction_run_id
                """,
                (
                    user_id,
                    run_id,
                    source_import_id,
                    Jsonb(replay_tuple),
                    value["extractor_name"],
                    value["extractor_version"],
                    value["prompt_version"],
                    value["provider"],
                    value["model"],
                    value["schema_version"],
                    value["started_at"],
                    value["finished_at"],
                    value["status"],
                    value["attempt"],
                    value["failure_code"],
                    Jsonb(value["metrics"]),
                ),
            )
            inserted = cursor.fetchone() is not None
            if inserted:
                for ordinal, message_id in enumerate(value["input_message_ids"]):
                    connection.execute(
                        """
                        INSERT INTO extraction_run_inputs (
                            user_id, extraction_run_id, source_import_id, message_id, ordinal
                        ) VALUES (%s, %s, %s, %s, %s)
                        """,
                        (user_id, run_id, source_import_id, message_id, ordinal),
                    )
                connection.execute(
                    """
                    INSERT INTO extraction_run_leases (user_id, extraction_run_id)
                    VALUES (%s, %s)
                    """,
                    (user_id, run_id),
                )
            else:
                existing = connection.execute(
                    """
                    SELECT extraction_run_id FROM extraction_runs
                    WHERE user_id = %s AND idempotency_key = %s
                    """,
                    (user_id, Jsonb(replay_tuple)),
                ).fetchone()
                if existing is None:
                    raise RecordConflict("EXTRACTION_RUN_ID_ALREADY_EXISTS")
                run_id = _string_id(existing[0])
            stored = self._get_extraction_run(connection, user_id, run_id)
            if stored is None:
                raise RecordNotFound("EXTRACTION_RUN_NOT_FOUND")
            return stored, inserted

    def claim_next_extraction_run(
        self,
        user_id: str,
        worker_id: str,
        *,
        lease_duration: timedelta,
        retry_policy: RetryPolicy,
    ) -> ExtractionRunLease | None:
        """Claim one available run for this tenant with a fencing token.

        The configured maximum attempt count is enforced for both explicit
        retries and expired running leases. The initial queued attempt uses its
        existing attempt number; every later claim advances it.
        """
        self._validate_lease_owner(user_id, worker_id)
        _positive_duration(lease_duration, "INVALID_LEASE_DURATION")
        if not isinstance(retry_policy, RetryPolicy):
            raise StorageValidationError("RETRY_POLICY_REQUIRED")

        lease_token = uuid4()
        with self._transaction(user_id) as connection:
            exhausted = connection.execute(
                """
                UPDATE extraction_runs AS run
                SET status = 'terminal_failed',
                    finished_at = to_char(clock_timestamp() AT TIME ZONE 'UTC',
                        'YYYY-MM-DD"T"HH24:MI:SS.MS"Z"'),
                    failure_code = 'RETRY_LIMIT_EXHAUSTED'
                FROM extraction_run_leases AS lease
                WHERE run.user_id = %s
                  AND lease.user_id = run.user_id
                  AND lease.extraction_run_id = run.extraction_run_id
                  AND (
                      (run.status = 'queued' AND run.attempt > %s AND lease.lease_token IS NULL)
                      OR (run.status = 'retryable_failed' AND run.attempt >= %s AND lease.lease_token IS NULL)
                      OR (run.status = 'running' AND run.attempt >= %s
                          AND (lease.lease_token IS NULL OR lease.lease_expires_at <= clock_timestamp()))
                  )
                RETURNING run.extraction_run_id
                """,
                (
                    user_id,
                    retry_policy.max_attempts,
                    retry_policy.max_attempts,
                    retry_policy.max_attempts,
                ),
            ).fetchall()
            for (exhausted_run_id,) in exhausted:
                connection.execute(
                    """
                    UPDATE extraction_run_leases
                    SET lease_owner = NULL, lease_token = NULL, lease_expires_at = NULL,
                        available_at = clock_timestamp()
                    WHERE user_id = %s AND extraction_run_id = %s
                    """,
                    (user_id, exhausted_run_id),
                )

            candidate = connection.execute(
                """
                SELECT run.extraction_run_id, run.status, run.attempt
                FROM extraction_runs AS run
                JOIN extraction_run_leases AS lease
                  ON lease.user_id = run.user_id
                 AND lease.extraction_run_id = run.extraction_run_id
                WHERE run.user_id = %s
                  AND lease.available_at <= clock_timestamp()
                  AND (
                      (run.status = 'queued' AND run.attempt <= %s AND lease.lease_token IS NULL)
                      OR (run.status = 'retryable_failed' AND run.attempt < %s AND lease.lease_token IS NULL)
                      OR (run.status = 'running' AND run.attempt < %s
                          AND (lease.lease_token IS NULL OR lease.lease_expires_at <= clock_timestamp()))
                  )
                ORDER BY lease.available_at, run.extraction_run_id
                LIMIT 1
                FOR UPDATE OF run, lease SKIP LOCKED
                """,
                (
                    user_id,
                    retry_policy.max_attempts,
                    retry_policy.max_attempts,
                    retry_policy.max_attempts,
                ),
            ).fetchone()
            if candidate is None:
                return None

            run_id, previous_status, attempt = candidate
            run_id = _string_id(run_id)
            next_attempt = attempt if previous_status == "queued" else attempt + 1
            connection.execute(
                """
                UPDATE extraction_runs
                SET status = 'running', attempt = %s,
                    started_at = to_char(clock_timestamp() AT TIME ZONE 'UTC',
                        'YYYY-MM-DD"T"HH24:MI:SS.MS"Z"'),
                    finished_at = NULL, failure_code = NULL
                WHERE user_id = %s AND extraction_run_id = %s
                """,
                (next_attempt, user_id, run_id),
            )
            lease = connection.execute(
                """
                UPDATE extraction_run_leases
                SET lease_owner = %s, lease_token = %s,
                    lease_expires_at = clock_timestamp() + %s,
                    available_at = clock_timestamp() + %s
                WHERE user_id = %s AND extraction_run_id = %s
                RETURNING lease_expires_at
                """,
                (worker_id, lease_token, lease_duration, lease_duration, user_id, run_id),
            ).fetchone()
            if lease is None:
                raise RecordNotFound("EXTRACTION_RUN_LEASE_NOT_FOUND")
            run = self._get_extraction_run(connection, user_id, run_id)
            if run is None:
                raise RecordNotFound("EXTRACTION_RUN_NOT_FOUND")
            return ExtractionRunLease(
                run=run,
                lease_owner=worker_id,
                lease_token=str(lease_token),
                lease_expires_at=lease[0],
            )

    def renew_extraction_run_lease(
        self,
        user_id: str,
        worker_id: str,
        extraction_run_id: str,
        lease_token: str,
        *,
        lease_duration: timedelta,
    ) -> datetime:
        """Renew a live lease; expired or superseded workers are fenced out."""
        self._validate_lease_owner(user_id, worker_id)
        _record_id({"extraction_run_id": extraction_run_id}, "extraction_run_id")
        lease_token = _lease_token_value(lease_token)
        _positive_duration(lease_duration, "INVALID_LEASE_DURATION")
        with self._transaction(user_id) as connection:
            row = connection.execute(
                """
                UPDATE extraction_run_leases AS lease
                SET lease_expires_at = clock_timestamp() + %s,
                    available_at = clock_timestamp() + %s
                FROM extraction_runs AS run
                WHERE lease.user_id = %s
                  AND lease.extraction_run_id = %s
                  AND lease.lease_owner = %s
                  AND lease.lease_token = %s
                  AND lease.lease_expires_at > clock_timestamp()
                  AND run.user_id = lease.user_id
                  AND run.extraction_run_id = lease.extraction_run_id
                  AND run.status = 'running'
                RETURNING lease.lease_expires_at
                """,
                (
                    lease_duration,
                    lease_duration,
                    user_id,
                    extraction_run_id,
                    worker_id,
                    lease_token,
                ),
            ).fetchone()
            if row is None:
                raise LeaseLost("EXTRACTION_RUN_LEASE_LOST")
            return row[0]

    def complete_extraction_run(
        self,
        user_id: str,
        worker_id: str,
        extraction_run_id: str,
        lease_token: str,
        *,
        finished_at: str,
        metrics: Mapping[str, Any],
    ) -> dict[str, Any]:
        """Mark a live leased run successful after its outputs are persisted."""
        self._validate_lease_owner(user_id, worker_id)
        _record_id({"extraction_run_id": extraction_run_id}, "extraction_run_id")
        lease_token = _lease_token_value(lease_token)
        if not isinstance(finished_at, str) or not finished_at:
            raise StorageValidationError("INVALID_FINISHED_AT")
        if not isinstance(metrics, Mapping) or any(
            not isinstance(metric, (int, float))
            or isinstance(metric, bool)
            or not math.isfinite(float(metric))
            for metric in metrics.values()
        ):
            raise StorageValidationError("INVALID_RUN_METRICS")
        with self._transaction(user_id) as connection:
            return self._complete_extraction_run(
                connection,
                user_id,
                worker_id,
                extraction_run_id,
                lease_token,
                finished_at=finished_at,
                metrics=metrics,
            )

    @staticmethod
    def _complete_extraction_run(
        connection: psycopg.Connection[Any],
        user_id: str,
        worker_id: str,
        extraction_run_id: str,
        lease_token: str,
        *,
        finished_at: str,
        metrics: Mapping[str, Any],
    ) -> dict[str, Any]:
        updated = connection.execute(
            """
            UPDATE extraction_runs AS run
            SET status = 'succeeded', finished_at = %s, failure_code = NULL, metrics = %s
            FROM extraction_run_leases AS lease
            WHERE run.user_id = %s
              AND run.extraction_run_id = %s
              AND run.status = 'running'
              AND lease.user_id = run.user_id
              AND lease.extraction_run_id = run.extraction_run_id
              AND lease.lease_owner = %s
              AND lease.lease_token = %s
              AND lease.lease_expires_at > clock_timestamp()
            RETURNING run.extraction_run_id
            """,
            (
                finished_at,
                Jsonb(dict(metrics)),
                user_id,
                extraction_run_id,
                worker_id,
                lease_token,
            ),
        ).fetchone()
        if updated is None:
            raise LeaseLost("EXTRACTION_RUN_LEASE_LOST")
        CanonicalStorage._clear_extraction_run_lease(connection, user_id, extraction_run_id)
        run = CanonicalStorage._get_extraction_run(connection, user_id, extraction_run_id)
        if run is None:
            raise RecordNotFound("EXTRACTION_RUN_NOT_FOUND")
        return run

    def persist_extraction_result(
        self,
        user_id: str,
        worker_id: str,
        extraction_run_id: str,
        lease_token: str,
        *,
        candidates: Sequence[Mapping[str, Any]],
        evidence_spans: Sequence[Mapping[str, Any]],
        annotations: Sequence[Mapping[str, Any]],
        finished_at: str,
        metrics: Mapping[str, Any],
    ) -> dict[str, Any]:
        """Persist one run's derived outputs and complete it in the same transaction."""
        self._validate_lease_owner(user_id, worker_id)
        _record_id({"extraction_run_id": extraction_run_id}, "extraction_run_id")
        lease_token = _lease_token_value(lease_token)
        if not isinstance(finished_at, str) or not finished_at:
            raise StorageValidationError("INVALID_FINISHED_AT")
        if not isinstance(metrics, Mapping) or any(
            not isinstance(metric, (int, float))
            or isinstance(metric, bool)
            or not math.isfinite(float(metric))
            for metric in metrics.values()
        ):
            raise StorageValidationError("INVALID_RUN_METRICS")

        output_sets = {
            "candidates": candidates,
            "evidence_spans": evidence_spans,
            "annotations": annotations,
        }
        owned: dict[str, list[dict[str, Any]]] = {}
        for name, records in output_sets.items():
            if isinstance(records, (str, bytes)) or not isinstance(records, Sequence):
                raise StorageValidationError("INVALID_EXTRACTION_OUTPUTS")
            owned[name] = [_owner_record(user_id, record) for record in records]

        candidate_ids = {
            _record_id(record, "observation_candidate_id") for record in owned["candidates"]
        }
        for candidate in owned["candidates"]:
            if candidate.get("extraction_run_id") != extraction_run_id:
                raise StorageValidationError("CANDIDATE_EXTRACTION_RUN_MISMATCH")
            _record_id(candidate, "source_import_id")
        for evidence in owned["evidence_spans"]:
            _record_id(evidence, "evidence_span_id")
            _record_id(evidence, "source_import_id")
            _record_id(evidence, "message_id")
            _record_id(evidence, "content_part_id")
            if evidence.get("observation_candidate_id") not in candidate_ids:
                raise StorageValidationError("EVIDENCE_CANDIDATE_NOT_IN_RESULT")
        for annotation in owned["annotations"]:
            _record_id(annotation, "user_annotation_id")
            if annotation.get("observation_candidate_id") not in candidate_ids:
                raise StorageValidationError("ANNOTATION_CANDIDATE_NOT_IN_RESULT")

        stored_candidates: list[dict[str, Any]] = []
        stored_evidence: list[dict[str, Any]] = []
        stored_annotations: list[dict[str, Any]] = []
        with self._transaction(user_id) as connection:
            run = self._get_extraction_run(connection, user_id, extraction_run_id)
            if run is None:
                raise RecordNotFound("EXTRACTION_RUN_NOT_FOUND")
            for candidate in owned["candidates"]:
                if candidate["source_import_id"] != run["source_import_id"]:
                    raise StorageValidationError("CANDIDATE_SOURCE_IMPORT_MISMATCH")
                stored_candidates.append(
                    self._create_observation_candidate(connection, user_id, candidate)
                )
            for evidence in owned["evidence_spans"]:
                if evidence["source_import_id"] != run["source_import_id"]:
                    raise StorageValidationError("EVIDENCE_SOURCE_IMPORT_MISMATCH")
                stored_evidence.append(self._create_evidence_span(connection, user_id, evidence))
            for annotation in owned["annotations"]:
                stored_annotations.append(
                    self._append_user_annotation(connection, user_id, annotation)
                )
            completed_run = self._complete_extraction_run(
                connection,
                user_id,
                worker_id,
                extraction_run_id,
                lease_token,
                finished_at=finished_at,
                metrics=metrics,
            )
            connection.execute(
                "SELECT set_config('eidos.operation', 'import_completion', true)"
            )
            completed_import = connection.execute(
                """
                UPDATE source_imports
                SET status = 'completed'
                WHERE user_id = %s
                  AND source_import_id = %s
                  AND status = 'processing'
                RETURNING source_import_id
                """,
                (user_id, run["source_import_id"]),
            ).fetchone()
            if completed_import is None:
                raise RecordConflict("SOURCE_IMPORT_NOT_ACTIVE")
            return {
                "extraction_run": completed_run,
                "observation_candidates": stored_candidates,
                "evidence_spans": stored_evidence,
                "user_annotations": stored_annotations,
            }

    def fail_extraction_run(
        self,
        user_id: str,
        worker_id: str,
        extraction_run_id: str,
        lease_token: str,
        *,
        finished_at: str,
        failure_code: str | None,
        retryable: bool,
        retry_policy: RetryPolicy,
    ) -> dict[str, Any]:
        """Record failure and schedule a retry using only the supplied policy."""
        self._validate_lease_owner(user_id, worker_id)
        _record_id({"extraction_run_id": extraction_run_id}, "extraction_run_id")
        lease_token = _lease_token_value(lease_token)
        if not isinstance(finished_at, str) or not finished_at:
            raise StorageValidationError("INVALID_FINISHED_AT")
        if not isinstance(retry_policy, RetryPolicy):
            raise StorageValidationError("RETRY_POLICY_REQUIRED")
        if failure_code is not None and (
            not isinstance(failure_code, str)
            or re.fullmatch(r"[A-Z][A-Z0-9_]*", failure_code) is None
        ):
            raise StorageValidationError("INVALID_FAILURE_CODE")
        if not isinstance(retryable, bool):
            raise StorageValidationError("INVALID_RETRYABLE_FLAG")

        with self._transaction(user_id) as connection:
            active = connection.execute(
                """
                SELECT run.attempt
                FROM extraction_runs AS run
                JOIN extraction_run_leases AS lease
                  ON lease.user_id = run.user_id
                 AND lease.extraction_run_id = run.extraction_run_id
                WHERE run.user_id = %s
                  AND run.extraction_run_id = %s
                  AND run.status = 'running'
                  AND lease.lease_owner = %s
                  AND lease.lease_token = %s
                  AND lease.lease_expires_at > clock_timestamp()
                FOR UPDATE OF run, lease
                """,
                (user_id, extraction_run_id, worker_id, lease_token),
            ).fetchone()
            if active is None:
                raise LeaseLost("EXTRACTION_RUN_LEASE_LOST")
            attempt = active[0]
            will_retry = retryable and attempt < retry_policy.max_attempts
            if will_retry:
                delay = retry_policy.jittered_delay_for_attempt(attempt)
                status = "retryable_failed"
            else:
                delay = timedelta(0)
                status = "terminal_failed"

            updated = connection.execute(
                """
                UPDATE extraction_runs
                SET status = %s, finished_at = %s, failure_code = %s
                WHERE user_id = %s AND extraction_run_id = %s AND status = 'running'
                RETURNING extraction_run_id
                """,
                (status, finished_at, failure_code, user_id, extraction_run_id),
            ).fetchone()
            if updated is None:
                raise LeaseLost("EXTRACTION_RUN_LEASE_LOST")
            connection.execute(
                """
                UPDATE extraction_run_leases
                SET lease_owner = NULL, lease_token = NULL, lease_expires_at = NULL,
                    available_at = clock_timestamp() + %s
                WHERE user_id = %s AND extraction_run_id = %s
                """,
                (delay, user_id, extraction_run_id),
            )
            run = self._get_extraction_run(connection, user_id, extraction_run_id)
            if run is None:
                raise RecordNotFound("EXTRACTION_RUN_NOT_FOUND")
            return run

    def cancel_extraction_run(
        self, user_id: str, extraction_run_id: str, *, finished_at: str
    ) -> dict[str, Any]:
        """Cancel a nonterminal run and invalidate any outstanding lease."""
        _require_user(user_id)
        _record_id({"extraction_run_id": extraction_run_id}, "extraction_run_id")
        if not isinstance(finished_at, str) or not finished_at:
            raise StorageValidationError("INVALID_FINISHED_AT")
        with self._transaction(user_id) as connection:
            row = connection.execute(
                """
                UPDATE extraction_runs
                SET status = 'cancelled', finished_at = %s
                WHERE user_id = %s AND extraction_run_id = %s
                  AND status IN ('queued', 'running', 'retryable_failed')
                RETURNING extraction_run_id
                """,
                (finished_at, user_id, extraction_run_id),
            ).fetchone()
            if row is None:
                existing = self._get_extraction_run(connection, user_id, extraction_run_id)
                if existing is None:
                    raise RecordNotFound("EXTRACTION_RUN_NOT_FOUND")
                return existing
            self._clear_extraction_run_lease(connection, user_id, extraction_run_id)
            cancelled = self._get_extraction_run(connection, user_id, extraction_run_id)
            if cancelled is None:
                raise RecordNotFound("EXTRACTION_RUN_NOT_FOUND")
            return cancelled

    @staticmethod
    def _clear_extraction_run_lease(
        connection: psycopg.Connection[Any], user_id: str, extraction_run_id: str
    ) -> None:
        connection.execute(
            """
            UPDATE extraction_run_leases
            SET lease_owner = NULL, lease_token = NULL, lease_expires_at = NULL,
                available_at = clock_timestamp()
            WHERE user_id = %s AND extraction_run_id = %s
            """,
            (user_id, extraction_run_id),
        )

    def get_extraction_run(self, user_id: str, extraction_run_id: str) -> dict[str, Any] | None:
        _require_user(user_id)
        with self._transaction(user_id) as connection:
            return self._get_extraction_run(connection, user_id, extraction_run_id)

    @staticmethod
    def _get_extraction_run(
        connection: psycopg.Connection[Any], user_id: str, extraction_run_id: str
    ) -> dict[str, Any] | None:
        row = connection.execute(
            """
            SELECT r.extraction_run_id, r.user_id, r.source_import_id, r.idempotency_key,
                   r.extractor_name, r.extractor_version, r.prompt_version, r.provider, r.model,
                   r.schema_version, r.started_at, r.finished_at, r.status, r.attempt, r.failure_code, r.metrics
            FROM extraction_runs r JOIN source_imports i
              ON i.user_id = r.user_id AND i.source_import_id = r.source_import_id
            WHERE r.user_id = %s AND r.extraction_run_id = %s
              AND i.status NOT IN ('deletion_pending', 'deleted')
              AND i.retention_due_at > clock_timestamp()
            FOR SHARE OF i
            """,
            (user_id, extraction_run_id),
        ).fetchone()
        if row is None:
            return None
        source_import_id = _string_id(row[2])
        if not CanonicalStorage._import_is_active_now(connection, user_id, source_import_id):
            return None
        inputs = connection.execute(
            """
            SELECT input.message_id FROM extraction_run_inputs input
            JOIN extraction_runs run ON run.user_id = input.user_id
                                    AND run.extraction_run_id = input.extraction_run_id
            JOIN source_imports i ON i.user_id = run.user_id AND i.source_import_id = run.source_import_id
            WHERE input.user_id = %s AND input.extraction_run_id = %s
              AND i.status NOT IN ('deletion_pending', 'deleted')
              AND i.retention_due_at > clock_timestamp()
            ORDER BY input.ordinal
            """,
            (user_id, extraction_run_id),
        ).fetchall()
        if not CanonicalStorage._import_is_active_now(connection, user_id, source_import_id):
            return None
        return {
            "extraction_run_id": _string_id(row[0]),
            "user_id": row[1],
            "source_import_id": _string_id(row[2]),
            "input_message_ids": [_string_id(item[0]) for item in inputs],
            "idempotency_key": row[3],
            "extractor_name": row[4],
            "extractor_version": row[5],
            "prompt_version": row[6],
            "provider": row[7],
            "model": row[8],
            "schema_version": row[9],
            "started_at": row[10],
            "finished_at": row[11],
            "status": row[12],
            "attempt": row[13],
            "failure_code": row[14],
            "metrics": row[15],
        }

    def create_observation_candidate(
        self, user_id: str, record: Mapping[str, Any]
    ) -> dict[str, Any]:
        value = _owner_record(user_id, record)
        candidate_id = _record_id(value, "observation_candidate_id")
        _record_id(value, "source_import_id")
        _record_id(value, "extraction_run_id")
        with self._transaction(user_id) as connection:
            return self._create_observation_candidate(connection, user_id, value)

    @staticmethod
    def _create_observation_candidate(
        connection: psycopg.Connection[Any], user_id: str, value: Mapping[str, Any]
    ) -> dict[str, Any]:
        candidate_id = _record_id(value, "observation_candidate_id")
        connection.execute(
            """
            INSERT INTO observation_candidates (
                user_id, observation_candidate_id, source_import_id, extraction_run_id,
                dimension_id, dimension_registry_version, claim, epistemic_type,
                confidence, event_time, candidate_status, created_at, schema_version
            ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            """,
            (
                user_id,
                candidate_id,
                value["source_import_id"],
                value["extraction_run_id"],
                value["dimension_id"],
                value["dimension_registry_version"],
                value["claim"],
                value["epistemic_type"],
                value["confidence"],
                _json_value(value["event_time"]),
                value["candidate_status"],
                value["created_at"],
                value["schema_version"],
            ),
        )
        stored = CanonicalStorage._get_observation_candidate(connection, user_id, candidate_id)
        if stored is None:
            raise RecordNotFound("OBSERVATION_CANDIDATE_NOT_FOUND")
        return stored

    def get_observation_candidate(
        self, user_id: str, observation_candidate_id: str
    ) -> dict[str, Any] | None:
        _require_user(user_id)
        with self._transaction(user_id) as connection:
            return self._get_observation_candidate(connection, user_id, observation_candidate_id)

    def list_candidate_exploration_records(self, user_id: str) -> list[dict[str, Any]]:
        """Return tenant-owned candidates with their evidence, source messages, times, and annotations."""
        _require_user(user_id)
        with self._transaction(user_id) as connection:
            candidate_ids = connection.execute(
                """
                SELECT observation_candidate_id
                FROM observation_candidates
                WHERE user_id = %s
                ORDER BY created_at, observation_candidate_id
                """,
                (user_id,),
            ).fetchall()
            records: list[dict[str, Any]] = []
            for candidate_row in candidate_ids:
                candidate_id = _string_id(candidate_row[0])
                candidate = self._get_observation_candidate(connection, user_id, candidate_id)
                if candidate is None:
                    continue

                import_row = connection.execute(
                    """
                    SELECT observed_at, recorded_at
                    FROM source_imports
                    WHERE user_id = %s AND source_import_id = %s
                    """,
                    (user_id, candidate["source_import_id"]),
                ).fetchone()
                if import_row is None:
                    raise RecordNotFound("SOURCE_IMPORT_NOT_FOUND")

                evidence_rows = connection.execute(
                    """
                    SELECT evidence_span_id, message_id
                    FROM evidence_spans
                    WHERE user_id = %s AND observation_candidate_id = %s
                    ORDER BY evidence_span_id
                    """,
                    (user_id, candidate_id),
                ).fetchall()
                evidence_spans: list[dict[str, Any]] = []
                message_ids: list[str] = []
                for evidence_row in evidence_rows:
                    evidence_id = _string_id(evidence_row[0])
                    evidence = self._get_evidence_span(connection, user_id, evidence_id)
                    if evidence is None:
                        raise RecordNotFound("EVIDENCE_SPAN_NOT_FOUND")
                    evidence_spans.append(evidence)
                    message_id = _string_id(evidence_row[1])
                    if message_id not in message_ids:
                        message_ids.append(message_id)

                source_messages = []
                for message_id in message_ids:
                    message = self._get_message(connection, user_id, message_id)
                    if message is None:
                        raise RecordNotFound("MESSAGE_NOT_FOUND")
                    source_messages.append(message)

                annotation_ids = connection.execute(
                    """
                    SELECT user_annotation_id
                    FROM user_annotations
                    WHERE user_id = %s AND observation_candidate_id = %s
                    ORDER BY revision
                    """,
                    (user_id, candidate_id),
                ).fetchall()
                annotations = []
                for annotation_row in annotation_ids:
                    annotation = self._get_user_annotation(
                        connection, user_id, _string_id(annotation_row[0])
                    )
                    if annotation is None:
                        raise RecordNotFound("USER_ANNOTATION_NOT_FOUND")
                    annotations.append(annotation)

                records.append(
                    {
                        "candidate": candidate,
                        "evidence_spans": evidence_spans,
                        "source_messages": source_messages,
                        "source_import_time": {
                            "observed_at": import_row[0],
                            "recorded_at": import_row[1],
                        },
                        "annotations": annotations,
                    }
                )
            return records

    @staticmethod
    def _get_observation_candidate(
        connection: psycopg.Connection[Any], user_id: str, candidate_id: str
    ) -> dict[str, Any] | None:
        row = connection.execute(
            """
            SELECT c.observation_candidate_id, c.user_id, c.source_import_id, c.extraction_run_id,
                   c.dimension_id, c.dimension_registry_version, c.claim, c.epistemic_type,
                   c.confidence, c.event_time,
                   CASE WHEN c.candidate_status <> 'evidence_validated'
                        THEN c.candidate_status
                        WHEN EXISTS (
                            SELECT 1 FROM evidence_spans e
                            WHERE e.user_id = c.user_id
                              AND e.source_import_id = c.source_import_id
                              AND e.observation_candidate_id = c.observation_candidate_id
                        )
                        AND NOT EXISTS (
                            SELECT 1 FROM evidence_spans e
                            WHERE e.user_id = c.user_id
                              AND e.source_import_id = c.source_import_id
                              AND e.observation_candidate_id = c.observation_candidate_id
                              AND (e.validation_status <> 'valid'
                                   OR e.attribution_status <> 'direct_evidence'
                                   OR e.label_verification <> 'verified')
                        )
                        THEN 'evidence_validated' ELSE 'quarantined' END AS candidate_status,
                   c.created_at, c.schema_version
            FROM observation_candidates c JOIN source_imports i
              ON i.user_id = c.user_id AND i.source_import_id = c.source_import_id
            WHERE c.user_id = %s AND c.observation_candidate_id = %s
              AND i.status NOT IN ('deletion_pending', 'deleted')
              AND i.retention_due_at > clock_timestamp()
            """,
            (user_id, candidate_id),
        ).fetchone()
        if row is None:
            return None
        return {
            "observation_candidate_id": _string_id(row[0]),
            "user_id": row[1],
            "source_import_id": _string_id(row[2]),
            "extraction_run_id": _string_id(row[3]),
            "dimension_id": row[4],
            "dimension_registry_version": row[5],
            "claim": row[6],
            "epistemic_type": row[7],
            "confidence": row[8],
            "event_time": row[9],
            "candidate_status": row[10],
            "created_at": row[11],
            "schema_version": row[12],
        }

    def create_evidence_span(self, user_id: str, record: Mapping[str, Any]) -> dict[str, Any]:
        value = _owner_record(user_id, record)
        evidence_id = _record_id(value, "evidence_span_id")
        for field in ("source_import_id", "observation_candidate_id", "message_id", "content_part_id"):
            _record_id(value, field)
        with self._transaction(user_id) as connection:
            return self._create_evidence_span(connection, user_id, value)

    @staticmethod
    def _create_evidence_span(
        connection: psycopg.Connection[Any], user_id: str, value: Mapping[str, Any]
    ) -> dict[str, Any]:
        evidence_id = _record_id(value, "evidence_span_id")
        connection.execute(
            """
            INSERT INTO evidence_spans (
                user_id, evidence_span_id, source_import_id, observation_candidate_id,
                message_id, content_part_id, start_offset, end_offset, offset_unit,
                quote_digest, validation_status, schema_version
            ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            """,
            (
                user_id,
                evidence_id,
                value["source_import_id"],
                value["observation_candidate_id"],
                value["message_id"],
                value["content_part_id"],
                value["start_offset"],
                value["end_offset"],
                value["offset_unit"],
                value["quote_digest"],
                value["validation_status"],
                value["schema_version"],
            ),
        )
        stored = CanonicalStorage._get_evidence_span(connection, user_id, evidence_id)
        if stored is None:
            raise RecordNotFound("EVIDENCE_SPAN_NOT_FOUND")
        return stored

    def get_evidence_span(self, user_id: str, evidence_span_id: str) -> dict[str, Any] | None:
        _require_user(user_id)
        with self._transaction(user_id) as connection:
            return self._get_evidence_span(connection, user_id, evidence_span_id)

    @staticmethod
    def _get_evidence_span(
        connection: psycopg.Connection[Any], user_id: str, evidence_id: str
    ) -> dict[str, Any] | None:
        row = connection.execute(
            """
            SELECT e.evidence_span_id, e.user_id, e.source_import_id, e.observation_candidate_id,
                   e.message_id, e.content_part_id, e.start_offset, e.end_offset, e.offset_unit,
                   e.quote_digest, e.validation_status, e.attribution_status,
                   e.attribution_reason, e.label_verification, e.schema_version
            FROM evidence_spans e JOIN source_imports i
              ON i.user_id = e.user_id AND i.source_import_id = e.source_import_id
            WHERE e.user_id = %s AND e.evidence_span_id = %s
              AND i.status NOT IN ('deletion_pending', 'deleted')
              AND i.retention_due_at > clock_timestamp()
            """,
            (user_id, evidence_id),
        ).fetchone()
        if row is None:
            return None
        return {
            "evidence_span_id": _string_id(row[0]),
            "user_id": row[1],
            "source_import_id": _string_id(row[2]),
            "observation_candidate_id": _string_id(row[3]),
            "message_id": _string_id(row[4]),
            "content_part_id": _string_id(row[5]),
            "start_offset": row[6],
            "end_offset": row[7],
            "offset_unit": row[8],
            "quote_digest": row[9],
            "validation_status": row[10],
            "attribution_status": row[11],
            "attribution_reason": row[12],
            "label_verification": row[13],
            "schema_version": row[14],
        }

    def append_user_annotation(
        self, user_id: str, record: Mapping[str, Any]
    ) -> dict[str, Any]:
        value = _owner_record(user_id, record)
        annotation_id = _record_id(value, "user_annotation_id")
        _record_id(value, "observation_candidate_id")
        evidence_ids = value.get("evidence_span_ids")
        if (
            not isinstance(evidence_ids, list)
            or any(not isinstance(item, str) for item in evidence_ids)
            or len(set(evidence_ids)) != len(evidence_ids)
        ):
            raise StorageValidationError("INVALID_ANNOTATION_EVIDENCE_IDS")
        with self._transaction(user_id) as connection:
            return self._append_user_annotation(connection, user_id, value)

    def append_review_intent(
        self, user_id: str, intent: Mapping[str, Any]
    ) -> dict[str, Any]:
        """Append a review intent with its revision and supersession assigned atomically."""
        if not isinstance(intent, Mapping):
            raise StorageValidationError("INVALID_REVIEW_INTENT")
        candidate_id = _record_id(intent, "candidate_id")
        annotation_id = _record_id(intent, "user_annotation_id")
        evidence_ids = intent.get("evidence_span_ids")
        if (
            not isinstance(evidence_ids, list)
            or any(not isinstance(item, str) for item in evidence_ids)
            or len(set(evidence_ids)) != len(evidence_ids)
        ):
            raise StorageValidationError("INVALID_ANNOTATION_EVIDENCE_IDS")
        value = _owner_record(
            user_id,
            {
                "user_id": user_id,
                "user_annotation_id": annotation_id,
                "observation_candidate_id": candidate_id,
                "action": intent.get("action"),
                "edited_claim": intent.get("edited_claim"),
                "interpretation": intent.get("interpretation"),
                "recorded_at": intent.get("recorded_at"),
                "evidence_span_ids": evidence_ids,
                "schema_version": "1",
            },
        )
        with self._transaction(user_id) as connection:
            candidate = connection.execute(
                """
                SELECT observation_candidate_id FROM observation_candidates
                WHERE user_id = %s AND observation_candidate_id = %s FOR UPDATE
                """,
                (user_id, candidate_id),
            ).fetchone()
            if candidate is None:
                raise RecordNotFound("OBSERVATION_CANDIDATE_NOT_FOUND")
            existing = self._get_user_annotation(connection, user_id, annotation_id)
            if existing is not None:
                if any(existing.get(key) != item for key, item in value.items()):
                    raise RecordConflict("USER_ANNOTATION_ID_ALREADY_EXISTS")
                return existing
            revision, previous_id = connection.execute(
                """
                SELECT revision, user_annotation_id
                FROM user_annotations
                WHERE user_id = %s AND observation_candidate_id = %s
                ORDER BY revision DESC
                LIMIT 1
                """,
                (user_id, candidate_id),
            ).fetchone() or (0, None)
            value["revision"] = revision + 1
            value["supersedes_annotation_id"] = (
                _string_id(previous_id) if previous_id is not None else None
            )
            return self._append_user_annotation(connection, user_id, value)

    @staticmethod
    def _append_user_annotation(
        connection: psycopg.Connection[Any], user_id: str, value: dict[str, Any]
    ) -> dict[str, Any]:
        annotation_id = value["user_annotation_id"]
        evidence_ids = value["evidence_span_ids"]
        candidate = connection.execute(
            """
            SELECT observation_candidate_id FROM observation_candidates
            WHERE user_id = %s AND observation_candidate_id = %s FOR UPDATE
            """,
            (user_id, value["observation_candidate_id"]),
        ).fetchone()
        if candidate is None:
            raise RecordNotFound("OBSERVATION_CANDIDATE_NOT_FOUND")

        if evidence_ids:
            evidence_candidates = connection.execute(
                """
                SELECT observation_candidate_id FROM evidence_spans
                WHERE user_id = %s AND evidence_span_id = ANY(%s)
                """,
                (user_id, evidence_ids),
            ).fetchall()
            if len(evidence_candidates) != len(evidence_ids):
                raise RecordNotFound("EVIDENCE_SPAN_NOT_FOUND")
            if any(str(row[0]) != value["observation_candidate_id"] for row in evidence_candidates):
                raise StorageValidationError("ANNOTATION_EVIDENCE_CANDIDATE_MISMATCH")

        existing = CanonicalStorage._get_user_annotation(connection, user_id, annotation_id)
        if existing is not None:
            if existing != value:
                raise RecordConflict("USER_ANNOTATION_ID_ALREADY_EXISTS")
            return existing

        current_revision = connection.execute(
            """
            SELECT COALESCE(MAX(revision), 0) FROM user_annotations
            WHERE user_id = %s AND observation_candidate_id = %s
            """,
            (user_id, value["observation_candidate_id"]),
        ).fetchone()[0]
        if value["revision"] != current_revision + 1:
            raise RecordConflict("ANNOTATION_REVISION_CONFLICT")
        connection.execute(
            """
            INSERT INTO user_annotations (
                user_id, user_annotation_id, observation_candidate_id, revision,
                action, edited_claim, interpretation, recorded_at,
                supersedes_annotation_id, schema_version
            ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            """,
            (
                user_id,
                annotation_id,
                value["observation_candidate_id"],
                value["revision"],
                value["action"],
                value["edited_claim"],
                value["interpretation"],
                value["recorded_at"],
                value["supersedes_annotation_id"],
                value["schema_version"],
            ),
        )
        for ordinal, evidence_id in enumerate(evidence_ids):
            connection.execute(
                """
                INSERT INTO user_annotation_evidence_spans (
                    user_id, user_annotation_id, evidence_span_id, ordinal
                ) VALUES (%s, %s, %s, %s)
                """,
                (user_id, annotation_id, evidence_id, ordinal),
            )
        stored = CanonicalStorage._get_user_annotation(connection, user_id, annotation_id)
        if stored is None:
            raise RecordNotFound("USER_ANNOTATION_NOT_FOUND")
        return stored

    def get_user_annotation(
        self, user_id: str, user_annotation_id: str
    ) -> dict[str, Any] | None:
        _require_user(user_id)
        with self._transaction(user_id) as connection:
            return self._get_user_annotation(connection, user_id, user_annotation_id)

    @staticmethod
    def _get_user_annotation(
        connection: psycopg.Connection[Any], user_id: str, annotation_id: str
    ) -> dict[str, Any] | None:
        row = connection.execute(
            """
            SELECT a.user_annotation_id, a.user_id, a.observation_candidate_id, a.revision,
                   a.action, a.edited_claim, a.interpretation, a.recorded_at,
                   a.supersedes_annotation_id, a.schema_version
            FROM user_annotations a JOIN observation_candidates c
              ON c.user_id = a.user_id AND c.observation_candidate_id = a.observation_candidate_id
            JOIN source_imports i ON i.user_id = c.user_id AND i.source_import_id = c.source_import_id
            WHERE a.user_id = %s AND a.user_annotation_id = %s
              AND i.status NOT IN ('deletion_pending', 'deleted')
              AND i.retention_due_at > clock_timestamp()
            FOR SHARE OF i
            """,
            (user_id, annotation_id),
        ).fetchone()
        if row is None:
            return None
        candidate = connection.execute(
            """SELECT source_import_id FROM observation_candidates
               WHERE user_id = %s AND observation_candidate_id = %s""",
            (user_id, row[2]),
        ).fetchone()
        if candidate is None or not CanonicalStorage._import_is_active_now(
            connection, user_id, _string_id(candidate[0])
        ):
            return None
        evidence = connection.execute(
            """
            SELECT link.evidence_span_id FROM user_annotation_evidence_spans link
            JOIN user_annotations annotation
              ON annotation.user_id = link.user_id
             AND annotation.user_annotation_id = link.user_annotation_id
            JOIN observation_candidates candidate
              ON candidate.user_id = annotation.user_id
             AND candidate.observation_candidate_id = annotation.observation_candidate_id
            JOIN source_imports i
              ON i.user_id = candidate.user_id AND i.source_import_id = candidate.source_import_id
            WHERE link.user_id = %s AND link.user_annotation_id = %s
              AND i.status NOT IN ('deletion_pending', 'deleted')
              AND i.retention_due_at > clock_timestamp()
            ORDER BY link.ordinal
            """,
            (user_id, annotation_id),
        ).fetchall()
        if not CanonicalStorage._import_is_active_now(connection, user_id, _string_id(candidate[0])):
            return None
        return {
            "user_annotation_id": _string_id(row[0]),
            "user_id": row[1],
            "observation_candidate_id": _string_id(row[2]),
            "revision": row[3],
            "action": row[4],
            "edited_claim": row[5],
            "interpretation": row[6],
            "recorded_at": row[7],
            "supersedes_annotation_id": row[8],
            "schema_version": row[9],
            "evidence_span_ids": [_string_id(item[0]) for item in evidence],
        }
