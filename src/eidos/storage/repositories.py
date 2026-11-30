"""Tenant-scoped repositories for canonical EIDOS contract v1 records."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
import base64
import binascii
from contextlib import contextmanager
from copy import deepcopy
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import hashlib
import json
import math
import re
import secrets
from typing import Any, Iterator
from uuid import RFC_4122, UUID, uuid4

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


def _encode_import_cursor(accepted_at: datetime, source_import_id: UUID) -> str:
    payload = json.dumps(
        {"accepted_at": accepted_at.astimezone(timezone.utc).isoformat(), "source_import_id": str(source_import_id)},
        sort_keys=True, separators=(",", ":"),
    ).encode("utf-8")
    return base64.urlsafe_b64encode(payload).decode("ascii").rstrip("=")


def _decode_import_cursor(value: str) -> tuple[datetime, UUID]:
    if not isinstance(value, str) or not value or len(value) > 512:
        raise StorageValidationError("INVALID_IMPORT_CURSOR")
    try:
        raw = base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))
        decoded = json.loads(raw)
        accepted_at = datetime.fromisoformat(decoded["accepted_at"])
        source_import_id = UUID(decoded["source_import_id"])
    except (binascii.Error, UnicodeDecodeError, json.JSONDecodeError, KeyError, TypeError, ValueError) as error:
        raise StorageValidationError("INVALID_IMPORT_CURSOR") from error
    if (
        not isinstance(decoded, dict) or set(decoded) != {"accepted_at", "source_import_id"}
        or accepted_at.tzinfo is None or source_import_id.version != 7
        or str(source_import_id) != decoded["source_import_id"]
    ):
        raise StorageValidationError("INVALID_IMPORT_CURSOR")
    return accepted_at.astimezone(timezone.utc), source_import_id


def _fence_ineligible_selection_members(
    connection: psycopg.Connection[Any], user_id: str
) -> tuple[int, int | None]:
    """Remove expired/deleting members and enqueue a versioned rebuild in-transaction."""
    connection.execute(
        "INSERT INTO tenant_import_selections (user_id) VALUES (%s) ON CONFLICT DO NOTHING",
        (user_id,),
    )
    connection.execute(
        "SELECT selection_version FROM tenant_import_selections WHERE user_id = %s FOR UPDATE",
        (user_id,),
    )
    removed_rows = connection.execute(
        """DELETE FROM tenant_import_selection_members m USING source_imports i
           WHERE m.user_id = %s AND i.user_id = m.user_id AND i.source_import_id = m.source_import_id
             AND (i.status NOT IN ('completed','completed_with_errors')
                  OR i.consent_status <> 'verified' OR i.retention_due_at <= clock_timestamp())
           RETURNING m.source_import_id""",
        (user_id,),
    ).fetchall()
    removed_ids = [row[0] for row in removed_rows]
    if not removed_ids:
        version = connection.execute(
            "SELECT selection_version FROM tenant_import_selections WHERE user_id = %s", (user_id,),
        ).fetchone()[0]
        return version, None
    connection.execute(
        """UPDATE tenant_aggregation_snapshots s
           SET selected_import_ids = ARRAY(
                   SELECT selected.source_import_id FROM unnest(s.selected_import_ids) AS selected(source_import_id)
                   WHERE NOT (selected.source_import_id = ANY(%s::uuid[]))
               ),
               state = 'failed'
           WHERE s.user_id = %s AND s.selected_import_ids && %s::uuid[]""",
        (removed_ids, user_id, removed_ids),
    )
    connection.execute(
        """UPDATE tenant_aggregation_outbox o
           SET delivered_at = clock_timestamp(), lease_owner = NULL, lease_token = NULL,
               lease_expires_at = NULL
           FROM tenant_aggregation_snapshots s
           WHERE s.user_id = %s AND s.state = 'failed'
             AND o.user_id = s.user_id AND o.snapshot_version = s.snapshot_version
             AND o.delivered_at IS NULL""",
        (user_id,),
    )
    version = connection.execute(
        """UPDATE tenant_import_selections SET selection_version = selection_version + 1,
             updated_at = clock_timestamp() WHERE user_id = %s RETURNING selection_version""",
        (user_id,),
    ).fetchone()[0]
    snapshot_version = connection.execute(
        """SELECT COALESCE(MAX(snapshot_version), 0) + 1
           FROM tenant_aggregation_snapshots WHERE user_id = %s""", (user_id,),
    ).fetchone()[0]
    selected_ids = connection.execute(
        """SELECT m.source_import_id FROM tenant_import_selection_members m
           JOIN source_imports i ON i.user_id = m.user_id AND i.source_import_id = m.source_import_id
           WHERE m.user_id = %s AND i.status IN ('completed','completed_with_errors')
             AND i.consent_status = 'verified' AND i.retention_due_at > clock_timestamp()
           ORDER BY m.source_import_id""", (user_id,),
    ).fetchall()
    connection.execute(
        """INSERT INTO tenant_aggregation_snapshots
           (user_id,snapshot_version,selection_version,selected_import_ids,state)
           VALUES (%s,%s,%s,%s,'updating')""",
        (user_id, snapshot_version, version, [row[0] for row in selected_ids]),
    )
    connection.execute(
        """INSERT INTO tenant_aggregation_outbox (user_id,snapshot_version,selection_version)
           VALUES (%s,%s,%s)""", (user_id, snapshot_version, version),
    )
    return version, snapshot_version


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
    def _transaction(self, user_id: str | None = None) -> Iterator[psycopg.Connection[Any]]:
        if user_id is not None:
            _require_user(user_id)
        with self._connect() as connection:
            with connection.transaction():
                if user_id is None:
                    # Internal M3 lifecycle methods need fenced rows to finish
                    # deletion. They bind tenant and enforce their own read gates.
                    connection.execute("SELECT set_config('eidos.operation', 'lifecycle', true)")
                if user_id is not None:
                    _set_tenant(connection, user_id)
                    _, disabled, *_ = self._lock_tenant_control(connection, user_id)
                    if disabled:
                        raise RecordConflict("TENANT_DATA_DISABLED")
                yield connection

    def create_source_import(
        self, user_id: str, record: Mapping[str, Any], *, route: str = "/v1/imports",
        idempotency_key: str | None = None,
    ) -> dict[str, Any]:
        value = _owner_record(user_id, record)
        source_import_id = _record_id(value, "source_import_id")
        _record_id(value, "consent_record_id")
        if not isinstance(route, str) or not route:
            raise StorageValidationError("INVALID_IDEMPOTENCY_ROUTE")
        key_digest = None
        payload_digest = None
        if idempotency_key is not None:
            if not isinstance(idempotency_key, str) or not idempotency_key:
                raise StorageValidationError("INVALID_IDEMPOTENCY_KEY")
            key_digest = hashlib.sha256(idempotency_key.encode("utf-8")).hexdigest()
            canonical = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
            payload_digest = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
        with self._transaction() as connection:
            _set_tenant(connection, user_id)
            _epoch, disabled, *_ = self._lock_tenant_control(connection, user_id)
            if disabled:
                raise RecordConflict("TENANT_DATA_DISABLED")
            if key_digest is not None:
                connection.execute(
                    "SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))",
                    (f"{user_id}:{route}:{key_digest}",),
                )
                prior = connection.execute(
                    """SELECT payload_digest, source_import_id FROM source_import_intents
                       WHERE user_id = %s AND route = %s AND idempotency_key_digest = %s""",
                    (user_id, route, key_digest),
                ).fetchone()
                if prior is not None:
                    if prior[0] != payload_digest:
                        raise RecordConflict("IDEMPOTENCY_KEY_REUSED_WITH_DIFFERENT_REQUEST")
                    stored = self._get_source_import(connection, user_id, _string_id(prior[1]))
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
            if inserted:
                if key_digest is not None:
                    connection.execute(
                        """INSERT INTO source_import_intents
                           (user_id, route, idempotency_key_digest, payload_digest, source_import_id)
                           VALUES (%s, %s, %s, %s, %s)""",
                        (user_id, route, key_digest, payload_digest, source_import_id),
                    )
                stored = self._get_source_import(connection, user_id, source_import_id)
                if stored is None:
                    raise RecordNotFound("SOURCE_IMPORT_NOT_FOUND")
                return stored

            stored = self._get_source_import(connection, user_id, source_import_id)
            if stored is None:
                raise RecordNotFound("SOURCE_IMPORT_NOT_FOUND")
            if stored != value:
                raise RecordConflict("SOURCE_IMPORT_ID_ALREADY_EXISTS")
            if key_digest is not None:
                connection.execute(
                    """INSERT INTO source_import_intents
                       (user_id, route, idempotency_key_digest, payload_digest, source_import_id)
                       VALUES (%s, %s, %s, %s, %s)""",
                    (user_id, route, key_digest, payload_digest, source_import_id),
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
        """Use the canonical M3 deletion fence; completion requires store proofs."""
        self.request_import_deletion(user_id, source_import_id)
        result = self.get_import_lifecycle(user_id, source_import_id)
        if result is None:
            return None
        return {"source_import_id": source_import_id, "status": "pending",
                "requested_at": result["deletion_requested_at"]}

    def get_source_import(self, user_id: str, source_import_id: str) -> dict[str, Any] | None:
        _require_user(user_id)
        with self._transaction() as connection:
            _set_tenant(connection, user_id)
            _epoch, _tenant_disabled, *_ = self._lock_tenant_control(connection, user_id)
            if _tenant_disabled:
                return None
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

    def cancel_source_import(
        self, user_id: str, source_import_id: str, *,
        idempotency_key: str, route: str = "/v1/imports/{id}/cancel",
    ) -> dict[str, Any]:
        """Cancel active import work atomically without deleting accepted content."""
        _require_user(user_id)
        _record_id({"source_import_id": source_import_id}, "source_import_id")
        if not isinstance(route, str) or not route or len(route) > 256:
            raise StorageValidationError("INVALID_IDEMPOTENCY_ROUTE")
        if not isinstance(idempotency_key, str) or not idempotency_key or len(idempotency_key) > 256:
            raise StorageValidationError("INVALID_IDEMPOTENCY_KEY")

        key_digest = hashlib.sha256(idempotency_key.encode("utf-8")).hexdigest()
        payload_digest = hashlib.sha256(
            json.dumps(
                {"source_import_id": source_import_id},
                sort_keys=True, separators=(",", ":"), allow_nan=False,
            ).encode("utf-8")
        ).hexdigest()

        with self._transaction() as connection:
            _set_tenant(connection, user_id)
            _epoch, tenant_disabled, *_ = self._lock_tenant_control(connection, user_id)
            if tenant_disabled:
                raise RecordNotFound("SOURCE_IMPORT_NOT_FOUND")
            connection.execute(
                "SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))",
                (f"{user_id}:{route}:{key_digest}",),
            )
            prior = connection.execute(
                """SELECT payload_digest, source_import_id FROM source_import_intents
                   WHERE user_id = %s AND route = %s AND idempotency_key_digest = %s""",
                (user_id, route, key_digest),
            ).fetchone()
            if prior is not None and prior[0] != payload_digest:
                raise RecordConflict("IDEMPOTENCY_KEY_REUSED_WITH_DIFFERENT_REQUEST")

            row = connection.execute(
                """SELECT status, updated_at, retention_due_at > clock_timestamp()
                   FROM source_imports
                   WHERE user_id = %s AND source_import_id = %s
                   FOR UPDATE""",
                (user_id, source_import_id),
            ).fetchone()
            if (
                row is None
                or row[0] in {"deletion_pending", "deleted"}
                or not row[2]
            ):
                raise RecordNotFound("SOURCE_IMPORT_NOT_FOUND")

            status = row[0]
            updated_at = row[1]
            if status in {"created", "validating", "processing"}:
                updated_at = connection.execute(
                    """UPDATE source_imports SET status = 'cancelled', updated_at = statement_timestamp()
                       WHERE user_id = %s AND source_import_id = %s
                         AND status IN ('created', 'validating', 'processing')
                       RETURNING updated_at""",
                    (user_id, source_import_id),
                ).fetchone()[0]
                status = "cancelled"
                connection.execute(
                    """UPDATE conversation_jobs
                       SET state = 'cancelled', lease_owner = NULL, lease_token = NULL,
                           lease_expires_at = NULL, finished_at = COALESCE(finished_at, statement_timestamp()),
                           updated_at = statement_timestamp()
                       WHERE user_id = %s AND source_import_id = %s
                         AND state IN ('queued', 'running', 'retryable_failed')""",
                    (user_id, source_import_id),
                )
                connection.execute(
                    """DELETE FROM job_outbox_events e
                       USING conversation_jobs j
                       WHERE e.user_id = j.user_id AND e.job_id = j.job_id
                         AND e.source_import_id = j.source_import_id
                         AND j.user_id = %s AND j.source_import_id = %s
                         AND j.state = 'cancelled'
                         AND e.event_type = 'conversation_job_queued'
                         AND e.delivered_at IS NULL""",
                    (user_id, source_import_id),
                )

            if prior is None:
                connection.execute(
                    """INSERT INTO source_import_intents
                       (user_id, route, idempotency_key_digest, payload_digest, source_import_id)
                       VALUES (%s, %s, %s, %s, %s)""",
                    (user_id, route, key_digest, payload_digest, source_import_id),
                )
            return {
                "source_import_id": source_import_id,
                "status": status,
                "updated_at": updated_at,
            }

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
            if (
                parent is None
                or parent[0] in {"cancelled", "deletion_pending", "deleted"}
                or not active_after_lock
            ):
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
                      AND i.status NOT IN ('cancelled', 'deletion_pending', 'deleted')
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
            event = connection.execute(
                """SELECT e.event_type, i.source_import_id FROM job_outbox_events e
                   JOIN source_imports i USING (user_id, source_import_id)
                   WHERE e.user_id=%s AND e.event_id=%s FOR UPDATE OF i""", (user_id,event_id),
            ).fetchone()
            if event is None or (event[0] != "deletion_requested" and
                not self._import_is_active_now(connection, user_id, str(event[1]))):
                raise RecordConflict("OUTBOX_LEASE_FENCED")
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
                """SELECT i.status, i.accepted_at, i.retention_due_at, i.consent_status,
                          d.requested_at, d.reason
                   FROM source_imports i LEFT JOIN source_import_deletion_requests d
                     ON d.user_id = i.user_id AND d.source_import_id = i.source_import_id
                   WHERE i.user_id = %s AND i.source_import_id = %s""",
                (user_id, source_import_id),
            ).fetchone()
            if row is None:
                return None
            return {
                "status": row[0], "accepted_at": row[1], "retention_due_at": row[2],
                "consent_status": row[3], "deletion_requested_at": row[4], "deletion_reason": row[5],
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

        with self._transaction() as connection:
            _set_tenant(connection, user_id)
            _epoch, _tenant_disabled, *_ = self._lock_tenant_control(connection, user_id)
            if _tenant_disabled:
                raise RecordConflict("TENANT_DATA_DISABLED")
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
        with self._transaction() as connection:
            _set_tenant(connection, user_id)
            _epoch, _tenant_disabled, *_ = self._lock_tenant_control(connection, user_id)
            if _tenant_disabled:
                return None
            return self._get_message(connection, user_id, message_id)

    def list_messages(self, user_id: str, source_import_id: str) -> list[dict[str, Any]]:
        _require_user(user_id)
        with self._transaction() as connection:
            _set_tenant(connection, user_id)
            _epoch, _tenant_disabled, *_ = self._lock_tenant_control(connection, user_id)
            if _tenant_disabled:
                return []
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
                  AND EXISTS (SELECT 1 FROM source_imports i
                      WHERE i.user_id=run.user_id AND i.source_import_id=run.source_import_id
                        AND i.status NOT IN ('deletion_pending','deleted')
                        AND i.retention_due_at > clock_timestamp())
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
                  AND EXISTS (SELECT 1 FROM source_imports i
                      WHERE i.user_id=run.user_id AND i.source_import_id=run.source_import_id
                        AND i.status NOT IN ('deletion_pending','deleted')
                        AND i.retention_due_at > clock_timestamp())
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
            self._lock_active_extraction_import(connection, user_id, extraction_run_id)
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
            self._lock_active_extraction_import(connection, user_id, extraction_run_id)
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
            self._lock_active_extraction_import(connection, user_id, extraction_run_id)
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
            self._lock_active_extraction_import(connection, user_id, extraction_run_id)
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
            self._lock_active_extraction_import(connection, user_id, extraction_run_id)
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
        with self._transaction() as connection:
            _set_tenant(connection, user_id)
            _epoch, _tenant_disabled, *_ = self._lock_tenant_control(connection, user_id)
            if _tenant_disabled:
                return None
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
        with self._transaction() as connection:
            _set_tenant(connection, user_id)
            _epoch, _tenant_disabled, *_ = self._lock_tenant_control(connection, user_id)
            if _tenant_disabled:
                return None
            return self._get_observation_candidate(connection, user_id, observation_candidate_id)

    def list_candidate_exploration_records(self, user_id: str) -> list[dict[str, Any]]:
        """Return tenant-owned candidates with their evidence, source messages, times, and annotations."""
        return self._list_candidate_exploration_records(user_id)

    def list_candidate_exploration_records_for_import(
        self, user_id: str, source_import_id: str
    ) -> list[dict[str, Any]]:
        """Return exploration bundles for one tenant-owned source import."""
        _record_id({"source_import_id": source_import_id}, "source_import_id")
        return self._list_candidate_exploration_records(user_id, source_import_id=source_import_id)

    def _list_candidate_exploration_records(
        self, user_id: str, *, source_import_id: str | None = None
    ) -> list[dict[str, Any]]:
        _require_user(user_id)
        with self._transaction(user_id) as connection:
            candidate_query = """
                SELECT observation_candidate_id
                FROM observation_candidates
                WHERE user_id = %s AND (%s::uuid IS NULL OR source_import_id = %s)
                ORDER BY created_at, observation_candidate_id
                """
            candidate_ids = connection.execute(
                candidate_query, (user_id, source_import_id, source_import_id),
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
        candidate = CanonicalStorage._get_observation_candidate(connection, user_id, value["observation_candidate_id"])
        message = CanonicalStorage._get_message(connection, user_id, value["message_id"])
        source_import = CanonicalStorage._get_source_import(connection, user_id, value["source_import_id"])
        if candidate is None or message is None or source_import is None:
            raise RecordNotFound("EVIDENCE_PARENT_NOT_FOUND")
        validated = validate_evidence_span(value, candidate, [message], source_import)
        validated.pop("attribution", None)
        connection.execute(
            """
            INSERT INTO evidence_spans (
                user_id, evidence_span_id, source_import_id, observation_candidate_id,
                message_id, content_part_id, start_offset, end_offset, offset_unit,
                quote_digest, validation_status, attribution_status, attribution_reason,
                label_verification, schema_version
            ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            """,
            (
                user_id,
                evidence_id,
                value["source_import_id"],
                value["observation_candidate_id"],
                value["message_id"],
                value["content_part_id"],
                validated["start_offset"],
                validated["end_offset"],
                validated["offset_unit"],
                validated.get("quote_digest"),
                validated["validation_status"],
                validated["attribution_status"],
                validated["attribution_reason"],
                validated["label_verification"],
                value["schema_version"],
            ),
        )
        stored = CanonicalStorage._get_evidence_span(connection, user_id, evidence_id)
        if stored is None:
            raise RecordNotFound("EVIDENCE_SPAN_NOT_FOUND")
        return stored

    def get_evidence_span(self, user_id: str, evidence_span_id: str) -> dict[str, Any] | None:
        _require_user(user_id)
        with self._transaction() as connection:
            _set_tenant(connection, user_id)
            _epoch, _tenant_disabled, *_ = self._lock_tenant_control(connection, user_id)
            if _tenant_disabled:
                return None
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
        with self._transaction() as connection:
            _set_tenant(connection, user_id)
            _epoch, _tenant_disabled, *_ = self._lock_tenant_control(connection, user_id)
            if _tenant_disabled:
                return None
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


    @staticmethod
    def _lock_existing_tenant_control(
        connection: psycopg.Connection[Any], user_id: str
    ) -> tuple[int, bool, str, str | None, str | None, str | None] | None:
        """Lock an existing tenant control row without implicitly creating an account."""
        return connection.execute(
            """SELECT lifecycle_epoch, data_disabled, deletion_state,
                      deletion_operation_id, deletion_key_digest, deletion_request_digest
               FROM tenant_lifecycle_controls WHERE user_id = %s FOR UPDATE""",
            (user_id,),
        ).fetchone()


    @staticmethod
    def _lock_tenant_control(
        connection: psycopg.Connection[Any], user_id: str
    ) -> tuple[int, bool, str, str | None, str | None, str | None]:
        """Lock tenant lifecycle first, the serialization point for every tenant operation."""
        connection.execute(
            """INSERT INTO tenant_lifecycle_controls (user_id) VALUES (%s)
               ON CONFLICT (user_id) DO NOTHING""", (user_id,),
        )
        result = connection.execute(
            """SELECT lifecycle_epoch, data_disabled, deletion_state,
                      deletion_operation_id, deletion_key_digest, deletion_request_digest
               FROM tenant_lifecycle_controls WHERE user_id = %s FOR UPDATE""",
            (user_id,),
        ).fetchone()
        return result


    def begin_tenant_deletion(
        self, user_id: str, *, idempotency_key: str, request_digest: str
    ) -> dict[str, Any]:
        """Linearize tenant deletion and join/replay the single pending operation."""
        _require_user(user_id)
        if not isinstance(idempotency_key, str) or not idempotency_key:
            raise StorageValidationError("INVALID_IDEMPOTENCY_KEY")
        if not isinstance(request_digest, str) or not re.fullmatch(r"[0-9a-f]{64}", request_digest):
            raise StorageValidationError("INVALID_DELETE_REQUEST_DIGEST")
        key_digest = hashlib.sha256(idempotency_key.encode("utf-8")).hexdigest()
        with self._transaction() as connection:
            _set_tenant(connection, user_id)
            epoch, disabled, state, operation_id, prior_key, prior_digest = self._lock_tenant_control(connection, user_id)
            if disabled:
                if prior_key == key_digest and prior_digest != request_digest:
                    raise RecordConflict("IDEMPOTENCY_KEY_REUSED_WITH_DIFFERENT_REQUEST")
                if prior_key == key_digest or state == "pending":
                    return {"operation_id": str(operation_id), "state": "pending", "lifecycle_epoch": epoch}
                # Completion erased the operation and key proof. A new request
                # after completion is an empty 204-equivalent result.
                return {"operation_id": None, "state": "complete", "lifecycle_epoch": epoch}
            connection.execute(
                """UPDATE tenant_lifecycle_controls SET reactivation_key_digest=NULL,
                   reactivation_request_digest=NULL, reactivation_consent_id=NULL,
                   reactivation_consent_version=NULL, reactivation_consent_scopes=NULL,
                   reactivation_consent_recorded_at=NULL WHERE user_id=%s""", (user_id,),
            )
            operation_id = connection.execute("SELECT eidos_uuid_v7()").fetchone()[0]
            connection.execute(
                """UPDATE tenant_lifecycle_controls SET data_disabled = true, deletion_state = 'pending',
                   deletion_operation_id = %s, deletion_key_digest = %s, deletion_request_digest = %s
                   WHERE user_id = %s""", (operation_id, key_digest, request_digest, user_id),
            )
            connection.execute("SELECT set_config('eidos.tenant_delete_transition', 'on', true)")
            connection.execute(
                """INSERT INTO tenant_deletion_store_proofs (user_id, store_name) VALUES
                   (%s,'postgres_rows'),(%s,'live_index_cache'),(%s,'object_versions'),
                   (%s,'provider_copies'),(%s,'backups') ON CONFLICT DO NOTHING""",
                (user_id,) * 5,
            )
            # Move every import behind its existing per-import worker while the
            # tenant control row remains locked. This prevents new acceptance.
            connection.execute(
                """UPDATE source_imports SET status = 'deletion_pending'
                   WHERE user_id = %s AND status NOT IN ('deletion_pending','deleted')""", (user_id,),
            )
            connection.execute(
                """INSERT INTO import_deletion_steps (user_id, source_import_id, step_name)
                   SELECT i.user_id, i.source_import_id, required.step_name
                   FROM source_imports i
                   CROSS JOIN (VALUES ('postgres_rows'), ('live_index_cache'), ('object_versions'),
                                      ('provider_copies'), ('backups')) AS required(step_name)
                   WHERE i.user_id=%s AND i.status='deletion_pending'
                   ON CONFLICT DO NOTHING""", (user_id,),
            )
            connection.execute(
                """INSERT INTO source_import_deletion_requests (user_id, source_import_id, reason)
                   SELECT user_id, source_import_id, 'user_requested' FROM source_imports
                   WHERE user_id = %s ON CONFLICT (user_id, source_import_id) DO NOTHING""", (user_id,),
            )
            connection.execute(
                """UPDATE conversation_jobs SET state='cancelled', lease_owner=NULL, lease_token=NULL,
                   lease_expires_at=NULL, finished_at=clock_timestamp(), updated_at=clock_timestamp()
                   WHERE user_id=%s AND state IN ('queued','retryable_failed','running')""", (user_id,),
            )
            return {"operation_id": str(operation_id), "state": "pending", "lifecycle_epoch": epoch}


    def complete_tenant_deletion_store(
        self, user_id: str, store_name: str, *, evidence_ref: str, result_code: str
    ) -> bool:
        """Record proof; purge PostgreSQL data and operation evidence only after all stores verify."""
        _require_user(user_id)
        allowed = {"postgres_rows", "live_index_cache", "object_versions", "provider_copies", "backups"}
        if (
            store_name not in allowed
            or not isinstance(evidence_ref, str)
            or not re.fullmatch(rf"evidence:{re.escape(store_name)}:[A-Za-z0-9_-]{{1,96}}", evidence_ref)
            or result_code not in {"PURGED", "NOT_FOUND"}
        ):
            raise StorageValidationError("INVALID_TENANT_DELETE_PROOF")
        with self._transaction() as connection:
            _set_tenant(connection, user_id)
            epoch, disabled, state, *_ = self._lock_tenant_control(connection, user_id)
            if not disabled or state != "pending":
                raise RecordNotFound("TENANT_DELETE_NOT_PENDING")
            connection.execute(
                """UPDATE tenant_deletion_store_proofs SET state='verified', attempts=attempts+1,
                   evidence_ref=%s, result_code=%s, updated_at=clock_timestamp()
                   WHERE user_id=%s AND store_name=%s AND state <> 'verified'""", (evidence_ref,result_code,user_id,store_name),
            )
            proof = connection.execute(
                "SELECT state FROM tenant_deletion_store_proofs WHERE user_id=%s AND store_name=%s",
                (user_id, store_name),
            ).fetchone()
            if proof is None:
                raise RecordNotFound("TENANT_DELETE_STORE_NOT_FOUND")
            remaining = connection.execute(
                """SELECT count(*) FROM tenant_deletion_store_proofs
                   WHERE user_id=%s AND store_name <> 'postgres_rows' AND state <> 'verified'""", (user_id,),
            ).fetchone()[0]
            if remaining:
                return False
            # Core v1 foreign keys are restrictive, not cascading. Purge in
            # dependency order in this transaction; remove derived selection
            # state while retaining the tenant lifecycle fence.
            for table in (
                "tenant_aggregation_outbox", "tenant_aggregation_snapshots",
                "tenant_import_selection_members", "tenant_import_selection_requests",
                "tenant_import_selections",
                "user_annotation_evidence_spans", "user_annotations", "evidence_spans",
                "observation_candidates", "extraction_run_leases", "extraction_run_inputs",
                "extraction_runs", "message_source_time_sidecars", "message_content_parts",
                "messages", "source_imports",
            ):
                connection.execute(f"DELETE FROM {table} WHERE user_id=%s", (user_id,))
            connection.execute(
                """UPDATE tenant_deletion_store_proofs SET state='verified',
                   evidence_ref='evidence:postgres_rows:transactional-purge', result_code='PURGED',
                   attempts=attempts+1, updated_at=clock_timestamp()
                   WHERE user_id=%s AND store_name='postgres_rows'""", (user_id,),
            )
            connection.execute("DELETE FROM tenant_deletion_store_proofs WHERE user_id=%s", (user_id,))
            connection.execute(
                """UPDATE tenant_lifecycle_controls SET data_disabled=true, deletion_state='active',
                   deletion_operation_id=NULL, deletion_key_digest=NULL, deletion_request_digest=NULL
                   WHERE user_id=%s""", (user_id,),
            )
            return True


    def record_tenant_deletion_store_failure(
        self, user_id: str, store_name: str, *, error_code: str
    ) -> None:
        """Keep deletion pending when any required store cannot prove purge."""
        _require_user(user_id)
        if store_name not in {"postgres_rows", "live_index_cache", "object_versions", "provider_copies", "backups"}:
            raise StorageValidationError("INVALID_TENANT_DELETE_STORE")
        if not isinstance(error_code, str) or not re.fullmatch(r"[A-Z0-9_]{1,96}", error_code):
            raise StorageValidationError("INVALID_TENANT_DELETE_ERROR_CODE")
        with self._transaction() as connection:
            _set_tenant(connection, user_id)
            _epoch, disabled, state, *_ = self._lock_tenant_control(connection, user_id)
            if not disabled or state != "pending":
                raise RecordNotFound("TENANT_DELETE_NOT_PENDING")
            if store_name == "postgres_rows":
                connection.execute("SELECT set_config('eidos.tenant_delete_transition', 'on', true)")
            connection.execute(
                """UPDATE tenant_deletion_store_proofs SET state='retryable_failed', attempts=attempts+1,
                   result_code=%s, updated_at=clock_timestamp() WHERE user_id=%s AND store_name=%s""",
                (error_code, user_id, store_name),
            )


    def get_tenant_deletion(self, user_id: str) -> dict[str, Any] | None:
        """Return pending operation metadata without exposing per-store evidence."""
        _require_user(user_id)
        with self._transaction() as connection:
            _set_tenant(connection, user_id)
            control = self._lock_existing_tenant_control(connection, user_id)
            if control is None or control[2] != "pending":
                return None
            return {"operation_id": str(control[3]), "state": "pending", "lifecycle_epoch": control[0]}


    def reactivate_tenant(
        self, user_id: str, *, consent_record_id: str, consent_version: str,
        consent_scope_ids: Sequence[str], idempotency_key: str, request_digest: str,
        authenticated: bool,
    ) -> dict[str, Any]:
        """Persist fresh consent and open one new lifecycle epoch atomically."""
        _require_user(user_id)
        _record_id({"consent_record_id": consent_record_id}, "consent_record_id")
        if not isinstance(consent_version, str) or not consent_version.strip() or len(consent_version) > 128:
            raise StorageValidationError("INVALID_CONSENT_VERSION")
        if (
            not isinstance(consent_scope_ids, Sequence) or isinstance(consent_scope_ids, (str, bytes))
            or not consent_scope_ids or any(not isinstance(scope, str) or not scope.strip() for scope in consent_scope_ids)
            or len(set(consent_scope_ids)) != len(consent_scope_ids)
        ):
            raise StorageValidationError("INVALID_CONSENT_SCOPES")
        if not isinstance(idempotency_key, str) or not idempotency_key:
            raise StorageValidationError("INVALID_IDEMPOTENCY_KEY")
        if not isinstance(request_digest, str) or not re.fullmatch(r"[0-9a-f]{64}", request_digest):
            raise StorageValidationError("INVALID_REACTIVATION_REQUEST_DIGEST")
        if authenticated is not True:
            raise StorageValidationError("AUTHENTICATED_CONSENT_REQUIRED")
        key_digest = hashlib.sha256(idempotency_key.encode("utf-8")).hexdigest()
        normalized_scopes = sorted(consent_scope_ids)
        with self._transaction() as connection:
            _set_tenant(connection, user_id)
            epoch, disabled, state, *_ = self._lock_tenant_control(connection, user_id)
            control = connection.execute(
                """SELECT reactivation_key_digest, reactivation_request_digest,
                          reactivation_consent_id, reactivation_consent_version,
                          reactivation_consent_scopes, lifecycle_epoch FROM tenant_lifecycle_controls
                   WHERE user_id=%s""", (user_id,),
            ).fetchone()
            if disabled:
                if state != "active":
                    raise RecordConflict("TENANT_DELETE_NOT_COMPLETE")
                if control[0] is not None:
                    if control[0] == key_digest and control[1] != request_digest:
                        raise RecordConflict("IDEMPOTENCY_KEY_REUSED_WITH_DIFFERENT_REQUEST")
                    if control[0] == key_digest and control[1] == request_digest:
                        return {"state": "active", "lifecycle_epoch": control[5], "replayed": True}
            else:
                if control[0] == key_digest:
                    if control[1] != request_digest:
                        raise RecordConflict("IDEMPOTENCY_KEY_REUSED_WITH_DIFFERENT_REQUEST")
                    return {"state": "active", "lifecycle_epoch": control[5], "replayed": True}
                # A distinct key while active is an empty no-op and cannot open
                # another epoch or replace the consent evidence.
                return {"state": "active", "lifecycle_epoch": epoch, "replayed": False}
            row = connection.execute(
                """UPDATE tenant_lifecycle_controls SET lifecycle_epoch=lifecycle_epoch+1,
                   data_disabled=false, reactivation_key_digest=%s, reactivation_request_digest=%s,
                   reactivation_consent_id=%s, reactivation_consent_version=%s,
                   reactivation_consent_scopes=%s, reactivation_consent_recorded_at=clock_timestamp()
                   WHERE user_id=%s RETURNING lifecycle_epoch""",
                (key_digest, request_digest, consent_record_id, consent_version,
                 Jsonb(normalized_scopes), user_id),
            ).fetchone()
            return {"state": "active", "lifecycle_epoch": row[0], "replayed": False}


    def accept_import_and_enqueue_jobs(
        self,
        user_id: str,
        record: Mapping[str, Any],
        *,
        route: str,
        request_idempotency_key: str,
        jobs: Sequence[Mapping[str, Any]],
    ) -> dict[str, Any]:
        """Atomically accept a processing import and enqueue its single ingest job."""
        value = _owner_record(user_id, record)
        source_import_id = _record_id(value, "source_import_id")
        _record_id(value, "consent_record_id")
        if value.get("consent_status") != "verified":
            raise StorageValidationError("CONSENT_RECEIPT_NOT_VERIFIED")
        if value.get("status") != "processing":
            raise StorageValidationError("IMPORT_MUST_START_PROCESSING")
        if not isinstance(route, str) or not route or len(route) > 256:
            raise StorageValidationError("INVALID_IDEMPOTENCY_ROUTE")
        if not isinstance(request_idempotency_key, str) or not request_idempotency_key or len(request_idempotency_key) > 256:
            raise StorageValidationError("INVALID_IDEMPOTENCY_KEY")
        if not isinstance(jobs, Sequence) or isinstance(jobs, (str, bytes)) or len(jobs) != 1:
            raise StorageValidationError("EXACTLY_ONE_INGEST_JOB_REQUIRED")
        job = jobs[0]
        if not isinstance(job, Mapping) or set(job) != {
            "conversation_id", "job_type", "job_version", "idempotency_key"
        }:
            raise StorageValidationError("INVALID_INGEST_JOB_SPEC")
        if job.get("conversation_id") is not None or job.get("job_type") != "ingest_import":
            raise StorageValidationError("INVALID_INGEST_JOB_SPEC")
        job_version = job.get("job_version")
        job_key = job.get("idempotency_key")
        if not isinstance(job_version, str) or not job_version or len(job_version) > 128:
            raise StorageValidationError("INVALID_JOB_VERSION")
        if not isinstance(job_key, str) or not job_key or len(job_key) > 256:
            raise StorageValidationError("INVALID_JOB_IDEMPOTENCY_KEY")

        # Compute the digest at the storage boundary so callers cannot cause a
        # changed request to replay by reusing an unrelated digest.
        consent_scopes = value["consent_scope_ids"]
        if (
            not isinstance(consent_scopes, list)
            or any(not isinstance(scope, str) or not scope for scope in consent_scopes)
            or len(set(consent_scopes)) != len(consent_scopes)
        ):
            raise StorageValidationError("INVALID_CONSENT_SCOPE_IDS")
        digest_value = {
            "schema_version": "m3-import-request-v1",
            "route": route,
            "source_type": value["source_type"],
            "source_content_hash": value["source_content_hash"],
            "consent_record_id": value["consent_record_id"],
            "consent_version": value["consent_version"],
            "consent_scope_ids": sorted(consent_scopes),
            "semantic_jobs": [{"job_type": "ingest_import"}],
        }
        if value.get("source_locator") is not None:
            digest_value["source_locator"] = value["source_locator"]
        canonical_request_digest = hashlib.sha256(
            json.dumps(digest_value, ensure_ascii=False, sort_keys=True,
                       separators=(",", ":"), allow_nan=False).encode("utf-8")
        ).hexdigest()

        key_digest = hashlib.sha256(request_idempotency_key.encode("utf-8")).hexdigest()
        with self._transaction() as connection:
            _set_tenant(connection, user_id)
            _epoch, disabled, *_ = self._lock_tenant_control(connection, user_id)
            if disabled:
                raise RecordConflict("TENANT_DATA_DISABLED")
            connection.execute(
                "SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))",
                (f"{user_id}:{route}:{key_digest}",),
            )
            prior = connection.execute(
                """SELECT payload_digest, source_import_id FROM source_import_intents
                   WHERE user_id = %s AND route = %s AND idempotency_key_digest = %s""",
                (user_id, route, key_digest),
            ).fetchone()
            if prior is not None:
                if prior[0] != canonical_request_digest:
                    raise RecordConflict("IDEMPOTENCY_KEY_REUSED_WITH_DIFFERENT_REQUEST")
                existing_id = _string_id(prior[1])
                status_row = connection.execute(
                    """SELECT status FROM source_imports
                       WHERE user_id = %s AND source_import_id = %s""",
                    (user_id, existing_id),
                ).fetchone()
                if status_row is None:
                    raise RecordNotFound("SOURCE_IMPORT_NOT_FOUND")
                job_rows = connection.execute(
                    """SELECT job_id FROM conversation_jobs
                       WHERE user_id = %s AND source_import_id = %s
                         AND job_type = 'ingest_import' AND conversation_id IS NULL""",
                    (user_id, existing_id),
                ).fetchall()
                if len(job_rows) != 1:
                    raise RecordNotFound("INGEST_JOB_NOT_FOUND")
                return {
                    "source_import_id": existing_id,
                    "job_ids": [str(job_rows[0][0])],
                    "disposition": "replay",
                    "import_status": status_row[0],
                }

            inserted = connection.execute(
                """INSERT INTO source_imports (
                    user_id, source_import_id, source_type, source_content_hash,
                    consent_record_id, consent_version, consent_scope_ids, consent_status,
                    status, observed_at, recorded_at, source_locator, parser_name,
                    parser_version, failure_code, failure_code_present, schema_version
                ) VALUES (
                    %s, %s, %s, %s, %s, %s, %s, %s, 'processing', %s, %s, %s, %s, %s,
                    %s, %s, %s
                ) ON CONFLICT DO NOTHING RETURNING source_import_id""",
                (
                    user_id, source_import_id, value["source_type"], value["source_content_hash"],
                    value["consent_record_id"], value["consent_version"],
                    Jsonb(value["consent_scope_ids"]), value["consent_status"],
                    value["observed_at"], value["recorded_at"], value["source_locator"],
                    value["parser_name"], value["parser_version"], value.get("failure_code"),
                    "failure_code" in value, value["schema_version"],
                ),
            ).fetchone()
            if inserted is None:
                raise RecordConflict("SOURCE_IMPORT_ID_ALREADY_EXISTS")
            connection.execute(
                """INSERT INTO source_import_intents
                   (user_id, route, idempotency_key_digest, payload_digest, source_import_id)
                   VALUES (%s, %s, %s, %s, %s)""",
                (user_id, route, key_digest, canonical_request_digest, source_import_id),
            )
            job_row = connection.execute(
                """INSERT INTO conversation_jobs
                   (user_id, source_import_id, conversation_id, job_type, job_version, idempotency_key)
                   VALUES (%s, %s, NULL, 'ingest_import', %s, %s)
                   RETURNING job_id""",
                (user_id, source_import_id, job_version, job_key),
            ).fetchone()
            job_id = str(job_row[0])
            connection.execute(
                """INSERT INTO job_outbox_events
                   (user_id, source_import_id, job_id, event_type, idempotency_key)
                   VALUES (%s, %s, %s, 'conversation_job_queued', %s)""",
                (user_id, source_import_id, job_id, "job:" + job_id),
            )
            connection.execute(
                """INSERT INTO import_job_outcomes (user_id, source_import_id, job_id)
                   VALUES (%s, %s, %s)""", (user_id, source_import_id, job_id),
            )
            return {
                "source_import_id": source_import_id,
                "job_ids": [job_id],
                "disposition": "new",
                "import_status": "processing",
            }


    def get_import_status(self, user_id: str, source_import_id: str) -> dict[str, Any] | None:
        """Return tenant-scoped, content-free import outcome and job-state counts."""
        _require_user(user_id)
        _record_id({"source_import_id": source_import_id}, "source_import_id")
        with self._transaction() as connection:
            _set_tenant(connection, user_id)
            _epoch, tenant_disabled, *_ = self._lock_tenant_control(connection, user_id)
            if tenant_disabled:
                return None
            tenant_state = connection.execute(
                "SELECT deletion_state FROM tenant_lifecycle_controls WHERE user_id=%s", (user_id,)
            ).fetchone()[0]
            if tenant_state == "pending":
                return None
            status_row = connection.execute(
                """SELECT status, updated_at, retention_due_at
                   FROM source_imports
                   WHERE user_id = %s AND source_import_id = %s
                   FOR UPDATE""",
                (user_id, source_import_id),
            ).fetchone()
            if status_row is None:
                return None
            expired = connection.execute(
                """SELECT clock_timestamp() >= retention_due_at
                   FROM source_imports
                   WHERE user_id = %s AND source_import_id = %s""",
                (user_id, source_import_id),
            ).fetchone()[0]
            synthesized_deletion = expired and status_row[0] not in {"deletion_pending", "deleted"}
            status = "deletion_pending" if synthesized_deletion else status_row[0]
            fenced = expired or status in {"deletion_pending", "deleted"}
            if fenced:
                empty_counts = dict.fromkeys(("accepted", "rejected", "unsupported", "quarantined"), 0)
                empty_states = {
                    state: 0 for state in (
                        "queued", "running", "retryable_failed", "terminal_failed", "succeeded", "cancelled"
                    )
                }
                return {
                    "source_import_id": source_import_id,
                    "status": status,
                    "updated_at": max(
                        status_row[1], status_row[2] if synthesized_deletion else status_row[1]
                    ),
                    "counts": empty_counts,
                    "job_state_counts": empty_states,
                    "safe_error_categories": [],
                }
            count_row = connection.execute(
                """SELECT COALESCE(sum(o.accepted_count), 0),
                          COALESCE(sum(o.rejected_count), 0),
                          COALESCE(sum(o.unsupported_count), 0),
                          COALESCE(sum(o.quarantined_count), 0)
                   FROM import_job_outcomes o
                   WHERE o.user_id = %s AND o.source_import_id = %s""",
                (user_id, source_import_id),
            ).fetchone()
            state_rows = connection.execute(
                """SELECT state, count(*) FROM conversation_jobs
                   WHERE user_id = %s AND source_import_id = %s GROUP BY state""",
                (user_id, source_import_id),
            ).fetchall()
            safe_error_rows = connection.execute(
                """SELECT DISTINCT category FROM import_job_outcomes o,
                          unnest(o.safe_error_categories) AS category
                   WHERE o.user_id = %s AND o.source_import_id = %s ORDER BY category""",
                (user_id, source_import_id),
            ).fetchall()
            updated_at = connection.execute(
                """SELECT GREATEST(
                          %s::timestamptz,
                          COALESCE((SELECT max(j.updated_at) FROM conversation_jobs j
                                    WHERE j.user_id = %s AND j.source_import_id = %s), %s),
                          COALESCE((SELECT max(o.updated_at) FROM import_job_outcomes o
                                    WHERE o.user_id = %s AND o.source_import_id = %s), %s)
                   )""",
                (status_row[1], user_id, source_import_id, status_row[1],
                 user_id, source_import_id, status_row[1]),
            ).fetchone()[0]
            job_state_counts = {
                state: 0 for state in (
                    "queued", "running", "retryable_failed", "terminal_failed", "succeeded", "cancelled"
                )
            }
            job_state_counts.update({state: amount for state, amount in state_rows})
            return {
                "source_import_id": source_import_id,
                "status": status,
                "updated_at": updated_at,
                "counts": dict(zip(("accepted", "rejected", "unsupported", "quarantined"), count_row)),
                "job_state_counts": job_state_counts,
                "safe_error_categories": [row[0] for row in safe_error_rows],
            }


    def list_imports(
        self, user_id: str, *, cursor: str | None = None, limit: int = 50,
    ) -> dict[str, Any]:
        """List active tenant imports with content-free metadata and selection state."""
        _require_user(user_id)
        if not isinstance(limit, int) or isinstance(limit, bool) or not 1 <= limit <= 100:
            raise StorageValidationError("INVALID_IMPORT_PAGE_SIZE")
        decoded_cursor = _decode_import_cursor(cursor) if cursor is not None else None
        with self._transaction(user_id) as connection:
            selection_version, _ = _fence_ineligible_selection_members(connection, user_id)
            cursor_at, cursor_id = decoded_cursor or (None, None)
            rows = connection.execute(
                """SELECT i.source_import_id, i.accepted_at, i.retention_due_at, i.status,
                          counts.accepted, counts.rejected, counts.unsupported, counts.quarantined,
                          errors.categories, (m.source_import_id IS NOT NULL)
                   FROM source_imports i
                   LEFT JOIN LATERAL (
                       SELECT COALESCE(sum(o.accepted_count), 0)::bigint AS accepted,
                              COALESCE(sum(o.rejected_count), 0)::bigint AS rejected,
                              COALESCE(sum(o.unsupported_count), 0)::bigint AS unsupported,
                              COALESCE(sum(o.quarantined_count), 0)::bigint AS quarantined
                       FROM import_job_outcomes o
                       WHERE o.user_id = i.user_id AND o.source_import_id = i.source_import_id
                   ) counts ON true
                   LEFT JOIN LATERAL (
                       SELECT COALESCE(array_agg(DISTINCT category ORDER BY category), ARRAY[]::text[]) AS categories
                       FROM import_job_outcomes outcome
                       CROSS JOIN LATERAL unnest(outcome.safe_error_categories) AS categories(category)
                       WHERE outcome.user_id = i.user_id AND outcome.source_import_id = i.source_import_id
                   ) errors ON true
                   LEFT JOIN tenant_import_selection_members m
                     ON m.user_id = i.user_id AND m.source_import_id = i.source_import_id
                   WHERE i.user_id = %s
                     AND i.status NOT IN ('deletion_pending', 'deleted')
                     AND i.retention_due_at > clock_timestamp()
                     AND (%s::timestamptz IS NULL OR (i.accepted_at, i.source_import_id) < (%s, %s::uuid))
                   ORDER BY i.accepted_at DESC, i.source_import_id DESC LIMIT %s""",
                (user_id, cursor_at, cursor_at, cursor_id, limit + 1),
            ).fetchall()
            has_more = len(rows) > limit
            page = rows[:limit]
            items = [{
                "source_import_id": str(row[0]),
                "accepted_at": row[1],
                "retention_due_at": row[2],
                "status": row[3],
                "counts": dict(zip(("accepted", "rejected", "unsupported", "quarantined"), row[4:8])),
                "safe_error_categories": list(row[8]),
                "included": row[9],
                "selection_version": selection_version,
            } for row in page]
            next_cursor = _encode_import_cursor(page[-1][1], page[-1][0]) if has_more and page else None
            return {"items": items, "next_cursor": next_cursor, "selection_version": selection_version}

    def get_import_selection(self, user_id: str) -> dict[str, Any] | None:
        """Read the current tenant selection and its monotonically increasing version."""
        _require_user(user_id)
        with self._transaction(user_id) as connection:
            selection_version, _ = _fence_ineligible_selection_members(connection, user_id)
            row = connection.execute(
                """SELECT selection_version, updated_at FROM tenant_import_selections
                   WHERE user_id = %s""", (user_id,),
            ).fetchone()
            ids = connection.execute(
                """SELECT m.source_import_id FROM tenant_import_selection_members m
                   JOIN source_imports i ON i.user_id = m.user_id AND i.source_import_id = m.source_import_id
                   WHERE m.user_id = %s AND i.status IN ('completed', 'completed_with_errors')
                     AND i.consent_status = 'verified' AND i.retention_due_at > clock_timestamp()
                   ORDER BY m.source_import_id""", (user_id,),
            ).fetchall()
            return {
                "selection_version": selection_version, "updated_at": row[1],
                "selected_import_ids": [str(item[0]) for item in ids],
            }

    def replace_import_selection(
        self,
        user_id: str,
        selected_import_ids: Sequence[str],
        *,
        expected_version: int,
        idempotency_key: str,
        route: str = "/v1/moon/import-selection",
    ) -> dict[str, Any]:
        """Atomically replace selected imports, fence exclusions, and enqueue a new view snapshot."""
        _require_user(user_id)
        if (
            not isinstance(selected_import_ids, Sequence)
            or isinstance(selected_import_ids, (str, bytes))
            or len(selected_import_ids) > 1000
            or not isinstance(expected_version, int) or isinstance(expected_version, bool) or expected_version < 0
            or not isinstance(idempotency_key, str) or not idempotency_key or len(idempotency_key) > 256
            or not isinstance(route, str) or not route or len(route) > 256
        ):
            raise StorageValidationError("INVALID_IMPORT_SELECTION")
        normalized_ids = sorted(selected_import_ids)
        if (
            any(not isinstance(item, str) or not item for item in normalized_ids)
            or len(set(normalized_ids)) != len(normalized_ids)
        ):
            raise StorageValidationError("INVALID_IMPORT_SELECTION")
        selected_uuids = [_record_id({"source_import_id": item}, "source_import_id") for item in normalized_ids]
        key_digest = hashlib.sha256(idempotency_key.encode("utf-8")).hexdigest()
        payload_digest = hashlib.sha256(json.dumps(
            {"route": route, "selected_import_ids": normalized_ids,
             "expected_selection_version": expected_version},
            sort_keys=True, separators=(",", ":"),
        ).encode("utf-8")).hexdigest()
        with self._transaction(user_id) as connection:
            _fence_ineligible_selection_members(connection, user_id)
            selection_row = connection.execute(
                """SELECT selection_version FROM tenant_import_selections
                   WHERE user_id = %s FOR UPDATE""", (user_id,),
            ).fetchone()
            current_version = selection_row[0]
            prior = connection.execute(
                """SELECT payload_digest, result_status, result_selection_version,
                          result_snapshot_version FROM tenant_import_selection_requests
                   WHERE user_id = %s AND idempotency_key_digest = %s""",
                (user_id, key_digest),
            ).fetchone()
            if prior is not None:
                if prior[0] != payload_digest:
                    raise RecordConflict("IDEMPOTENCY_KEY_REUSED_WITH_DIFFERENT_REQUEST")
                return {
                    "status": prior[1], "selection_version": prior[2],
                    "snapshot_version": prior[3], "replayed": True,
                }
            if current_version != expected_version:
                raise RecordConflict("SELECTION_VERSION_MISMATCH")
            if selected_uuids:
                eligible = connection.execute(
                    """SELECT i.source_import_id FROM source_imports i
                       WHERE i.user_id = %s AND i.source_import_id = ANY(%s::uuid[])
                         AND i.status IN ('completed', 'completed_with_errors')
                         AND i.consent_status = 'verified' AND i.retention_due_at > clock_timestamp()
                         AND EXISTS (
                            SELECT 1 FROM observation_candidates c
                            JOIN evidence_spans e ON e.user_id = c.user_id
                              AND e.source_import_id = c.source_import_id
                              AND e.observation_candidate_id = c.observation_candidate_id
                            JOIN messages msg ON msg.user_id = e.user_id
                              AND msg.source_import_id = e.source_import_id AND msg.message_id = e.message_id
                            WHERE c.user_id = i.user_id AND c.source_import_id = i.source_import_id
                              AND c.candidate_status = 'evidence_validated'
                              AND e.validation_status = 'valid' AND e.attribution_status = 'direct_evidence'
                              AND e.label_verification = 'verified' AND msg.role = 'user'
                         )""",
                    (user_id, selected_uuids),
                ).fetchall()
                if {str(row[0]) for row in eligible} != set(selected_uuids):
                    raise StorageValidationError("IMPORT_SELECTION_NOT_ELIGIBLE")
            current_ids = connection.execute(
                """SELECT source_import_id FROM tenant_import_selection_members
                   WHERE user_id = %s ORDER BY source_import_id""", (user_id,),
            ).fetchall()
            if [str(row[0]) for row in current_ids] == selected_uuids:
                latest = connection.execute(
                    """SELECT snapshot_version, state FROM tenant_aggregation_snapshots
                       WHERE user_id = %s AND selection_version = %s""",
                    (user_id, current_version),
                ).fetchone()
                snapshot_version, state = latest if latest is not None else (0, "completed")
                connection.execute(
                    """INSERT INTO tenant_import_selection_requests
                       (user_id, idempotency_key_digest, payload_digest, result_status,
                        result_selection_version, result_snapshot_version)
                       VALUES (%s,%s,%s,%s,%s,%s)""",
                    (user_id, key_digest, payload_digest, state, current_version, snapshot_version),
                )
                return {"status": state, "selection_version": current_version,
                        "snapshot_version": snapshot_version, "replayed": False}

            connection.execute(
                "DELETE FROM tenant_import_selection_members WHERE user_id = %s", (user_id,)
            )
            if selected_uuids:
                with connection.cursor() as cursor:
                    cursor.executemany(
                        """INSERT INTO tenant_import_selection_members (user_id, source_import_id)
                           VALUES (%s,%s)""", [(user_id, item) for item in selected_uuids],
                    )
            updated = connection.execute(
                """UPDATE tenant_import_selections SET selection_version = selection_version + 1,
                     updated_at = clock_timestamp() WHERE user_id = %s RETURNING selection_version""",
                (user_id,),
            ).fetchone()
            new_selection_version = updated[0]
            snapshot_version = connection.execute(
                """SELECT COALESCE(MAX(snapshot_version), 0) + 1
                   FROM tenant_aggregation_snapshots WHERE user_id = %s""", (user_id,),
            ).fetchone()[0]
            connection.execute(
                """INSERT INTO tenant_aggregation_snapshots
                   (user_id, snapshot_version, selection_version, selected_import_ids, state)
                   VALUES (%s,%s,%s,%s,'updating')""",
                (user_id, snapshot_version, new_selection_version, selected_uuids),
            )
            connection.execute(
                """INSERT INTO tenant_aggregation_outbox (user_id, snapshot_version, selection_version)
                   VALUES (%s,%s,%s)""", (user_id, snapshot_version, new_selection_version),
            )
            connection.execute(
                """INSERT INTO tenant_import_selection_requests
                   (user_id, idempotency_key_digest, payload_digest, result_status,
                    result_selection_version, result_snapshot_version)
                   VALUES (%s,%s,%s,'updating',%s,%s)""",
                (user_id, key_digest, payload_digest, new_selection_version, snapshot_version),
            )
            return {"status": "updating", "selection_version": new_selection_version,
                    "snapshot_version": snapshot_version, "replayed": False}

    def replace_v06_synthetic_index_snapshot(
        self,
        user_id: str,
        records: Sequence[Any],
        lineage_spec: Any,
        *,
        source_import_bindings: Mapping[str, str] | None = None,
        delete_source_record_ids: Sequence[str] = (),
    ) -> dict[str, Any]:
        """Persist a conditional synthetic index snapshot and explicit source tombstones.

        This local storage primitive accepts only `CorpusRecord` inputs and
        persists hashes/locators, never source text or term strings. Deletion
        tombstones are explicit inputs. Import bindings are never inferred from
        locators or backfilled for legacy rows; callers must provide a complete
        corpus-record-to-import mapping to make entries queryable.
        """
        from eidos.retrieval.v06_corpus import CorpusRecord
        from eidos.retrieval.v06_index_lifecycle import (
            advance_synthetic_index_lifecycle,
        )
        from eidos.retrieval.v06_index_lineage import IndexLineageSpec

        _require_user(user_id)
        if not isinstance(lineage_spec, IndexLineageSpec):
            raise StorageValidationError("SYNTHETIC_INDEX_LINEAGE_SPEC_REQUIRED")
        if not isinstance(records, Sequence) or any(
            not isinstance(record, CorpusRecord) for record in records
        ):
            raise StorageValidationError("SYNTHETIC_INDEX_CORPUS_RECORDS_REQUIRED")
        if not isinstance(delete_source_record_ids, Sequence) or any(
            not isinstance(source_id, str) or not source_id
            for source_id in delete_source_record_ids
        ):
            raise StorageValidationError("SYNTHETIC_INDEX_DELETE_IDS_INVALID")
        record_ids = [record.corpus_record_id for record in records]
        if not isinstance(source_import_bindings, Mapping):
            raise StorageValidationError("SYNTHETIC_INDEX_IMPORT_BINDINGS_REQUIRED")
        if set(source_import_bindings) != set(record_ids) or len(record_ids) != len(set(record_ids)):
            raise StorageValidationError("SYNTHETIC_INDEX_IMPORT_BINDINGS_INCOMPLETE")
        for source_import_id in source_import_bindings.values():
            _record_id({"source_import_id": source_import_id}, "source_import_id")


        with self._transaction(user_id) as connection:
            new_tombstone_count = 0
            for source_record_id in sorted(set(delete_source_record_ids)):
                inserted = connection.execute(
                    """INSERT INTO v06_synthetic_index_source_tombstones
                       (user_id, source_record_id) VALUES (%s,%s)
                       ON CONFLICT DO NOTHING""",
                    (user_id, source_record_id),
                )
                new_tombstone_count += inserted.rowcount
            tombstones = tuple(
                row[0]
                for row in connection.execute(
                    """SELECT source_record_id
                       FROM v06_synthetic_index_source_tombstones
                       WHERE user_id = %s ORDER BY source_record_id""",
                    (user_id,),
                ).fetchall()
            )
            lifecycle = advance_synthetic_index_lifecycle(
                None,
                tuple(records),
                lineage_spec,
                delete_source_record_ids=tombstones,
            )
            index = lifecycle.state.active_index
            deleted_entry_count = 0
            if tombstones:
                deleted_entry_count = connection.execute(
                    """DELETE FROM v06_synthetic_index_entries
                       WHERE user_id = %s AND source_record_id = ANY(%s)""",
                    (user_id, list(tombstones)),
                ).rowcount

            index_ref_id = lineage_spec.index_ref_id
            current = connection.execute(
                """SELECT index_identity_id FROM v06_synthetic_index_generations
                   WHERE user_id = %s AND index_ref_id = %s AND active
                   FOR UPDATE""",
                (user_id, index_ref_id),
            ).fetchone()
            current_identity_id = str(current[0]) if current is not None else None
            if index is None:
                if current_identity_id is not None:
                    connection.execute(
                        """UPDATE v06_synthetic_index_generations SET active = false
                           WHERE user_id = %s AND index_identity_id = %s""",
                        (user_id, current_identity_id),
                    )
                return {
                    "state": "empty",
                    "active_index_identity_id": None,
                    "changed": bool(new_tombstone_count or deleted_entry_count or current_identity_id),
                    "runnable": False,
                    "preparation_status": "PREPARATION_ONLY",
                    "deleted_entry_count": deleted_entry_count,
                }

            identity = index.index_identity_id
            same_active = current_identity_id == identity
            if current_identity_id is not None and not same_active:
                connection.execute(
                    """UPDATE v06_synthetic_index_generations SET active = false
                       WHERE user_id = %s AND index_identity_id = %s""",
                    (user_id, current_identity_id),
                )

            expected_generation = (
                identity,
                index.index_identity_sha256,
                index.manifest_sha256,
                index.source_release_ref_id,
                index.corpus_manifest_sha256,
                index.lineage_manifest_sha256,
                index.index_ref_id,
                index.index_config_ref_id,
                index.index_config_sha256,
                index.candidate_status,
                index.preparation_status,
                index.runnable,
            )
            generation_row = connection.execute(
                """SELECT index_identity_id, index_identity_sha256, manifest_sha256,
                          source_release_ref_id, corpus_manifest_sha256,
                          lineage_manifest_sha256, index_ref_id, index_config_ref_id,
                          index_config_sha256, candidate_status, preparation_status,
                          runnable
                   FROM v06_synthetic_index_generations
                   WHERE user_id = %s AND index_identity_id = %s FOR UPDATE""",
                (user_id, identity),
            ).fetchone()
            if generation_row is not None and tuple(generation_row) != expected_generation:
                raise RecordConflict("SYNTHETIC_INDEX_GENERATION_IDENTITY_CONFLICT")

            if generation_row is None:
                connection.execute(
                    """INSERT INTO v06_synthetic_index_generations (
                       user_id, index_identity_id, index_identity_sha256, manifest_sha256,
                       source_release_ref_id, corpus_manifest_sha256, lineage_manifest_sha256,
                       index_ref_id, index_config_ref_id, index_config_sha256,
                       candidate_status, preparation_status, runnable, active
                       ) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,true)""",
                    (user_id, *expected_generation),
                )
            elif not same_active:
                connection.execute(
                    """UPDATE v06_synthetic_index_generations SET active = true
                       WHERE user_id = %s AND index_identity_id = %s""",
                    (user_id, identity),
                )

            expected_entries = [
                (
                    user_id,
                    identity,
                    posting.term_sha256,
                    source.corpus_record_id,
                    source.source_record_id,
                    source.conversation_group_id,
                    source.message_id,
                    source.content_part_id,
                    source.role,
                    source.message_ordinal,
                    source.start_offset,
                    source.end_offset,
                    source.source_text_sha256,
                    source.span_sha256,
                    source.source_time,
                    source.source_time_status,
                )
                for posting in index.postings
                for source in posting.sources
            ]
            stored_entries = connection.execute(
                """SELECT user_id, index_identity_id, term_sha256, corpus_record_id,
                          source_record_id, conversation_group_id, message_id,
                          content_part_id, role, message_ordinal, start_offset, end_offset,
                          source_text_sha256, span_sha256, source_time, source_time_status
                   FROM v06_synthetic_index_entries
                   WHERE user_id = %s AND index_identity_id = %s
                   ORDER BY corpus_record_id""",
                (user_id, identity),
            ).fetchall()
            expected_entries.sort(key=lambda row: row[3])
            if generation_row is not None and tuple(map(tuple, stored_entries)) != tuple(expected_entries):
                raise RecordConflict("SYNTHETIC_INDEX_ENTRY_SET_MISMATCH")
            if generation_row is None:
                connection.cursor().executemany(
                    """INSERT INTO v06_synthetic_index_entries (
                       user_id, index_identity_id, term_sha256, corpus_record_id,
                       source_record_id, conversation_group_id, message_id, content_part_id,
                       role, message_ordinal, start_offset, end_offset, source_text_sha256,
                       span_sha256, source_time, source_time_status
                       ) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
                    expected_entries,
                )
            if source_import_bindings is not None:
                import_ids = sorted(set(source_import_bindings.values()))
                for source_import_id in import_ids:
                    import_row = connection.execute(
                        """SELECT status, consent_status, retention_due_at > statement_timestamp()
                           FROM source_imports WHERE user_id = %s AND source_import_id = %s
                           FOR UPDATE""",
                        (user_id, source_import_id),
                    ).fetchone()
                    if (
                        import_row is None
                        or import_row[0] not in {"completed", "completed_with_errors"}
                        or import_row[1] != "verified"
                        or not import_row[2]
                    ):
                        raise RecordNotFound("SYNTHETIC_INDEX_SOURCE_IMPORT_NOT_ELIGIBLE")
                stored_record_ids = {entry[3] for entry in expected_entries}
                for record in records:
                    if record.corpus_record_id not in stored_record_ids:
                        continue
                    locator = record.source_locator
                    source_import_id = source_import_bindings[record.corpus_record_id]
                    # SourceLocator.message_ordinal is local to its source record;
                    # messages.sequence is global within the import. Bind by the
                    # explicit source message/conversation/role and exact part text,
                    # never by equating those different ordinal domains.
                    canonical_rows = connection.execute(
                        """SELECT m.message_id, p.content_part_id
                           FROM messages m
                             JOIN message_content_parts p
                               ON p.user_id = m.user_id AND p.message_id = m.message_id
                             WHERE m.user_id = %s AND m.source_import_id = %s
                               AND m.source_message_id = %s AND m.role = %s
                               AND m.conversation_id = %s
                               AND p.part_type = 'text'
                               AND p.payload ->> 'text' = %s
                           ORDER BY p.content_part_id""",
                        (user_id, source_import_id, locator.message_id, locator.role,
                         locator.conversation_group_id, record.text),
                    ).fetchall()
                    if len(canonical_rows) != 1:
                        raise RecordConflict("SYNTHETIC_INDEX_CANONICAL_MESSAGE_BINDING_MISMATCH")
                    canonical_message_id, canonical_content_part_id = canonical_rows[0]

                    sidecars = connection.execute(
                        """SELECT status, raw_timestamp FROM message_source_time_sidecars
                           WHERE user_id = %s AND source_import_id = %s
                             AND message_id = (
                               SELECT message_id FROM messages
                               WHERE user_id = %s AND source_import_id = %s
                                 AND source_message_id = %s AND role = %s
                             )""",
                        (user_id, source_import_id, user_id, source_import_id,
                         locator.message_id, locator.role),
                    ).fetchall()
                    if record.source_time_status == "unknown":
                        if locator.source_time is not None or any(row[0] == "present" for row in sidecars):
                            raise RecordConflict("SYNTHETIC_INDEX_SOURCE_TIME_BINDING_MISMATCH")
                    elif (
                        locator.source_time is None
                        or not sidecars
                        or any(row[0] != "present" or row[1] != locator.source_time for row in sidecars)
                    ):
                        raise RecordConflict("SYNTHETIC_INDEX_SOURCE_TIME_BINDING_MISMATCH")

                    connection.execute(
                        """INSERT INTO v06_synthetic_index_import_bindings
                           (user_id, source_import_id, index_identity_id, corpus_record_id,
                            source_record_id, source_content_part_id, canonical_message_id,
                            canonical_content_part_id, binding_version)
                           VALUES (%s,%s,%s,%s,%s,%s,%s,%s,1) ON CONFLICT DO NOTHING""",
                        (user_id, source_import_id, identity, record.corpus_record_id,
                         locator.source_record_id, locator.content_part_id,
                         canonical_message_id, canonical_content_part_id),
                    )
                    stored_binding = connection.execute(
                        """SELECT source_record_id, source_content_part_id,
                                  canonical_message_id, canonical_content_part_id,
                                  binding_version
                           FROM v06_synthetic_index_import_bindings
                           WHERE user_id = %s AND source_import_id = %s
                             AND index_identity_id = %s AND corpus_record_id = %s""",
                        (user_id, source_import_id, identity, record.corpus_record_id),
                    ).fetchone()
                    if stored_binding != (
                        locator.source_record_id,
                        locator.content_part_id,
                        canonical_message_id,
                        canonical_content_part_id,
                        1,
                    ):
                        raise RecordConflict("SYNTHETIC_INDEX_IMPORT_BINDING_CONFLICT")
            return {
                "state": "stored",
                "active_index_identity_id": identity,
                "changed": bool(not same_active or new_tombstone_count or deleted_entry_count),
                "runnable": False,
                "preparation_status": "PREPARATION_ONLY",
                "entry_count": len(expected_entries),
                "deleted_entry_count": deleted_entry_count,
            }

    def get_v06_synthetic_index_snapshot(
        self, user_id: str, index_ref_id: str, *, source_import_id: str | None = None
    ) -> dict[str, Any] | None:
        """Read active index metadata and entries bound to one eligible import."""
        _require_user(user_id)
        if not isinstance(index_ref_id, str) or not index_ref_id:
            raise StorageValidationError("SYNTHETIC_INDEX_REF_REQUIRED")
        if source_import_id is not None:
            _record_id({"source_import_id": source_import_id}, "source_import_id")
        with self._transaction(user_id) as connection:
            generation = connection.execute(
                """SELECT index_identity_id, index_identity_sha256, manifest_sha256,
                          source_release_ref_id, corpus_manifest_sha256,
                          lineage_manifest_sha256, index_config_ref_id, index_config_sha256,
                          candidate_status, preparation_status, runnable
                   FROM v06_synthetic_index_generations
                   WHERE user_id = %s AND index_ref_id = %s AND active""",
                (user_id, index_ref_id),
            ).fetchone()
            if generation is None:
                return None
            rows = [] if source_import_id is None else connection.execute(
                """SELECT e.term_sha256, e.corpus_record_id, e.source_record_id,
                          e.conversation_group_id, e.message_id, e.content_part_id, e.role,
                          e.message_ordinal, e.start_offset, e.end_offset, e.source_text_sha256,
                          e.span_sha256, e.source_time, e.source_time_status
                   FROM v06_synthetic_index_entries e
                   JOIN v06_synthetic_index_import_bindings b
                     ON b.user_id = e.user_id AND b.index_identity_id = e.index_identity_id
                    AND b.corpus_record_id = e.corpus_record_id AND b.source_record_id = e.source_record_id
                    AND b.source_content_part_id = e.content_part_id
                    AND b.source_import_id = %s
                   JOIN source_imports i
                     ON i.user_id = b.user_id AND i.source_import_id = b.source_import_id
                   JOIN messages m
                     ON m.user_id = i.user_id AND m.source_import_id = i.source_import_id
                    AND m.message_id = b.canonical_message_id
                    AND m.source_message_id = e.message_id AND m.role = e.role
                    AND m.conversation_id = e.conversation_group_id
                   JOIN message_content_parts p
                     ON p.user_id = b.user_id AND p.message_id = b.canonical_message_id
                    AND p.content_part_id = b.canonical_content_part_id AND p.part_type = 'text'
                   WHERE e.user_id = %s AND e.index_identity_id = %s
                     AND i.status IN ('completed', 'completed_with_errors')
                     AND i.consent_status = 'verified'
                     AND i.retention_due_at > statement_timestamp()
                     AND NOT EXISTS (
                       SELECT 1 FROM v06_synthetic_index_source_tombstones t
                       WHERE t.user_id = e.user_id AND t.source_record_id = e.source_record_id
                     )
                   ORDER BY e.corpus_record_id""",
                (source_import_id, user_id, generation[0]),
            ).fetchall()
            return {
                "index_identity_id": generation[0],
                "index_identity_sha256": generation[1],
                "manifest_sha256": generation[2],
                "source_release_ref_id": generation[3],
                "corpus_manifest_sha256": generation[4],
                "lineage_manifest_sha256": generation[5],
                "index_config_ref_id": generation[6],
                "index_config_sha256": generation[7],
                "candidate_status": generation[8],
                "preparation_status": generation[9],
                "runnable": generation[10],
                "entries": [
                    {
                        "term_sha256": row[0],
                        "corpus_record_id": row[1],
                        "source_record_id": row[2],
                        "conversation_group_id": row[3],
                        "message_id": row[4],
                        "content_part_id": row[5],
                        "role": row[6],
                        "message_ordinal": row[7],
                        "start_offset": row[8],
                        "end_offset": row[9],
                        "source_text_sha256": row[10],
                        "span_sha256": row[11],
                        "source_time": row[12],
                        "source_time_status": row[13],
                    }
                    for row in rows
                ],
            }

    def lookup_v06_synthetic_index_exact_term(
        self,
        user_id: str,
        index_ref_id: str,
        exact_term: str,
        *,
        source_import_id: str | None = None,
    ) -> dict[str, Any]:
        """Return every active synthetic posting for one exact supplied subspan.

        The query is SHA-256 over the exact UTF-8 input bytes; no trimming,
        tokenization, case folding, language inference, filtering, ranking, or
        answer generation occurs. Results remain local diagnostic evidence.
        """
        _require_user(user_id)
        if not isinstance(index_ref_id, str) or not index_ref_id:
            raise StorageValidationError("SYNTHETIC_INDEX_REF_REQUIRED")
        if not isinstance(exact_term, str):
            raise StorageValidationError("SYNTHETIC_INDEX_EXACT_TERM_REQUIRED")
        if source_import_id is None:
            return {
                "lookup_status": "ABSTAIN",
                "abstention_reason": "SOURCE_IMPORT_BINDING_REQUIRED",
                "index_identity_id": None,
                "index_preparation_status": "PREPARATION_ONLY",
                "lookup_scope": "LOCAL_SYNTHETIC_BASELINE",
                "evaluation_status": "NOT_EVALUATED",
                "source_release_ref_id": None,
                "matches": [],
            }
        _record_id({"source_import_id": source_import_id}, "source_import_id")
        term_sha256 = hashlib.sha256(exact_term.encode("utf-8")).hexdigest()
        with self._transaction(user_id) as connection:
            generation = connection.execute(
                """SELECT index_identity_id, preparation_status,
                          source_release_ref_id, corpus_manifest_sha256,
                          lineage_manifest_sha256, manifest_sha256
                   FROM v06_synthetic_index_generations
                   WHERE user_id = %s AND index_ref_id = %s AND active
                     AND candidate_status = 'synthetic_conditional'
                     AND preparation_status = 'PREPARATION_ONLY'
                     AND runnable = false""",
                (user_id, index_ref_id),
            ).fetchone()
            if generation is None:
                return {
                    "lookup_status": "ABSTAIN",
                    "abstention_reason": "NO_ACTIVE_INDEX",
                    "index_identity_id": None,
                    "index_preparation_status": "PREPARATION_ONLY",
                    "lookup_scope": "LOCAL_SYNTHETIC_BASELINE",
                    "evaluation_status": "NOT_EVALUATED",
                    "source_release_ref_id": None,
                    "matches": [],
                }

            rows = connection.execute(
                """SELECT e.corpus_record_id, e.source_record_id,
                          e.conversation_group_id, e.message_id, e.content_part_id,
                          e.role, e.message_ordinal, e.start_offset, e.end_offset,
                          e.source_text_sha256, e.span_sha256,
                          e.source_time, e.source_time_status
                   FROM v06_synthetic_index_entries e
                   JOIN v06_synthetic_index_import_bindings b
                     ON b.user_id = e.user_id
                    AND b.index_identity_id = e.index_identity_id
                    AND b.corpus_record_id = e.corpus_record_id
                    AND b.source_import_id = %s
                    AND b.source_record_id = e.source_record_id
                    AND b.source_content_part_id = e.content_part_id
                   JOIN source_imports i
                     ON i.user_id = b.user_id AND i.source_import_id = b.source_import_id
                   JOIN messages m
                     ON m.user_id = i.user_id AND m.source_import_id = i.source_import_id
                    AND m.message_id = b.canonical_message_id
                    AND m.source_message_id = e.message_id AND m.role = e.role
                    AND m.conversation_id = e.conversation_group_id
                   JOIN message_content_parts p
                     ON p.user_id = b.user_id AND p.message_id = b.canonical_message_id
                    AND p.content_part_id = b.canonical_content_part_id AND p.part_type = 'text'
                   WHERE e.user_id = %s AND e.index_identity_id = %s
                     AND e.term_sha256 = %s
                     AND e.span_sha256 = %s
                     AND substring(p.payload ->> 'text' FROM e.start_offset + 1
                                   FOR e.end_offset - e.start_offset) = %s
                     AND i.status IN ('completed', 'completed_with_errors')
                     AND i.consent_status = 'verified'
                     AND i.retention_due_at > statement_timestamp()
                     AND NOT EXISTS (
                         SELECT 1 FROM v06_synthetic_index_source_tombstones t
                         WHERE t.user_id = e.user_id
                           AND t.source_record_id = e.source_record_id
                     )
                   ORDER BY e.source_record_id, e.conversation_group_id,
                            e.message_ordinal, e.start_offset, e.end_offset,
                            e.corpus_record_id""",
                (source_import_id, user_id, generation[0], term_sha256, term_sha256, exact_term),
            ).fetchall()
            matches = [
                {
                    "corpus_record_id": row[0],
                    "source_record_id": row[1],
                    "conversation_group_id": row[2],
                    "message_id": row[3],
                    "content_part_id": row[4],
                    "role": row[5],
                    "message_ordinal": row[6],
                    "start_offset": row[7],
                    "end_offset": row[8],
                    "source_text_sha256": row[9],
                    "span_sha256": row[10],
                    "source_time": row[11],
                    "source_time_status": row[12],
                }
                for row in rows
            ]
            return {
                "lookup_status": "EXACT_HIT" if matches else "ABSTAIN",
                "abstention_reason": None if matches else "NO_EXACT_HIT",
                "index_identity_id": generation[0],
                "index_preparation_status": generation[1],
                "lookup_scope": "LOCAL_SYNTHETIC_BASELINE",
                "evaluation_status": "NOT_EVALUATED",
                "source_release_ref_id": generation[2],
                "corpus_manifest_sha256": generation[3],
                "lineage_manifest_sha256": generation[4],
                "manifest_sha256": generation[5],
                "term_sha256": term_sha256,
                "matches": matches,
            }

    def lookup_v06_synthetic_index_lexical(
        self,
        user_id: str,
        index_ref_id: str,
        records: Sequence[Any],
        query: str,
        *,
        source_import_id: str | None = None,
        source_record_id: str | None = None,
        message_id: str | None = None,
        source_time: str | None = None,
    ) -> dict[str, Any]:
        """Run a bounded PostgreSQL full-text smoke over supplied synthetic records.

        Source text is supplied by the caller for this transaction only; it is
        not persisted. Each row must match the active relational index entry
        and the index's exact corpus manifest. The simple text-search config
        is a lexical smoke, not a language model or evaluation claim.
        """
        from eidos.retrieval.v06_corpus import CorpusRecord
        from eidos.retrieval.v06_corpus_manifest import (
            CorpusManifestError,
            build_synthetic_corpus_manifest,
        )

        _require_user(user_id)
        if not isinstance(index_ref_id, str) or not index_ref_id:
            raise StorageValidationError("SYNTHETIC_INDEX_REF_REQUIRED")
        if not isinstance(query, str):
            raise StorageValidationError("SYNTHETIC_LEXICAL_QUERY_REQUIRED")
        if source_import_id is None:
            return {
                "lookup_status": "ABSTAIN",
                "abstention_reason": "SOURCE_IMPORT_BINDING_REQUIRED",
                "index_identity_id": None,
                "index_preparation_status": "PREPARATION_ONLY",
                "lookup_scope": "LOCAL_SYNTHETIC_POSTGRES_BASELINE",
                "evaluation_status": "NOT_EVALUATED",
                "source_release_ref_id": None,
                "matches": [],
                "query_sha256": hashlib.sha256(query.encode("utf-8")).hexdigest(),
            }
        _record_id({"source_import_id": source_import_id}, "source_import_id")
        for value, code in (
            (source_record_id, "SYNTHETIC_SOURCE_FILTER_INVALID"),
            (message_id, "SYNTHETIC_MESSAGE_FILTER_INVALID"),
            (source_time, "SYNTHETIC_SOURCE_TIME_FILTER_INVALID"),
        ):
            if value is not None and (not isinstance(value, str) or not value):
                raise StorageValidationError(code)
        if (
            not isinstance(records, Sequence)
            or isinstance(records, (str, bytes, bytearray))
            or not records
            or any(not isinstance(record, CorpusRecord) for record in records)
        ):
            raise StorageValidationError("SYNTHETIC_INDEX_CORPUS_RECORDS_REQUIRED")
        try:
            corpus_manifest = build_synthetic_corpus_manifest(records)
        except CorpusManifestError:
            raise StorageValidationError("SYNTHETIC_INDEX_CORPUS_RECORDS_INVALID") from None
        with self._transaction(user_id) as connection:
            generation = connection.execute(
                """SELECT index_identity_id, preparation_status,
                          source_release_ref_id, corpus_manifest_sha256,
                          lineage_manifest_sha256, manifest_sha256, index_config_ref_id,
                          index_config_sha256
                   FROM v06_synthetic_index_generations
                   WHERE user_id = %s AND index_ref_id = %s AND active
                     AND candidate_status = 'synthetic_conditional'
                     AND preparation_status = 'PREPARATION_ONLY'
                     AND runnable = false""",
                (user_id, index_ref_id),
            ).fetchone()
            if generation is None:
                return {
                    "lookup_status": "ABSTAIN",
                    "abstention_reason": "NO_ACTIVE_INDEX",
                    "index_identity_id": None,
                    "index_preparation_status": "PREPARATION_ONLY",
                    "lookup_scope": "LOCAL_SYNTHETIC_POSTGRES_BASELINE",
                    "evaluation_status": "NOT_EVALUATED",
                    "source_release_ref_id": None,
                    "corpus_manifest_sha256": corpus_manifest.sha256,
                    "matches": [],
                    "query_sha256": hashlib.sha256(query.encode("utf-8")).hexdigest(),
                }
            if generation[3] != corpus_manifest.sha256:
                return {
                    "lookup_status": "ABSTAIN",
                    "abstention_reason": "SOURCE_BINDING_FAILED",
                    "index_identity_id": generation[0],
                    "index_preparation_status": generation[1],
                    "lookup_scope": "LOCAL_SYNTHETIC_POSTGRES_BASELINE",
                    "evaluation_status": "NOT_EVALUATED",
                    "source_release_ref_id": generation[2],
                    "corpus_manifest_sha256": generation[3],
                    "lineage_manifest_sha256": generation[4],
                    "manifest_sha256": generation[5],
                    "index_config_ref_id": generation[6],
                    "index_config_sha256": generation[7],
                    "matches": [],
                    "query_sha256": hashlib.sha256(query.encode("utf-8")).hexdigest(),
                }

            query_sha256 = hashlib.sha256(query.encode("utf-8")).hexdigest()
            term_count = connection.execute(
                "SELECT numnode(plainto_tsquery('simple', %s))", (query,)
            ).fetchone()[0]
            if term_count == 0:
                return {
                    "lookup_status": "ABSTAIN",
                    "abstention_reason": "UNSUPPORTED_QUERY",
                    "index_identity_id": generation[0],
                    "index_preparation_status": generation[1],
                    "lookup_scope": "LOCAL_SYNTHETIC_POSTGRES_BASELINE",
                    "evaluation_status": "NOT_EVALUATED",
                    "source_release_ref_id": generation[2],
                    "corpus_manifest_sha256": generation[3],
                    "lineage_manifest_sha256": generation[4],
                    "manifest_sha256": generation[5],
                    "index_config_ref_id": generation[6],
                    "index_config_sha256": generation[7],
                    "matches": [],
                    "query_sha256": query_sha256,
                }

            rows = []
            manifest_entries = {
                entry.corpus_record_id: entry for entry in corpus_manifest.entries
            }
            for record in records:
                manifest_entry = manifest_entries[record.corpus_record_id]
                locator = record.source_locator
                span = record.source_span
                rows.extend((
                    record.corpus_record_id,
                    locator.source_record_id,
                    locator.conversation_group_id,
                    locator.message_id,
                    locator.content_part_id,
                    locator.role,
                    locator.message_ordinal,
                    span.start_offset,
                    span.end_offset,
                    manifest_entry.source_text_sha256,
                    manifest_entry.source_span_sha256,
                    locator.source_time,
                    record.source_time_status,
                    record.text,
                ))
            values_sql = ", ".join(
                "(" + ", ".join(["%s"] * 14) + ")" for _ in records
            )
            rows_sql = f"""WITH supplied_records (
                    corpus_record_id, source_record_id, conversation_group_id,
                    message_id, content_part_id, role, message_ordinal,
                    start_offset, end_offset, source_text_sha256, span_sha256,
                    source_time, source_time_status, source_text
                ) AS (VALUES {values_sql})
                SELECT e.corpus_record_id, e.source_record_id,
                       e.conversation_group_id, e.message_id, e.content_part_id,
                       e.role, e.message_ordinal, e.start_offset, e.end_offset,
                       e.source_text_sha256, e.span_sha256, e.source_time,
                       e.source_time_status
                FROM supplied_records s
                JOIN v06_synthetic_index_entries e
                  ON e.user_id = %s
                 AND e.corpus_record_id = s.corpus_record_id
                 AND e.source_record_id = s.source_record_id
                 AND e.conversation_group_id = s.conversation_group_id
                 AND e.message_id = s.message_id
                 AND e.content_part_id = s.content_part_id
                 AND e.role = s.role
                 AND e.message_ordinal = s.message_ordinal
                 AND e.start_offset = s.start_offset
                 AND e.end_offset = s.end_offset
                 AND e.source_text_sha256 = s.source_text_sha256
                 AND e.span_sha256 = s.span_sha256
                 AND e.source_time IS NOT DISTINCT FROM s.source_time
                 AND e.source_time_status = s.source_time_status
                JOIN v06_synthetic_index_import_bindings b
                  ON b.user_id = e.user_id
                 AND b.index_identity_id = e.index_identity_id
                 AND b.corpus_record_id = e.corpus_record_id
                 AND b.source_record_id = e.source_record_id
                 AND b.source_content_part_id = e.content_part_id
                 AND b.source_import_id = %s
                JOIN source_imports i
                  ON i.user_id = b.user_id AND i.source_import_id = b.source_import_id
                JOIN messages m
                  ON m.user_id = i.user_id AND m.source_import_id = i.source_import_id
                    AND m.message_id = b.canonical_message_id
                    AND m.source_message_id = e.message_id AND m.role = e.role
                    AND m.conversation_id = e.conversation_group_id
                JOIN message_content_parts p
                  ON p.user_id = b.user_id AND p.message_id = b.canonical_message_id
                 AND p.content_part_id = b.canonical_content_part_id AND p.part_type = 'text'
                JOIN v06_synthetic_index_generations g
                  ON g.user_id = e.user_id
                 AND g.index_identity_id = e.index_identity_id
                 AND g.index_ref_id = %s
                 AND g.active
                 AND g.candidate_status = 'synthetic_conditional'
                 AND g.preparation_status = 'PREPARATION_ONLY'
                 AND g.runnable = false
                WHERE s.role = 'user'
                  AND i.status IN ('completed', 'completed_with_errors')
                  AND i.consent_status = 'verified'
                  AND i.retention_due_at > statement_timestamp()
                  AND p.payload ->> 'text' = s.source_text
                  AND to_tsvector(
                      'simple',
                      substring(s.source_text FROM s.start_offset + 1 FOR s.end_offset - s.start_offset)
                  ) @@ plainto_tsquery('simple', %s)
                  AND (%s::text IS NULL OR s.source_record_id = %s::text)
                  AND (%s::text IS NULL OR s.message_id = %s::text)
                  AND (%s::text IS NULL OR (s.source_time = %s::text AND s.source_time_status = 'provided'))
                  AND NOT EXISTS (
                      SELECT 1 FROM v06_synthetic_index_source_tombstones t
                      WHERE t.user_id = e.user_id
                        AND t.source_record_id = e.source_record_id
                  )
                ORDER BY e.source_record_id, e.conversation_group_id,
                         e.message_ordinal, e.start_offset, e.end_offset,
                         e.corpus_record_id"""
            params = [
                *rows,
                user_id,
                source_import_id,
                index_ref_id,
                query,
                source_record_id,
                source_record_id,
                message_id,
                message_id,
                source_time,
                source_time,
            ]
            result_rows = connection.execute(rows_sql, params).fetchall()
            matches = [
                {
                    "corpus_record_id": row[0],
                    "source_record_id": row[1],
                    "conversation_group_id": row[2],
                    "message_id": row[3],
                    "content_part_id": row[4],
                    "role": row[5],
                    "message_ordinal": row[6],
                    "start_offset": row[7],
                    "end_offset": row[8],
                    "source_text_sha256": row[9],
                    "span_sha256": row[10],
                    "source_time": row[11],
                    "source_time_status": row[12],
                }
                for row in result_rows
            ]
            return {
                "lookup_status": "LEXICAL_HIT" if matches else "ABSTAIN",
                "abstention_reason": None if matches else "NO_LEXICAL_HIT",
                "index_identity_id": generation[0],
                "index_preparation_status": generation[1],
                "lookup_scope": "LOCAL_SYNTHETIC_POSTGRES_BASELINE",
                "evaluation_status": "NOT_EVALUATED",
                "source_release_ref_id": generation[2],
                "corpus_manifest_sha256": generation[3],
                "lineage_manifest_sha256": generation[4],
                "manifest_sha256": generation[5],
                "index_config_ref_id": generation[6],
                "index_config_sha256": generation[7],
                "query_sha256": query_sha256,
                "matches": matches,
            }

    def get_moonphase_snapshot(self, user_id: str) -> dict[str, Any] | None:
        """Return the current versioned status and rebuildable evidence projection."""
        selection = self.get_import_selection(user_id)
        if selection is None:
            return None
        selected_ids = selection["selected_import_ids"]
        current_version = selection["selection_version"]
        with self._transaction(user_id) as connection:
            snapshot = connection.execute(
                """SELECT snapshot_version, selection_version, state
                   FROM tenant_aggregation_snapshots WHERE user_id = %s
                   ORDER BY snapshot_version DESC LIMIT 1""", (user_id,),
            ).fetchone()
            if snapshot is None and current_version == 0:
                return {"status": "completed", "selection_version": 0,
                        "snapshot_version": 0, "snapshot_selection_version": 0,
                        "selected_import_ids": [], "observations": [], "lineage": {
                            "selection_version": 0, "snapshot_version": 0,
                            "selected_source_import_ids": [], "included_source_import_ids": [],
                        }}
            if snapshot is None or snapshot[1] != current_version:
                return {"status": "updating", "selection_version": current_version,
                        "snapshot_version": snapshot[0] if snapshot else 0,
                        "snapshot_selection_version": snapshot[1] if snapshot else -1,
                        "selected_import_ids": selected_ids, "observations": []}
            if snapshot[2] != "completed":
                return {"status": snapshot[2], "selection_version": current_version,
                        "snapshot_version": snapshot[0], "snapshot_selection_version": snapshot[1],
                        "selected_import_ids": selected_ids, "observations": []}

        projection = self._project_current_moonphase(user_id, selected_ids, current_version, snapshot[0])
        latest_selection = self.get_import_selection(user_id)
        if (
            latest_selection is None
            or latest_selection["selection_version"] != current_version
            or latest_selection["selected_import_ids"] != selected_ids
        ):
            return {
                "status": "updating",
                "selection_version": latest_selection["selection_version"] if latest_selection else -1,
                "snapshot_version": snapshot[0],
                "snapshot_selection_version": snapshot[1],
                "selected_import_ids": latest_selection["selected_import_ids"] if latest_selection else [],
                "observations": [],
            }
        return {
            "status": "completed", "selection_version": current_version,
            "snapshot_version": snapshot[0], "snapshot_selection_version": snapshot[1],
            "selected_import_ids": selected_ids, "observations": projection["observations"],
            "lineage": projection["lineage"],
        }

    def claim_next_moonphase_snapshot(
        self, user_id: str, worker_id: str, *, lease_seconds: int = 60,
    ) -> dict[str, Any] | None:
        """Claim one due projection outbox item with a bounded lease and six total attempts."""
        _require_user(user_id)
        if not isinstance(worker_id, str) or not worker_id.strip() or len(worker_id) > 128:
            raise StorageValidationError("INVALID_WORKER_ID")
        if not isinstance(lease_seconds, int) or isinstance(lease_seconds, bool) or not 1 <= lease_seconds <= 3600:
            raise StorageValidationError("INVALID_LEASE_SECONDS")
        with self._transaction(user_id) as connection:
            exhausted = connection.execute(
                """UPDATE tenant_aggregation_outbox o SET delivered_at = clock_timestamp(),
                         lease_owner = NULL, lease_token = NULL, lease_expires_at = NULL
                   WHERE o.user_id = %s AND o.delivered_at IS NULL AND o.attempts >= 6
                     AND (o.lease_expires_at IS NULL OR o.lease_expires_at <= clock_timestamp())
                   RETURNING o.snapshot_version""", (user_id,),
            ).fetchall()
            if exhausted:
                with connection.cursor() as cursor:
                    cursor.executemany(
                        """UPDATE tenant_aggregation_snapshots SET state = 'failed'
                           WHERE user_id = %s AND snapshot_version = %s AND state = 'updating'""",
                        [(user_id, row[0]) for row in exhausted],
                    )
            row = connection.execute(
                """WITH candidate AS (
                       SELECT user_id, snapshot_version FROM tenant_aggregation_outbox
                       WHERE user_id = %s AND delivered_at IS NULL
                         AND attempts < 6 AND available_at <= clock_timestamp()
                         AND (lease_expires_at IS NULL OR lease_expires_at <= clock_timestamp())
                       ORDER BY available_at, snapshot_version
                       FOR UPDATE SKIP LOCKED LIMIT 1
                   )
                   UPDATE tenant_aggregation_outbox o
                      SET attempts = attempts + 1, lease_owner = %s, lease_token = eidos_uuid_v7(),
                          lease_expires_at = clock_timestamp() + (%s * interval '1 second')
                     FROM candidate c
                    WHERE o.user_id = c.user_id AND o.snapshot_version = c.snapshot_version
                   RETURNING o.snapshot_version, o.selection_version, o.lease_token, o.lease_expires_at""",
                (user_id, worker_id, lease_seconds),
            ).fetchone()
            if row is None:
                return None
            return {
                "snapshot_version": row[0], "selection_version": row[1],
                "lease_token": str(row[2]), "lease_expires_at": row[3],
            }

    def process_pending_moonphase_snapshot(
        self, user_id: str, snapshot_version: int, lease_token: str,
    ) -> dict[str, Any]:
        """Validate and complete one still-current, version-fenced projection outbox item."""
        _require_user(user_id)
        if not isinstance(snapshot_version, int) or isinstance(snapshot_version, bool) or snapshot_version < 1:
            raise StorageValidationError("INVALID_SNAPSHOT_VERSION")
        _internal_id(lease_token, "lease_token")
        with self._transaction(user_id) as connection:
            row = connection.execute(
                """SELECT s.selection_version, s.selected_import_ids, s.state,
                          selection_row.selection_version, o.lease_token, o.lease_expires_at, o.delivered_at
                   FROM tenant_aggregation_snapshots s
                   JOIN tenant_import_selections selection_row USING (user_id)
                   JOIN tenant_aggregation_outbox o USING (user_id, snapshot_version)
                   WHERE s.user_id = %s AND s.snapshot_version = %s FOR UPDATE OF s, selection_row, o""",
                (user_id, snapshot_version),
            ).fetchone()
            if row is None:
                raise RecordNotFound("MOONPHASE_SNAPSHOT_NOT_FOUND")
            selection_version, selected_ids, state, current_version, stored_token, lease_expires_at, delivered_at = row
            if delivered_at is not None or str(stored_token) != lease_token or lease_expires_at <= datetime.now(timezone.utc):
                raise RecordConflict("MOONPHASE_SNAPSHOT_LEASE_FENCED")
            if selection_version != current_version:
                connection.execute(
                    """UPDATE tenant_aggregation_outbox SET delivered_at = clock_timestamp(),
                         lease_owner = NULL, lease_token = NULL, lease_expires_at = NULL
                       WHERE user_id = %s AND snapshot_version = %s AND lease_token = %s""",
                    (user_id, snapshot_version, lease_token),
                )
                return {"status": "stale", "selection_version": current_version,
                        "snapshot_version": snapshot_version}
            if state != "updating":
                connection.execute(
                    """UPDATE tenant_aggregation_outbox SET delivered_at = clock_timestamp(),
                         lease_owner = NULL, lease_token = NULL, lease_expires_at = NULL
                       WHERE user_id = %s AND snapshot_version = %s AND lease_token = %s""",
                    (user_id, snapshot_version, lease_token),
                )
                return {"status": state, "selection_version": current_version,
                        "snapshot_version": snapshot_version}
            selected = [str(item) for item in selected_ids]

        try:
            self._project_current_moonphase(user_id, selected, selection_version, snapshot_version)
        except (RecordConflict, RecordNotFound):
            raise
        except (StorageValidationError, ValueError, TypeError) as error:
            with self._transaction(user_id) as connection:
                connection.execute(
                    """UPDATE tenant_aggregation_snapshots SET state = 'failed'
                       WHERE user_id = %s AND snapshot_version = %s AND state = 'updating'
                         AND selection_version = (SELECT selection_version FROM tenant_import_selections WHERE user_id = %s)""",
                    (user_id, snapshot_version, user_id),
                )
                connection.execute(
                    """UPDATE tenant_aggregation_outbox SET delivered_at = clock_timestamp(),
                         lease_owner = NULL, lease_token = NULL, lease_expires_at = NULL
                       WHERE user_id = %s AND snapshot_version = %s AND lease_token = %s
                         AND delivered_at IS NULL""",
                    (user_id, snapshot_version, lease_token),
                )
            raise StorageValidationError("MOONPHASE_PROJECTION_FAILED") from error

        with self._transaction(user_id) as connection:
            current = connection.execute(
                """SELECT selection_row.selection_version, s.selection_version, s.state,
                          o.lease_token, o.lease_expires_at, o.delivered_at
                   FROM tenant_import_selections selection_row
                   JOIN tenant_aggregation_snapshots s ON s.user_id = selection_row.user_id
                   JOIN tenant_aggregation_outbox o ON o.user_id = s.user_id AND o.snapshot_version = s.snapshot_version
                   WHERE selection_row.user_id = %s AND s.snapshot_version = %s
                   FOR UPDATE OF selection_row, s, o""", (user_id, snapshot_version),
            ).fetchone()
            if current is None or str(current[3]) != lease_token or current[4] <= datetime.now(timezone.utc) or current[5] is not None:
                raise RecordConflict("MOONPHASE_SNAPSHOT_LEASE_FENCED")
            if current[0] != selection_version or current[1] != selection_version:
                connection.execute(
                    """UPDATE tenant_aggregation_outbox SET delivered_at = clock_timestamp(),
                         lease_owner = NULL, lease_token = NULL, lease_expires_at = NULL
                       WHERE user_id = %s AND snapshot_version = %s AND lease_token = %s""",
                    (user_id, snapshot_version, lease_token),
                )
                return {"status": "stale", "selection_version": current[0] if current else -1,
                        "snapshot_version": snapshot_version}
            if current[2] == "updating":
                connection.execute(
                    """UPDATE tenant_aggregation_snapshots SET state = 'completed'
                       WHERE user_id = %s AND snapshot_version = %s AND state = 'updating'""",
                    (user_id, snapshot_version),
                )
                connection.execute(
                    """UPDATE tenant_aggregation_outbox SET delivered_at = clock_timestamp(),
                         lease_owner = NULL, lease_token = NULL, lease_expires_at = NULL
                       WHERE user_id = %s AND snapshot_version = %s AND lease_token = %s
                         AND delivered_at IS NULL""",
                    (user_id, snapshot_version, lease_token),
                )
            return {"status": "completed", "selection_version": selection_version,
                    "snapshot_version": snapshot_version}

    def _project_current_moonphase(
        self, user_id: str, selected_import_ids: Sequence[str], selection_version: int,
        snapshot_version: int,
    ) -> dict[str, Any]:
        from eidos.memory.multi_import import project_multi_import_moonphase

        bundles: list[dict[str, Any]] = []
        for source_import_id in selected_import_ids:
            with self._transaction(user_id) as connection:
                lifecycle = connection.execute(
                    """SELECT status, consent_status, retention_due_at FROM source_imports
                       WHERE user_id = %s AND source_import_id = %s
                         AND status NOT IN ('deletion_pending','deleted')
                         AND retention_due_at > clock_timestamp()""",
                    (user_id, source_import_id),
                ).fetchone()
            if lifecycle is None:
                continue
            rows = self.list_candidate_exploration_records_for_import(user_id, source_import_id)
            projected_records: list[dict[str, Any]] = []
            for row in rows:
                candidate = row["candidate"]
                for message in row["source_messages"]:
                    sidecars = self.list_source_time_sidecars(
                        user_id, source_import_id, message["message_id"]
                    )
                    source_time = next((item["parsed_instant"] for item in sidecars
                                        if item["status"] == "present" and item["parsed_instant"]), None)
                    spans = [span for span in row["evidence_spans"]
                             if span["message_id"] == message["message_id"]]
                    if not spans:
                        continue
                    projected_records.append({
                        "candidate": candidate,
                        "source_message": {
                            "message_id": message["message_id"],
                            "source_message_id": message.get("source_message_id"),
                            "source_import_id": source_import_id,
                            "user_id": user_id,
                            "role": message["role"],
                            "source_message_time": source_time,
                            "content_parts": message["content_parts"],
                        },
                        "evidence_spans": spans,
                        "ulm_mapping": None,
                    })
            bundles.append({
                "source_import": {
                    "source_import_id": source_import_id, "user_id": user_id,
                    "status": lifecycle[0], "consent_status": lifecycle[1],
                    "retention_due_at": lifecycle[2],
                },
                "records": projected_records,
            })
        return project_multi_import_moonphase(
            bundles, selected_import_ids, snapshot_at=datetime.now(timezone.utc).isoformat(),
            selection_version=selection_version, snapshot_version=snapshot_version,
        )


    @staticmethod
    def _lock_active_extraction_import(
        connection: psycopg.Connection[Any], user_id: str, extraction_run_id: str
    ) -> None:
        row = connection.execute(
            """SELECT i.source_import_id FROM source_imports i JOIN extraction_runs r
               USING (user_id, source_import_id)
               WHERE r.user_id=%s AND r.extraction_run_id=%s FOR UPDATE OF i""",
            (user_id, extraction_run_id),
        ).fetchone()
        if row is None or not CanonicalStorage._import_is_active_now(connection, user_id, str(row[0])):
            raise LeaseLost("EXTRACTION_RUN_LEASE_LOST")
