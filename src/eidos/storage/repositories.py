"""Tenant-scoped repositories for canonical EIDOS contract v1 records."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from contextlib import contextmanager
from copy import deepcopy
from typing import Any, Iterator
from uuid import UUID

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

    @contextmanager
    def _transaction(self) -> Iterator[psycopg.Connection[Any]]:
        with self._connect() as connection:
            with connection.transaction():
                yield connection

    def create_source_import(self, user_id: str, record: Mapping[str, Any]) -> dict[str, Any]:
        value = _owner_record(user_id, record)
        source_import_id = _record_id(value, "source_import_id")
        _record_id(value, "consent_record_id")
        with self._transaction() as connection:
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
                stored = self._get_source_import(connection, user_id, source_import_id)
                if stored is None:
                    raise RecordNotFound("SOURCE_IMPORT_NOT_FOUND")
                return stored

            duplicate_id = connection.execute(
                """
                SELECT source_import_id FROM source_imports
                WHERE user_id = %s AND source_content_hash = %s
                """,
                (user_id, value["source_content_hash"]),
            ).fetchone()
            if duplicate_id is not None:
                existing_id = _string_id(duplicate_id[0])
                stored = self._get_source_import(connection, user_id, existing_id)
                if stored is None:
                    raise RecordNotFound("SOURCE_IMPORT_NOT_FOUND")
                return stored

            stored = self._get_source_import(connection, user_id, source_import_id)
            if stored is None:
                raise RecordNotFound("SOURCE_IMPORT_NOT_FOUND")
            if stored != value:
                raise RecordConflict("SOURCE_IMPORT_ID_ALREADY_EXISTS")
            return stored

    def get_source_import(self, user_id: str, source_import_id: str) -> dict[str, Any] | None:
        _require_user(user_id)
        with self._transaction() as connection:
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

        with self._transaction() as connection:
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
            return self._get_message(connection, user_id, message_id)

    def list_messages(self, user_id: str, source_import_id: str) -> list[dict[str, Any]]:
        _require_user(user_id)
        with self._transaction() as connection:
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
        with self._transaction() as connection:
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

    def get_extraction_run(self, user_id: str, extraction_run_id: str) -> dict[str, Any] | None:
        _require_user(user_id)
        with self._transaction() as connection:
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
        with self._transaction() as connection:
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
            stored = self._get_observation_candidate(connection, user_id, candidate_id)
            if stored is None:
                raise RecordNotFound("OBSERVATION_CANDIDATE_NOT_FOUND")
            return stored

    def get_observation_candidate(
        self, user_id: str, observation_candidate_id: str
    ) -> dict[str, Any] | None:
        _require_user(user_id)
        with self._transaction() as connection:
            return self._get_observation_candidate(connection, user_id, observation_candidate_id)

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
        with self._transaction() as connection:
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
            stored = self._get_evidence_span(connection, user_id, evidence_id)
            if stored is None:
                raise RecordNotFound("EVIDENCE_SPAN_NOT_FOUND")
            return stored

    def get_evidence_span(self, user_id: str, evidence_span_id: str) -> dict[str, Any] | None:
        _require_user(user_id)
        with self._transaction() as connection:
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
        with self._transaction() as connection:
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

            existing = self._get_user_annotation(connection, user_id, annotation_id)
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
            stored = self._get_user_annotation(connection, user_id, annotation_id)
            if stored is None:
                raise RecordNotFound("USER_ANNOTATION_NOT_FOUND")
            return stored

    def get_user_annotation(
        self, user_id: str, user_annotation_id: str
    ) -> dict[str, Any] | None:
        _require_user(user_id)
        with self._transaction() as connection:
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
