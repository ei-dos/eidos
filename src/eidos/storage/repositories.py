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


def _json_value(value: Any) -> Jsonb[Any] | None:
    return Jsonb(value) if value is not None else None


def _string_id(value: UUID | str) -> str:
    return str(value)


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
                "SELECT message_id FROM messages WHERE user_id = %s AND source_import_id = %s ORDER BY sequence, message_id",
                (user_id, source_import_id),
            ).fetchall()
            records = [self._get_message(connection, user_id, _string_id(row[0])) for row in rows]
            return [record for record in records if record is not None]

    @staticmethod
    def _get_message(
        connection: psycopg.Connection[Any], user_id: str, message_id: str
    ) -> dict[str, Any] | None:
        row = connection.execute(
            """
            SELECT message_id, user_id, source_import_id, conversation_id, source_message_id,
                   source_record_index, locator_parser_version, role, original_role, sequence,
                   event_time, observed_at, recorded_at, parser_version, content_digest,
                   provenance, schema_version
            FROM messages WHERE user_id = %s AND message_id = %s
            """,
            (user_id, message_id),
        ).fetchone()
        if row is None:
            return None
        part_rows = connection.execute(
            """
            SELECT payload FROM message_content_parts
            WHERE user_id = %s AND message_id = %s ORDER BY ordinal
            """,
            (user_id, message_id),
        ).fetchall()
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
            SELECT extraction_run_id, user_id, source_import_id, idempotency_key,
                   extractor_name, extractor_version, prompt_version, provider, model,
                   schema_version, started_at, finished_at, status, attempt, failure_code, metrics
            FROM extraction_runs WHERE user_id = %s AND extraction_run_id = %s
            """,
            (user_id, extraction_run_id),
        ).fetchone()
        if row is None:
            return None
        inputs = connection.execute(
            """
            SELECT message_id FROM extraction_run_inputs
            WHERE user_id = %s AND extraction_run_id = %s ORDER BY ordinal
            """,
            (user_id, extraction_run_id),
        ).fetchall()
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
            SELECT observation_candidate_id, user_id, source_import_id, extraction_run_id,
                   dimension_id, dimension_registry_version, claim, epistemic_type,
                   confidence, event_time, candidate_status, created_at, schema_version
            FROM observation_candidates
            WHERE user_id = %s AND observation_candidate_id = %s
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
            SELECT evidence_span_id, user_id, source_import_id, observation_candidate_id,
                   message_id, content_part_id, start_offset, end_offset, offset_unit,
                   quote_digest, validation_status, schema_version
            FROM evidence_spans WHERE user_id = %s AND evidence_span_id = %s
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
            "schema_version": row[11],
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
            SELECT user_annotation_id, user_id, observation_candidate_id, revision,
                   action, edited_claim, interpretation, recorded_at,
                   supersedes_annotation_id, schema_version
            FROM user_annotations WHERE user_id = %s AND user_annotation_id = %s
            """,
            (user_id, annotation_id),
        ).fetchone()
        if row is None:
            return None
        evidence = connection.execute(
            """
            SELECT evidence_span_id FROM user_annotation_evidence_spans
            WHERE user_id = %s AND user_annotation_id = %s ORDER BY ordinal
            """,
            (user_id, annotation_id),
        ).fetchall()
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
