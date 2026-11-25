from __future__ import annotations

import copy
from datetime import datetime
import hashlib
import json
import os
import threading
import unittest
from datetime import timedelta
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import time
from uuid import uuid4

import psycopg
from jsonschema import Draft202012Validator, FormatChecker
from psycopg.errors import CheckViolation, ForeignKeyViolation

from eidos.ingestion.synthetic import _message_digest
from eidos.storage import CanonicalStorage, LeaseLost, OwnershipError, RecordConflict, RetryPolicy, StorageValidationError
from eidos.storage.migrations import apply_migrations

ROOT = Path(__file__).resolve().parents[2]
SCHEMA_PATH = ROOT / "contracts/schemas/eidos-contracts-v1.schema.json"
FIXTURE_PATH = ROOT / "evals/fixtures/vertical-slice-synthetic-v1.json"
DATABASE_URL = os.environ.get("DATABASE_URL")


def load_records(user_id: str) -> dict:
    fixture = json.loads(FIXTURE_PATH.read_text(encoding="utf-8"))
    records = copy.deepcopy(fixture["expected_records"])
    records["source_import"]["user_id"] = user_id
    for entity in ("messages", "observation_candidates", "evidence_spans", "user_annotations"):
        for record in records[entity]:
            record["user_id"] = user_id
    records["extraction_run"]["user_id"] = user_id
    return records


@unittest.skipUnless(DATABASE_URL, "DATABASE_URL is not configured")
class PostgresStorageIntegrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        apply_migrations(DATABASE_URL)
        cls.schema = json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))
        cls.validator = Draft202012Validator(cls.schema, format_checker=FormatChecker())

    def setUp(self):
        self.user_id = f"storage-test-{uuid4()}"
        self.other_user_id = f"storage-other-{uuid4()}"
        self.records = load_records(self.user_id)
        self.storage = CanonicalStorage(DATABASE_URL)

    def test_database_uuid_v7_generator_uses_rfc_variant(self):
        with psycopg.connect(DATABASE_URL) as connection:
            ids = connection.execute(
                "SELECT eidos_uuid_v7() FROM generate_series(1, 32)"
            ).fetchall()
        for (generated_id,) in ids:
            parsed = UUID(str(generated_id))
            self.assertEqual(parsed.version, 7)
            self.assertEqual(parsed.variant, RFC_4122)

    def _wait_for_blocked_statement(self, query_prefix: str, timeout: float = 5.0) -> None:
        deadline = monotonic() + timeout
        while monotonic() < deadline:
            with psycopg.connect(DATABASE_URL) as connection:
                blocked = connection.execute(
                    """SELECT 1 FROM pg_stat_activity
                       WHERE datname = current_database() AND pid <> pg_backend_pid()
                         AND wait_event_type = 'Lock' AND query LIKE %s
                       LIMIT 1""",
                    (f"%{query_prefix}%",),
                ).fetchone()
            if blocked is not None:
                return
            sleep(0.01)
        self.fail(f"statement did not block on a database lock: {query_prefix}")

    def _insert_expired_import(self, record: dict, user_id: str) -> dict:
        # Synthetic-only fixture with a past database acceptance timestamp.
        expired_record = copy.deepcopy(record)
        expired_record["user_id"] = user_id
        with psycopg.connect(DATABASE_URL) as connection:
            with connection.transaction():
                connection.execute(
                    """INSERT INTO tenant_lifecycle_controls (user_id) VALUES (%s)
                       ON CONFLICT DO NOTHING""", (user_id,),
                )
                connection.execute(
                    """INSERT INTO source_imports (
                    user_id, source_import_id, source_type, source_content_hash,
                    consent_record_id, consent_version, consent_scope_ids, consent_status,
                    status, observed_at, recorded_at, source_locator, parser_name,
                    parser_version, failure_code, failure_code_present, schema_version, accepted_at
                ) VALUES (
                    %s, %s, %s, %s, %s, %s, %s::jsonb, %s,
                    %s, %s, %s, %s, %s, %s, %s, %s, %s,
                    transaction_timestamp() - interval '2 years'
                )""",
                (
                    user_id,
                    expired_record["source_import_id"],
                    expired_record["source_type"],
                    expired_record["source_content_hash"],
                    expired_record["consent_record_id"],
                    expired_record["consent_version"],
                    json.dumps(expired_record["consent_scope_ids"]),
                    expired_record["consent_status"],
                    expired_record["status"],
                    expired_record["observed_at"],
                    expired_record["recorded_at"],
                    expired_record["source_locator"],
                    expired_record["parser_name"],
                    expired_record["parser_version"],
                    expired_record.get("failure_code"),
                    "failure_code" in expired_record,
                    expired_record["schema_version"],
                ),
                )
        return expired_record

    def _age_import_for_read_fence_test(self, user_id: str, source_import_id: str) -> None:
        # Create descendants while active, then age only this synthetic fixture.
        # Any failure rolls back both the timestamp change and trigger state.
        with psycopg.connect(DATABASE_URL) as connection:
            with connection.transaction():
                connection.execute(
                    "ALTER TABLE source_imports DISABLE TRIGGER source_import_lifecycle_guard"
                )
                connection.execute(
                    """UPDATE source_imports
                       SET accepted_at = transaction_timestamp() - interval '2 years'
                       WHERE user_id = %s AND source_import_id = %s""",
                    (user_id, source_import_id),
                )
                connection.execute(
                    "ALTER TABLE source_imports ENABLE TRIGGER source_import_lifecycle_guard"
                )

    def tearDown(self):
        with psycopg.connect(DATABASE_URL) as connection:
            with connection.transaction():
                for table in (
                    "user_annotation_evidence_spans",
                    "user_annotations",
                    "evidence_spans",
                    "observation_candidates",
                    "extraction_run_leases",
                    "extraction_run_inputs",
                    "extraction_runs",
                    "message_content_parts",
                    "messages",
                    "source_imports",
                ):
                    connection.execute(f"DELETE FROM {table} WHERE user_id = %s", (self.user_id,))

    def test_all_contract_entities_round_trip_and_validate(self):
        records = self.records
        source_import = records["source_import"]
        self.assertEqual(self.storage.create_source_import(self.user_id, source_import), source_import)
        self.assertEqual(self.storage.get_source_import(self.user_id, source_import["source_import_id"]), source_import)

        stored_messages = [self.storage.create_message(self.user_id, record) for record in records["messages"]]
        self.assertEqual(stored_messages, records["messages"])
        self.assertEqual(self.storage.list_messages(self.user_id, source_import["source_import_id"]), records["messages"])

        stored_run, created = self.storage.create_or_get_extraction_run(self.user_id, records["extraction_run"])
        self.assertTrue(created)
        self.assertEqual(stored_run, records["extraction_run"])
        self.assertEqual(self.storage.get_extraction_run(self.user_id, stored_run["extraction_run_id"]), stored_run)

        stored_candidates = [
            self.storage.create_observation_candidate(self.user_id, record)
            for record in records["observation_candidates"]
        ]
        self.assertEqual(stored_candidates, records["observation_candidates"])

        stored_evidence = [
            self.storage.create_evidence_span(self.user_id, record)
            for record in records["evidence_spans"]
        ]
        expected_evidence = [
            {key: value for key, value in record.items() if key != "attribution"}
            for record in records["evidence_spans"]
        ]
        self.assertEqual(stored_evidence, expected_evidence)

        stored_annotations = [
            self.storage.append_user_annotation(self.user_id, record)
            for record in records["user_annotations"]
        ]
        self.assertEqual(stored_annotations, records["user_annotations"])

        entity_records = [source_import, *stored_messages, stored_run, *stored_candidates, *stored_evidence, *stored_annotations]
        for record in entity_records:
            self.validator.validate(record)

    def test_standalone_evidence_write_recomputes_forged_direct_labels(self):
        records = self.records
        self.storage.create_source_import(self.user_id, records["source_import"])
        messages = [self.storage.create_message(self.user_id, item) for item in records["messages"]]
        self.storage.create_or_get_extraction_run(self.user_id, records["extraction_run"])
        candidate = copy.deepcopy(records["observation_candidates"][0])
        candidate["candidate_status"] = "evidence_validated"
        candidate["displayable"] = True
        self.storage.create_observation_candidate(self.user_id, candidate)
        span = copy.deepcopy(records["evidence_spans"][0])
        source_text = messages[0]["content_parts"][0]["text"]
        span["attribution"] = {
            "start_offset": 0,
            "end_offset": len(source_text),
            "role": "user",
            "kind": "user_authored",
            "adoption": "explicit",
            "adoption_scope": "surrounding_user_span",
        }
        span.update({
            "validation_status": "valid",
            "attribution_status": "direct_evidence",
            "attribution_reason": "USER_AUTHORED_SPAN",
            "label_verification": "verified",
        })

        stored = self.storage.create_evidence_span(self.user_id, span)
        read_candidate = self.storage.get_observation_candidate(
            self.user_id, candidate["observation_candidate_id"]
        )

        self.assertEqual(stored["attribution_status"], "uncertain")
        self.assertEqual(stored["attribution_reason"], "UNVERIFIED_ATTRIBUTION_LABELS")
        self.assertEqual(stored["label_verification"], "unverified")
        self.assertEqual(stored["validation_status"], "invalid")
        self.assertEqual(read_candidate["candidate_status"], "quarantined")

    def test_optional_source_import_failure_code_presence_round_trips(self):
        source_import = copy.deepcopy(self.records["source_import"])
        source_import.pop("failure_code")
        self.assertEqual(self.storage.create_source_import(self.user_id, source_import), source_import)
        self.assertEqual(
            self.storage.get_source_import(self.user_id, source_import["source_import_id"]),
            source_import,
        )

    def test_identical_file_new_intents_create_independent_imports(self):
        original = self.records["source_import"]
        stored = self.storage.create_source_import(
            self.user_id, original, route="/v1/imports", idempotency_key="synthetic-request-1"
        )
        original_lifecycle = self.storage.get_import_lifecycle(self.user_id, stored["source_import_id"])
        self.assertIsNotNone(original_lifecycle)
        self.assertGreater(original_lifecycle["retention_due_at"], original_lifecycle["accepted_at"])
        with psycopg.connect(DATABASE_URL) as connection:
            exact_deadline = connection.execute(
                """SELECT retention_due_at =
                          (((accepted_at AT TIME ZONE 'UTC') + interval '1 year') AT TIME ZONE 'UTC')
                   FROM source_imports WHERE user_id = %s AND source_import_id = %s""",
                (self.user_id, stored["source_import_id"]),
            ).fetchone()[0]
        self.assertTrue(exact_deadline)

        duplicate = copy.deepcopy(original)
        duplicate["source_import_id"] = "0196f456-789a-7123-8123-456789abc009"
        duplicate["recorded_at"] = "2026-02-01T10:00:00Z"
        duplicate["source_locator"] = "synthetic://reuploaded-file"
        second = self.storage.create_source_import(self.user_id, duplicate)
        self.assertNotEqual(second["source_import_id"], stored["source_import_id"])
        self.assertEqual(second["source_content_hash"], stored["source_content_hash"])

        with ThreadPoolExecutor(max_workers=2) as executor:
            duplicate_results = list(
                executor.map(
                    lambda _: self.storage.create_source_import(
                        self.user_id,
                        duplicate,
                        route="/v1/imports",
                        idempotency_key="synthetic-concurrent-replay",
                    ),
                    range(2),
                )
            )
        self.assertEqual(len({result["source_import_id"] for result in duplicate_results}), 2)

        other_tenant_record = copy.deepcopy(original)
        other_tenant_record["source_import_id"] = "0196f456-789a-7123-8123-456789abc010"
        other_tenant_record["user_id"] = self.other_user_id
        other_tenant_import = self.storage.create_source_import(
            self.other_user_id,
            other_tenant_record,
            route="/v1/imports",
            idempotency_key="synthetic-request-1",
        )
        self.assertEqual(other_tenant_import["source_content_hash"], stored["source_content_hash"])
        self.assertNotEqual(other_tenant_import["source_import_id"], stored["source_import_id"])

        with self.assertRaises(RecordConflict):
            self.storage.create_source_import(
                self.user_id,
                original | {"source_content_hash": "sha256:raw-v1:" + "b" * 64},
            )

    def test_import_idempotency_and_retention_clock(self):
        original = self.records["source_import"]
        accepted = self.storage.create_source_import(
            self.user_id, original, idempotency_key="request-1"
        )
        retry = copy.deepcopy(original)
        retry["source_import_id"] = "0196f456-789a-7123-8123-456789abc012"
        retry["source_locator"] = "synthetic://same-request-retry"
        replayed = self.storage.create_source_import(
            self.user_id, retry, idempotency_key="request-1"
        )
        self.assertEqual(replayed, accepted)

        retention = self.storage.get_source_import_retention(
            self.user_id, accepted["source_import_id"]
        )
        self.assertIsNotNone(retention)
        self.assertEqual(
            retention["retention_due_at"],
            retention["accepted_at"].replace(year=retention["accepted_at"].year + 1),
        )

        changed = copy.deepcopy(retry)
        changed["consent_version"] = "different-consent-version"
        with self.assertRaisesRegex(RecordConflict, "IDEMPOTENCY_KEY_REUSED_WITH_DIFFERENT_REQUEST"):
            self.storage.create_source_import(
                self.user_id, changed, idempotency_key="request-1"
            )

        with self.assertRaises(psycopg.errors.RaiseException):
            with psycopg.connect(DATABASE_URL) as connection:
                connection.execute(
                    "UPDATE source_imports SET accepted_at = accepted_at + INTERVAL '1 day' WHERE user_id = %s AND source_import_id = %s",
                    (self.user_id, accepted["source_import_id"]),
                )

    def test_rls_is_enabled_and_forced_for_all_tenant_tables(self):
        expected_tables = {
            "source_imports",
            "source_import_idempotency",
            "source_import_deletion_requests",
            "messages",
            "message_content_parts",
            "extraction_runs",
            "extraction_run_inputs",
            "extraction_run_leases",
            "observation_candidates",
            "evidence_spans",
            "user_annotations",
            "user_annotation_evidence_spans",
        }
        with psycopg.connect(DATABASE_URL) as connection:
            rows = connection.execute(
                "SELECT relname, relrowsecurity, relforcerowsecurity FROM pg_class WHERE relname = ANY(%s)",
                (list(expected_tables),),
            ).fetchall()
        self.assertEqual({name for name, _, _ in rows}, expected_tables)
        self.assertTrue(all(enabled and forced for _, enabled, forced in rows))

    def test_concurrent_import_request_retries_resolve_to_one_import(self):
        first = copy.deepcopy(self.records["source_import"])
        second = copy.deepcopy(first)
        second["source_import_id"] = "0196f456-789a-7123-8123-456789abc013"
        requests = (first, second)
        with ThreadPoolExecutor(max_workers=2) as executor:
            results = list(
                executor.map(
                    lambda record: self.storage.create_source_import(
                        self.user_id, record, idempotency_key="concurrent-import"
                    ),
                    requests,
                )
            )
        self.assertEqual(results[0], results[1])

    def test_every_read_is_scoped_to_authenticated_user(self):
        records = self.records
        self.storage.create_source_import(self.user_id, records["source_import"])
        for message in records["messages"]:
            self.storage.create_message(self.user_id, message)
        run, _ = self.storage.create_or_get_extraction_run(self.user_id, records["extraction_run"])
        for candidate in records["observation_candidates"]:
            self.storage.create_observation_candidate(self.user_id, candidate)
        for evidence in records["evidence_spans"]:
            self.storage.create_evidence_span(self.user_id, evidence)
        for annotation in records["user_annotations"]:
            self.storage.append_user_annotation(self.user_id, annotation)

        self.assertIsNone(self.storage.get_source_import(self.other_user_id, records["source_import"]["source_import_id"]))
        self.assertIsNone(self.storage.get_message(self.other_user_id, records["messages"][0]["message_id"]))
        self.assertEqual(self.storage.list_messages(self.other_user_id, records["source_import"]["source_import_id"]), [])
        self.assertIsNone(self.storage.get_extraction_run(self.other_user_id, run["extraction_run_id"]))
        self.assertIsNone(
            self.storage.get_observation_candidate(
                self.other_user_id, records["observation_candidates"][0]["observation_candidate_id"]
            )
        )
        self.assertIsNone(self.storage.get_evidence_span(self.other_user_id, records["evidence_spans"][0]["evidence_span_id"]))
        self.assertIsNone(
            self.storage.get_user_annotation(self.other_user_id, records["user_annotations"][0]["user_annotation_id"])
        )

    def test_cross_tenant_row_links_hit_fence_or_composite_foreign_key(self):
        records = self.records
        self.storage.create_source_import(self.user_id, records["source_import"])
        wrong_tenant_message = copy.deepcopy(records["messages"][0])
        wrong_tenant_message["user_id"] = self.other_user_id
        wrong_tenant_message["message_id"] = "0196f456-789a-7123-8123-456789abc001"
        with self.assertRaisesRegex(CheckViolation, "IMPORT_NOT_ACTIVE"):
            self.storage.create_message(self.other_user_id, wrong_tenant_message)

        for message in records["messages"]:
            self.storage.create_message(self.user_id, message)
        run, _ = self.storage.create_or_get_extraction_run(self.user_id, records["extraction_run"])
        other_source_import = copy.deepcopy(records["source_import"])
        other_source_import["user_id"] = self.other_user_id
        other_source_import["source_import_id"] = "0196f456-789a-7123-8123-456789abc010"
        self.storage.create_source_import(self.other_user_id, other_source_import)
        other_message = copy.deepcopy(records["messages"][0])
        other_message["user_id"] = self.other_user_id
        other_message["source_import_id"] = other_source_import["source_import_id"]
        other_message["message_id"] = "0196f456-789a-7123-8123-456789abc011"
        self.storage.create_message(self.other_user_id, other_message)

        # The active-import trigger passes for this tenant/import. The child tuple
        # then fails specifically on the composite message ownership foreign key.
        with self.assertRaises(ForeignKeyViolation):
            with psycopg.connect(DATABASE_URL) as connection:
                connection.execute(
                    """
                    INSERT INTO extraction_run_inputs (
                        user_id, extraction_run_id, source_import_id, message_id, ordinal
                    ) VALUES (%s, %s, %s, %s, 99)
                    """,
                    (
                        self.user_id,
                        run["extraction_run_id"],
                        records["source_import"]["source_import_id"],
                        other_message["message_id"],
                    ),
                )

    def test_deletion_pending_hides_import_and_fences_child_and_derived_writes(self):
        records = self.records
        source_import = self.storage.create_source_import(self.user_id, records["source_import"])
        for message in records["messages"]:
            self.storage.create_message(self.user_id, message)
        run, _ = self.storage.create_or_get_extraction_run(self.user_id, records["extraction_run"])
        for candidate in records["observation_candidates"]:
            self.storage.create_observation_candidate(self.user_id, candidate)
        for evidence in records["evidence_spans"]:
            self.storage.create_evidence_span(self.user_id, evidence)
        for annotation in records["user_annotations"]:
            self.storage.append_user_annotation(self.user_id, annotation)

        self.storage.request_import_deletion(self.user_id, source_import["source_import_id"])
        self.assertEqual(
            self.storage.get_import_lifecycle(self.user_id, source_import["source_import_id"])["status"],
            "deletion_pending",
        )
        self.assertIsNone(self.storage.get_source_import(self.user_id, source_import["source_import_id"]))
        self.assertEqual(self.storage.list_messages(self.user_id, source_import["source_import_id"]), [])
        self.assertIsNone(self.storage.get_message(self.user_id, records["messages"][0]["message_id"]))
        self.assertIsNone(self.storage.get_extraction_run(self.user_id, run["extraction_run_id"]))
        self.assertIsNone(
            self.storage.get_observation_candidate(
                self.user_id, records["observation_candidates"][0]["observation_candidate_id"]
            )
        )
        self.assertIsNone(
            self.storage.get_evidence_span(self.user_id, records["evidence_spans"][0]["evidence_span_id"])
        )
        self.assertIsNone(
            self.storage.get_user_annotation(
                self.user_id, records["user_annotations"][0]["user_annotation_id"]
            )
        )

        new_message = copy.deepcopy(records["messages"][0])
        new_message["message_id"] = "0196f456-789a-7123-8123-456789abc099"
        new_message["sequence"] = 99
        new_message["source_record_locator"]["record_index"] = 99
        with self.assertRaisesRegex(CheckViolation, "IMPORT_NOT_ACTIVE"):
            self.storage.create_message(self.user_id, new_message)

        worker_run = copy.deepcopy(records["extraction_run"])
        worker_run["extraction_run_id"] = "0196f456-789a-7123-8123-456789abc098"
        worker_run["extractor_version"] = "0.2.1"
        worker_run["idempotency_key"]["extractor_version"] = "0.2.1"
        with self.assertRaisesRegex(CheckViolation, "IMPORT_NOT_ACTIVE"):
            self.storage.create_or_get_extraction_run(self.user_id, worker_run)

    def test_concurrent_worker_waiting_on_import_lock_is_fenced_after_deletion(self):
        import_being_deleted = self.storage.create_source_import(self.user_id, self.records["source_import"])
        worker_message = copy.deepcopy(self.records["messages"][0])
        worker_message["message_id"] = "0196f456-789a-7123-8123-456789abc097"
        worker_message["sequence"] = 97
        worker_message["source_record_locator"]["record_index"] = 97
        deletion_done = threading.Event()

        def delete_import():
            self.storage.request_import_deletion(self.user_id, import_being_deleted["source_import_id"])
            deletion_done.set()

        def create_worker_message():
            return self.storage.create_message(self.user_id, worker_message)

        with ThreadPoolExecutor(max_workers=2) as executor:
            with psycopg.connect(DATABASE_URL) as lock_connection:
                with lock_connection.transaction():
                    lock_connection.execute(
                        """SELECT 1 FROM source_imports
                           WHERE user_id = %s AND source_import_id = %s FOR UPDATE""",
                        (self.user_id, import_being_deleted["source_import_id"]),
                    )
                    deletion_future = executor.submit(delete_import)
                    self._wait_for_blocked_statement("UPDATE source_imports SET status = 'deletion_pending'")
                    worker_future = executor.submit(create_worker_message)
                    sleep(0.05)
            deletion_future.result(timeout=5)
            with self.assertRaisesRegex(CheckViolation, "IMPORT_NOT_ACTIVE"):
                worker_future.result(timeout=5)
        self.assertTrue(deletion_done.is_set())

    def test_expired_import_is_fenced_before_retention_worker_runs(self):
        records = self.records
        source_import = self._insert_expired_import(records["source_import"], self.user_id)
        lifecycle = self.storage.get_import_lifecycle(self.user_id, source_import["source_import_id"])
        self.assertEqual(lifecycle["status"], "completed")
        with psycopg.connect(DATABASE_URL) as connection:
            due = connection.execute(
                """SELECT retention_due_at <= transaction_timestamp()
                   FROM source_imports WHERE user_id = %s AND source_import_id = %s""",
                (self.user_id, source_import["source_import_id"]),
            ).fetchone()[0]
        self.assertTrue(due)
        self.assertIsNone(self.storage.get_source_import(self.user_id, source_import["source_import_id"]))
        self.assertEqual(self.storage.list_messages(self.user_id, source_import["source_import_id"]), [])

        new_message = copy.deepcopy(records["messages"][0])
        new_message["message_id"] = "0196f456-789a-7123-8123-456789abc096"
        new_message["sequence"] = 96
        new_message["source_record_locator"]["record_index"] = 96
        with self.assertRaisesRegex(CheckViolation, "IMPORT_NOT_ACTIVE"):
            self.storage.create_message(self.user_id, new_message)

    def test_child_insert_waiting_on_import_lock_is_fenced_after_retention_deadline(self):
        source_import = self.storage.create_source_import(self.user_id, self.records["source_import"])
        source_import_id = source_import["source_import_id"]
        with psycopg.connect(DATABASE_URL) as setup_connection:
            with setup_connection.transaction():
                setup_connection.execute(
                    "ALTER TABLE source_imports DISABLE TRIGGER source_import_lifecycle_guard"
                )
                setup_connection.execute(
                    """UPDATE source_imports
                       SET accepted_at = clock_timestamp() - interval '1 year' + interval '4 seconds'
                       WHERE user_id = %s AND source_import_id = %s""",
                    (self.user_id, source_import_id),
                )
                setup_connection.execute(
                    "ALTER TABLE source_imports ENABLE TRIGGER source_import_lifecycle_guard"
                )
                due_at = setup_connection.execute(
                    "SELECT retention_due_at FROM source_imports WHERE user_id = %s AND source_import_id = %s",
                    (self.user_id, source_import_id),
                ).fetchone()[0]

        message = copy.deepcopy(self.records["messages"][0])
        message["message_id"] = "0196f456-789a-7123-8123-456789abc095"
        message["sequence"] = 95
        message["source_record_locator"]["record_index"] = 95
        with ThreadPoolExecutor(max_workers=2) as executor:
            with psycopg.connect(DATABASE_URL) as lock_connection:
                with lock_connection.transaction():
                    lock_connection.execute(
                        "SELECT 1 FROM tenant_lifecycle_controls WHERE user_id=%s FOR UPDATE",
                        (self.user_id,),
                    )
                    insert_future = executor.submit(self.storage.create_message, self.user_id, message)
                    self._wait_for_blocked_statement("SELECT lifecycle_epoch")
                    job_future = executor.submit(
                        self.storage.enqueue_conversation_job,
                        self.user_id, source_import_id,
                        conversation_id="synthetic-retention-race",
                        job_type="ingest_conversation", job_version="synthetic-v1",
                        idempotency_key="retention-race-job",
                    )
                    self._wait_for_blocked_statement("SELECT lifecycle_epoch")
                    while True:
                        expired = lock_connection.execute(
                            "SELECT clock_timestamp() >= %s", (due_at,)
                        ).fetchone()[0]
                        if expired:
                            break
                        sleep(0.01)
            with self.assertRaisesRegex(CheckViolation, "IMPORT_NOT_ACTIVE"):
                insert_future.result(timeout=5)
            with self.assertRaisesRegex(RecordNotFound, "ACTIVE_SOURCE_IMPORT_NOT_FOUND"):
                job_future.result(timeout=5)

    def test_expired_import_descendant_reads_are_fenced_before_retention_worker_runs(self):
        records = self.records
        source_import = self.storage.create_source_import(self.user_id, records["source_import"])
        for message in records["messages"]:
            self.storage.create_message(self.user_id, message)
        run, _ = self.storage.create_or_get_extraction_run(self.user_id, records["extraction_run"])
        for candidate in records["observation_candidates"]:
            self.storage.create_observation_candidate(self.user_id, candidate)
        for evidence in records["evidence_spans"]:
            self.storage.create_evidence_span(self.user_id, evidence)
        for annotation in records["user_annotations"]:
            self.storage.append_user_annotation(self.user_id, annotation)

        self._age_import_for_read_fence_test(self.user_id, source_import["source_import_id"])
        self.assertIsNone(self.storage.get_source_import(self.user_id, source_import["source_import_id"]))
        self.assertEqual(self.storage.list_messages(self.user_id, source_import["source_import_id"]), [])
        self.assertIsNone(self.storage.get_message(self.user_id, records["messages"][0]["message_id"]))
        self.assertIsNone(self.storage.get_extraction_run(self.user_id, run["extraction_run_id"]))
        self.assertIsNone(
            self.storage.get_observation_candidate(
                self.user_id, records["observation_candidates"][0]["observation_candidate_id"]
            )
        )
        self.assertIsNone(
            self.storage.get_evidence_span(self.user_id, records["evidence_spans"][0]["evidence_span_id"])
        )
        self.assertIsNone(
            self.storage.get_user_annotation(
                self.user_id, records["user_annotations"][0]["user_annotation_id"]
            )
        )

    def test_retention_worker_marks_only_due_imports_for_the_requested_tenant(self):
        expired = self._insert_expired_import(self.records["source_import"], self.user_id)

        active = copy.deepcopy(self.records["source_import"])
        active["source_import_id"] = "0196f456-789a-7123-8123-456789abc095"
        active_import = self.storage.create_source_import(self.user_id, active)

        other_expired = copy.deepcopy(self.records["source_import"])
        other_expired["user_id"] = self.other_user_id
        other_expired["source_import_id"] = "0196f456-789a-7123-8123-456789abc094"
        other_import = self._insert_expired_import(other_expired, self.other_user_id)

        self.assertEqual(self.storage.mark_expired_imports_pending(self.user_id), 1)
        self.assertEqual(
            self.storage.get_import_lifecycle(self.user_id, expired["source_import_id"])["deletion_reason"],
            "retention_expired",
        )
        self.assertEqual(
            self.storage.get_import_lifecycle(self.user_id, active_import["source_import_id"])["status"],
            active_import["status"],
        )
        self.assertEqual(
            self.storage.get_import_lifecycle(self.other_user_id, other_import["source_import_id"])["status"],
            other_import["status"],
        )

    def test_tenant_deletion_fence_is_idempotent_fail_closed_and_purges_only_after_proofs(self):
        accepted = self._accept_import(
            import_id="0196f456-789a-7123-8123-456789abc097",
            request_key="tenant-delete-source-key",
        )
        queued_event = self.storage.claim_next_outbox_event(self.user_id, "active-worker")
        self.assertEqual(queued_event["event_type"], "conversation_job_queued")
        source_import = self.storage.get_source_import(self.user_id, accepted["source_import_id"])
        self.assertIsNotNone(source_import)
        terminal = self._insert_expired_import(
            self.records["source_import"] | {
                "source_import_id": "0196f456-789a-7123-8123-456789abc105"
            }, self.user_id,
        )
        with psycopg.connect(DATABASE_URL) as connection:
            connection.execute("SELECT set_config('eidos.tenant_id', %s, false)", (self.user_id,))
            connection.execute(
                """INSERT INTO import_deletion_steps (user_id, source_import_id, step_name)
                   SELECT %s, %s, step_name FROM unnest(ARRAY[
                       'postgres_rows','live_index_cache','object_versions','provider_copies','backups'
                   ]::text[]) AS step_name
                   ON CONFLICT DO NOTHING""",
                (self.user_id, terminal["source_import_id"]),
            )
            connection.execute(
                """UPDATE import_deletion_steps SET state='verified',
                          evidence_ref='synthetic-evidence-' || step_name,
                          result_code='PURGE_CONFIRMED'
                   WHERE user_id=%s AND source_import_id=%s""",
                (self.user_id, terminal["source_import_id"]),
            )
            connection.execute(
                "UPDATE source_imports SET status='deletion_pending' WHERE user_id=%s AND source_import_id=%s",
                (self.user_id, terminal["source_import_id"]),
            )
            connection.execute(
                "UPDATE source_imports SET status='deleted' WHERE user_id=%s AND source_import_id=%s",
                (self.user_id, terminal["source_import_id"]),
            )
        digest = hashlib.sha256(b"synthetic-delete-request").hexdigest()
        operation = self.storage.begin_tenant_deletion(
            self.user_id, idempotency_key="delete-key-a", request_digest=digest
        )
        replay = self.storage.begin_tenant_deletion(
            self.user_id, idempotency_key="delete-key-a", request_digest=digest
        )
        self.assertEqual(operation, replay)
        # Supplying a PostgreSQL proof first cannot bypass outstanding external
        # store proofs or purge tenant rows prematurely.
        self.assertFalse(self.storage.complete_tenant_deletion_store(
            self.user_id, "postgres_rows", evidence_ref="evidence:postgres_rows:early-proof",
            result_code="PURGED",
        ))
        self.assertIsNotNone(self.storage.get_tenant_deletion(self.user_id))
        self.assertIsNone(self.storage.get_source_import(self.user_id, accepted["source_import_id"]))
        with psycopg.connect(DATABASE_URL) as connection:
            connection.execute("SELECT set_config('eidos.tenant_id', %s, false)", (self.user_id,))
            self.assertEqual(connection.execute(
                "SELECT count(*) FROM source_imports WHERE user_id=%s", (self.user_id,)
            ).fetchone()[0], 2)
        with psycopg.connect(DATABASE_URL) as connection:
            connection.execute("SELECT set_config('eidos.tenant_id', %s, false)", (self.user_id,))
            self.assertEqual(connection.execute(
                "SELECT status FROM source_imports WHERE user_id=%s AND source_import_id=%s",
                (self.user_id, terminal["source_import_id"]),
            ).fetchone()[0], "deleted")
        self.assertEqual(operation, self.storage.begin_tenant_deletion(
            self.user_id, idempotency_key="delete-key-b", request_digest=hashlib.sha256(b"other").hexdigest()
        ))
        with self.assertRaisesRegex(RecordConflict, "IDEMPOTENCY_KEY_REUSED_WITH_DIFFERENT_REQUEST"):
            self.storage.begin_tenant_deletion(
                self.user_id, idempotency_key="delete-key-a", request_digest=hashlib.sha256(b"changed").hexdigest()
            )
        self.assertIsNone(self.storage.get_import_status(self.user_id, accepted["source_import_id"]))
        self.assertIsNone(self.storage.get_source_import(self.user_id, accepted["source_import_id"]))
        self.assertIsNone(self.storage.get_import_acceptance_receipt(self.user_id, accepted["source_import_id"]))
        self.assertIsNone(self.storage.get_message(self.user_id, self.records["messages"][0]["message_id"]))
        self.assertEqual(self.storage.list_messages(self.user_id, accepted["source_import_id"]), [])
        self.assertIsNone(self.storage.get_extraction_run(self.user_id, self.records["extraction_run"]["extraction_run_id"]))
        self.assertIsNone(self.storage.get_observation_candidate(self.user_id, self.records["observation_candidates"][0]["observation_candidate_id"]))
        self.assertIsNone(self.storage.get_evidence_span(self.user_id, self.records["evidence_spans"][0]["evidence_span_id"]))
        self.assertIsNone(self.storage.get_user_annotation(self.user_id, self.records["user_annotations"][0]["user_annotation_id"]))
        with self.assertRaisesRegex(RecordConflict, "TENANT_DATA_DISABLED"):
            self.storage.claim_next_job(self.user_id, "disabled-tenant-worker")
        deletion_event = self.storage.claim_next_outbox_event(self.user_id, "disabled-tenant-worker")
        self.assertEqual(deletion_event["event_type"], "deletion_requested")
        self.storage.mark_outbox_delivered(
            self.user_id, deletion_event["event_id"], deletion_event["lease_token"]
        )
        with self.assertRaisesRegex(RecordConflict, "TENANT_DATA_DISABLED"):
            self.storage.mark_outbox_delivered(
                self.user_id, queued_event["event_id"], queued_event["lease_token"]
            )
        message = copy.deepcopy(self.records["messages"][0])
        with self.assertRaisesRegex(RecordConflict, "TENANT_DATA_DISABLED"):
            self.storage.create_message(self.user_id, message)
        with self.assertRaisesRegex(RecordConflict, "TENANT_DATA_DISABLED"):
            self._accept_import(
                import_id="0196f456-789a-7123-8123-456789abc099",
                request_key="tenant-delete-blocked-acceptance",
            )

        with self.assertRaisesRegex(StorageValidationError, "INVALID_TENANT_DELETE_PROOF"):
            self.storage.complete_tenant_deletion_store(
                self.user_id, "live_index_cache", evidence_ref="https://example.invalid/private-file",
                result_code="PURGED",
            )
        with self.assertRaisesRegex(StorageValidationError, "INVALID_TENANT_DELETE_PROOF"):
            self.storage.complete_tenant_deletion_store(
                self.user_id, "live_index_cache", evidence_ref="evidence:live_index_cache:ok",
                result_code="provider error: raw text",
            )
        for store in ("live_index_cache", "object_versions", "provider_copies"):
            self.assertFalse(self.storage.complete_tenant_deletion_store(
                self.user_id, store, evidence_ref=f"evidence:{store}:synthetic-proof", result_code="PURGED"
            ))
        self.assertTrue(self.storage.complete_tenant_deletion_store(
            self.user_id, "backups", evidence_ref="evidence:backups:synthetic-proof", result_code="PURGED"
        ))
        self.assertIsNone(self.storage.get_tenant_deletion(self.user_id))
        consent_args = {
            "consent_record_id": "0196f456-789a-7123-8123-456789abc100",
            "consent_version": "synthetic-consent-v2",
            "consent_scope_ids": ["synthetic_fixture_processing"],
            "idempotency_key": "reactivate-key-a",
            "request_digest": hashlib.sha256(b"synthetic-reactivation").hexdigest(),
            "authenticated": True,
        }
        activated = self.storage.reactivate_tenant(self.user_id, **consent_args)
        self.assertEqual(activated, {"state": "active", "lifecycle_epoch": 2, "replayed": False})

        with self.assertRaisesRegex(RecordNotFound, "TENANT_DELETE_NOT_PENDING"):
            self.storage.complete_tenant_deletion_store(
                self.user_id, "backups", evidence_ref="evidence:backups:late-retry", result_code="PURGED"
            )
        self.assertIsNone(self.storage.get_tenant_deletion(self.user_id))
        self.assertIsNone(self.storage.get_import_status(self.user_id, accepted["source_import_id"]))
        with psycopg.connect(DATABASE_URL) as connection:
            state = connection.execute(
                """SELECT lifecycle_epoch, data_disabled, deletion_operation_id,
                          deletion_key_digest, deletion_request_digest, reactivation_key_digest,
                          reactivation_consent_id FROM tenant_lifecycle_controls
                   WHERE user_id=%s""", (self.user_id,),
            ).fetchone()
            self.assertEqual((state[0], state[1], state[2], state[3], state[4], state[6]),
                         (2, False, None, None, None, UUID(consent_args["consent_record_id"])))
            self.assertIsNotNone(state[5])
            self.assertEqual(connection.execute(
                "SELECT count(*) FROM source_imports WHERE user_id=%s", (self.user_id,)
            ).fetchone()[0], 0)
            self.assertEqual(connection.execute(
                "SELECT count(*) FROM tenant_deletion_store_proofs WHERE user_id=%s", (self.user_id,)
            ).fetchone()[0], 0)
        with self.assertRaisesRegex(RecordNotFound, "TENANT_DELETE_NOT_PENDING"):
            self.storage.complete_tenant_deletion_store(
                self.user_id, "backups", evidence_ref="evidence:backups:late-retry", result_code="PURGED"
            )
        with psycopg.connect(DATABASE_URL) as connection:
            self.assertEqual(connection.execute(
                "SELECT count(*) FROM tenant_deletion_store_proofs WHERE user_id=%s", (self.user_id,)
            ).fetchone()[0], 0)
        activated = self.storage.reactivate_tenant(self.user_id, **consent_args)
        self.assertEqual(activated, {"state": "active", "lifecycle_epoch": 2, "replayed": True})
        self.assertEqual(self.storage.reactivate_tenant(self.user_id, **consent_args),
                         {"state": "active", "lifecycle_epoch": 2, "replayed": True})
        with self.assertRaisesRegex(RecordConflict, "IDEMPOTENCY_KEY_REUSED_WITH_DIFFERENT_REQUEST"):
            self.storage.reactivate_tenant(self.user_id, **(consent_args | {
                "request_digest": hashlib.sha256(b"changed-reactivation").hexdigest()
            }))
        self.assertEqual(self.storage.reactivate_tenant(self.user_id, **(consent_args | {
            "idempotency_key": "reactivate-key-b",
            "consent_record_id": "0196f456-789a-7123-8123-456789abc101",
        })), {"state": "active", "lifecycle_epoch": 2, "replayed": False})
        next_epoch_record = copy.deepcopy(self.records["source_import"])
        next_epoch_record["source_import_id"] = "0196f456-789a-7123-8123-456789abc096"
        self.assertEqual(
            self.storage.create_source_import(self.user_id, next_epoch_record)["source_import_id"],
            next_epoch_record["source_import_id"],
        )
        with psycopg.connect(DATABASE_URL) as connection:
            consent_state = connection.execute(
                """SELECT reactivation_key_digest, reactivation_consent_id,
                          reactivation_consent_version, reactivation_consent_scopes
                   FROM tenant_lifecycle_controls WHERE user_id=%s""", (self.user_id,),
            ).fetchone()
        self.assertEqual(consent_state[1:], (
            UUID(consent_args["consent_record_id"]), consent_args["consent_version"], consent_args["consent_scope_ids"]
        ))
        self.assertIsNotNone(consent_state[0])
        # A new deletion fence clears the minimal prior reactivation proof.
        self.storage.begin_tenant_deletion(
            self.user_id, idempotency_key="delete-next-epoch",
            request_digest=hashlib.sha256(b"delete-next-epoch").hexdigest(),
        )
        with psycopg.connect(DATABASE_URL) as connection:
            self.assertEqual(connection.execute(
                "SELECT reactivation_key_digest, reactivation_consent_id FROM tenant_lifecycle_controls WHERE user_id=%s",
                (self.user_id,),
            ).fetchone(), (None, None))

    def test_tenant_fence_serializes_acceptance_without_lock_inversion(self):
        records = self.records
        import_record = copy.deepcopy(records["source_import"])
        import_record["source_import_id"] = "0196f456-789a-7123-8123-456789abc098"
        accepted = self._accept_import(
            import_id="0196f456-789a-7123-8123-456789abc098",
            request_key="race-accept",
        )
        messages = []
        for original in records["messages"]:
            message = copy.deepcopy(original)
            message["source_import_id"] = import_record["source_import_id"]
            messages.append(message)
            self.storage.create_message(self.user_id, message)
        run = copy.deepcopy(records["extraction_run"])
        run["source_import_id"] = accepted["source_import_id"]
        run["idempotency_key"]["source_import_id"] = accepted["source_import_id"]
        self.storage.create_or_get_extraction_run(self.user_id, run)
        candidate = copy.deepcopy(records["observation_candidates"][0])
        candidate["source_import_id"] = accepted["source_import_id"]
        candidate["extraction_run_id"] = run["extraction_run_id"]
        self.storage.create_observation_candidate(self.user_id, candidate)
        evidence = copy.deepcopy(records["evidence_spans"][0])
        evidence["source_import_id"] = accepted["source_import_id"]
        self.storage.create_evidence_span(self.user_id, evidence)

        with ThreadPoolExecutor(max_workers=2) as executor:
            with psycopg.connect(DATABASE_URL) as lock_connection:
                with lock_connection.transaction():
                    lock_connection.execute(
                        "SELECT 1 FROM tenant_lifecycle_controls WHERE user_id=%s FOR UPDATE", (self.user_id,)
                    )
                    deletion_future = executor.submit(
                        self.storage.begin_tenant_deletion,
                        self.user_id,
                        idempotency_key="race-delete",
                        request_digest=hashlib.sha256(b"race").hexdigest(),
                    )
                    self._wait_for_blocked_statement("SELECT lifecycle_epoch")
                    read_future = executor.submit(
                        self.storage.get_evidence_span,
                        self.user_id,
                        evidence["evidence_span_id"],
                    )
                    self._wait_for_blocked_statement("SELECT lifecycle_epoch")
            control = deletion_future.result(timeout=5)
            read_result = read_future.result(timeout=5)
        self.assertEqual(control["state"], "pending")
        self.assertIsNone(read_result)
        self.assertIsNone(self.storage.get_import_status(self.user_id, accepted["source_import_id"]))
        self.assertIsNone(self.storage.get_message(self.user_id, records["messages"][0]["message_id"]))
        self.assertIsNone(self.storage.get_observation_candidate(self.user_id, candidate["observation_candidate_id"]))
        self.assertIsNone(self.storage.get_user_annotation(self.user_id, records["user_annotations"][0]["user_annotation_id"]))
        self.assertEqual(control, self.storage.begin_tenant_deletion(
            self.user_id, idempotency_key="join-delete", request_digest=hashlib.sha256(b"join").hexdigest()
        ))
        with self.assertRaisesRegex(RecordConflict, "TENANT_DATA_DISABLED"):
            self._accept_import(
                import_id="0196f456-789a-7123-8123-456789abc099",
                request_key="race-accept-after-fence",
            )

    def test_consent_revocation_fences_only_imports_referencing_that_consent(self):
        first = self.storage.create_source_import(self.user_id, self.records["source_import"])
        second_record = copy.deepcopy(self.records["source_import"])
        second_record["source_import_id"] = "0196f456-789a-7123-8123-456789abc093"
        second = self.storage.create_source_import(self.user_id, second_record)
        unrelated_record = copy.deepcopy(self.records["source_import"])
        unrelated_record["source_import_id"] = "0196f456-789a-7123-8123-456789abc092"
        unrelated_record["consent_record_id"] = "0196f456-789a-7123-8123-456789abc091"
        unrelated = self.storage.create_source_import(self.user_id, unrelated_record)

        revoked_count = self.storage.revoke_import_consent(self.user_id, first["consent_record_id"])
        self.assertEqual(revoked_count, 2)
        for import_record in (first, second):
            lifecycle = self.storage.get_import_lifecycle(self.user_id, import_record["source_import_id"])
            self.assertEqual(lifecycle["status"], "deletion_pending")
            self.assertEqual(lifecycle["deletion_reason"], "consent_revoked")
            self.assertIsNone(self.storage.get_source_import(self.user_id, import_record["source_import_id"]))
        self.assertIsNotNone(self.storage.get_source_import(self.user_id, unrelated["source_import_id"]))

    def test_deletion_pending_can_be_marked_deleted_and_deleted_is_terminal(self):
        source_import = self.storage.create_source_import(self.user_id, self.records["source_import"])
        self.storage.request_import_deletion(self.user_id, source_import["source_import_id"])
        with self.assertRaisesRegex(RecordConflict, "DELETION_EVIDENCE_INCOMPLETE"):
            self.storage.finalize_import_deletion(self.user_id, source_import["source_import_id"])
        self.assertEqual(len(self.storage.get_deletion_manifest(self.user_id, source_import["source_import_id"])), 5)
        for step in self.storage.get_deletion_manifest(self.user_id, source_import["source_import_id"]):
            self.storage.record_deletion_step(
                self.user_id, source_import["source_import_id"], step["step_name"],
                state="verified", evidence_ref="synthetic-evidence://" + step["step_name"],
                result_code="PURGE_CONFIRMED",
            )
        self.storage.finalize_import_deletion(self.user_id, source_import["source_import_id"])
        with psycopg.connect(DATABASE_URL) as connection:
            with self.assertRaisesRegex(CheckViolation, "IMPORT_LIFECYCLE_TERMINAL"):
                connection.execute(
                    """UPDATE source_imports SET status = 'created'
                       WHERE user_id = %s AND source_import_id = %s""",
                    (self.user_id, source_import["source_import_id"]),
                )
        self.assertEqual(
            self.storage.get_import_lifecycle(self.user_id, source_import["source_import_id"])["status"],
            "deleted",
        )

    def test_tenant_pending_per_import_worker_can_finish_only_with_all_proofs(self):
        source_import = self.storage.create_source_import(self.user_id, self.records["source_import"])
        self.storage.request_import_deletion(self.user_id, source_import["source_import_id"])
        steps = self.storage.get_deletion_manifest(self.user_id, source_import["source_import_id"])
        self.storage.begin_tenant_deletion(
            self.user_id,
            idempotency_key="tenant-with-import-worker",
            request_digest=hashlib.sha256(b"tenant-with-import-worker").hexdigest(),
        )
        with psycopg.connect(DATABASE_URL) as connection:
            connection.execute(
                "SELECT set_config('eidos.tenant_id', %s, false)", (self.user_id,)
            )
            connection.execute(
                """INSERT INTO import_deletion_steps (user_id, source_import_id, step_name)
                   VALUES (%s,%s,'postgres_rows') ON CONFLICT DO NOTHING""",
                (self.user_id, source_import["source_import_id"]),
            )
        with self.assertRaisesRegex(CheckViolation, "DELETION_EVIDENCE_INCOMPLETE"):
            with psycopg.connect(DATABASE_URL) as connection:
                connection.execute(
                    "UPDATE source_imports SET status='deleted' WHERE user_id=%s AND source_import_id=%s",
                    (self.user_id, source_import["source_import_id"]),
                )
        self.assertEqual(self.storage.get_deletion_manifest(self.user_id, source_import["source_import_id"]), [])
        for step in steps:
            self.storage.record_deletion_step(
                self.user_id, source_import["source_import_id"], step["step_name"], state="verified",
                evidence_ref="synthetic-evidence-" + step["step_name"], result_code="PURGE_CONFIRMED",
            )
        self.storage.finalize_import_deletion(self.user_id, source_import["source_import_id"])
        with psycopg.connect(DATABASE_URL) as connection:
            state = connection.execute(
                "SELECT status FROM source_imports WHERE user_id=%s AND source_import_id=%s",
                (self.user_id, source_import["source_import_id"]),
            ).fetchone()[0]
        self.assertEqual(state, "deleted")

    def test_tenant_delete_preserves_terminal_import_and_seeds_all_pending_steps(self):
        active = self.storage.create_source_import(self.user_id, self.records["source_import"])
        terminal_record = copy.deepcopy(self.records["source_import"])
        terminal_record["source_import_id"] = "0196f456-789a-7123-8123-456789abc106"
        terminal = self.storage.create_source_import(self.user_id, terminal_record)
        self.storage.request_import_deletion(self.user_id, terminal["source_import_id"])
        for step in self.storage.get_deletion_manifest(self.user_id, terminal["source_import_id"]):
            self.storage.record_deletion_step(
                self.user_id, terminal["source_import_id"], step["step_name"], state="verified",
                evidence_ref="synthetic-evidence-" + step["step_name"], result_code="PURGE_CONFIRMED",
            )
        self.storage.finalize_import_deletion(self.user_id, terminal["source_import_id"])
        self.storage.begin_tenant_deletion(
            self.user_id, idempotency_key="mixed-tenant-delete",
            request_digest=hashlib.sha256(b"mixed-tenant-delete").hexdigest(),
        )
        with psycopg.connect(DATABASE_URL) as connection:
            connection.execute("SELECT set_config('eidos.tenant_id', %s, false)", (self.user_id,))
            statuses = dict(connection.execute(
                "SELECT source_import_id::text,status FROM source_imports WHERE user_id=%s", (self.user_id,)
            ).fetchall())
            self.assertEqual(statuses[active["source_import_id"]], "deletion_pending")
            self.assertEqual(statuses[terminal["source_import_id"]], "deleted")
            self.assertEqual(connection.execute(
                "SELECT count(*) FROM import_deletion_steps WHERE user_id=%s AND source_import_id=%s",
                (self.user_id, active["source_import_id"]),
            ).fetchone()[0], 5)
        for store in ("live_index_cache", "object_versions", "provider_copies"):
            self.assertFalse(self.storage.complete_tenant_deletion_store(
                self.user_id, store, evidence_ref=f"evidence:{store}:mixed-proof", result_code="PURGED"
            ))
        self.assertTrue(self.storage.complete_tenant_deletion_store(
            self.user_id, "backups", evidence_ref="evidence:backups:mixed-proof", result_code="PURGED"
        ))
        with psycopg.connect(DATABASE_URL) as connection:
            self.assertEqual(connection.execute(
                "SELECT count(*) FROM source_imports WHERE user_id=%s", (self.user_id,)
            ).fetchone()[0], 0)

    def test_tenant_delete_migration_backfill_fences_mixed_existing_rows(self):
        active = self.storage.create_source_import(self.user_id, self.records["source_import"])
        terminal_record = copy.deepcopy(self.records["source_import"])
        terminal_record["source_import_id"] = "0196f456-789a-7123-8123-456789abc107"
        terminal = self.storage.create_source_import(self.user_id, terminal_record)
        self.storage.request_import_deletion(self.user_id, terminal["source_import_id"])
        with psycopg.connect(DATABASE_URL) as connection:
            connection.execute("SELECT set_config('eidos.tenant_id', %s, false)", (self.user_id,))
            connection.execute("SELECT set_config('eidos.tenant_delete_transition','on',true)")
            connection.execute("UPDATE import_deletion_steps SET state='verified',evidence_ref='synthetic-evidence',"
                               "result_code='PURGE_CONFIRMED' WHERE user_id=%s AND source_import_id=%s",
                               (self.user_id, terminal["source_import_id"]))
            connection.execute("DROP TRIGGER source_imports_tenant_fence ON source_imports")
            connection.execute("DROP TRIGGER source_import_lifecycle_guard ON source_imports")
            connection.execute("DROP TRIGGER source_import_deletion_manifest ON source_imports")
            connection.execute("DROP TRIGGER source_import_terminal_status_guard ON source_imports")
            connection.execute("UPDATE source_imports SET status='deleted' WHERE user_id=%s AND source_import_id=%s",
                               (self.user_id, terminal["source_import_id"]))
            connection.execute("DROP TRIGGER tenant_delete_fence_guard ON tenant_lifecycle_controls")
            connection.execute("DELETE FROM tenant_deletion_store_proofs WHERE user_id=%s", (self.user_id,))
            connection.execute("DELETE FROM tenant_lifecycle_controls WHERE user_id=%s", (self.user_id,))
            connection.execute("INSERT INTO tenant_lifecycle_controls(user_id) VALUES (%s)", (self.user_id,))
            connection.execute("UPDATE tenant_lifecycle_controls SET data_disabled=true,deletion_state='pending',"
                               "deletion_operation_id=eidos_uuid_v7(),deletion_key_digest=repeat('0',64),"
                               "deletion_request_digest=repeat('0',64) WHERE user_id=%s", (self.user_id,))
            connection.execute("UPDATE source_imports SET status='failed' WHERE user_id=%s AND source_import_id=%s",
                               (self.user_id, active["source_import_id"]))
            connection.execute("SELECT set_config('eidos.tenant_delete_transition','on',true)")
            connection.execute("""UPDATE source_imports i SET status='deletion_pending'
                FROM tenant_lifecycle_controls c WHERE c.user_id=i.user_id AND c.deletion_state='pending'
                  AND i.status NOT IN ('deletion_pending','deleted')""")
            connection.execute("INSERT INTO tenant_deletion_store_proofs(user_id,store_name) "
                               "SELECT %s,name FROM unnest(ARRAY['postgres_rows','live_index_cache',"
                               "'object_versions','provider_copies','backups']) name", (self.user_id,))
            connection.execute("INSERT INTO import_deletion_steps(user_id,source_import_id,step_name) "
                               "SELECT i.user_id,i.source_import_id,s.name FROM source_imports i "
                               "JOIN tenant_lifecycle_controls c USING(user_id) CROSS JOIN "
                               "unnest(ARRAY['postgres_rows','live_index_cache','object_versions',"
                               "'provider_copies','backups']) s(name) WHERE c.deletion_state='pending' "
                               "AND i.status='deletion_pending' ON CONFLICT DO NOTHING")
            connection.execute("CREATE TRIGGER source_imports_tenant_fence BEFORE INSERT OR UPDATE ON source_imports "
                               "FOR EACH ROW EXECUTE FUNCTION eidos_require_tenant_active_write()")
            connection.execute("CREATE TRIGGER source_import_lifecycle_guard BEFORE UPDATE ON source_imports "
                               "FOR EACH ROW EXECUTE FUNCTION eidos_guard_import_lifecycle()")
            connection.execute("CREATE TRIGGER source_import_terminal_status_guard BEFORE UPDATE ON source_imports "
                               "FOR EACH ROW EXECUTE FUNCTION eidos_guard_import_terminal_status()")
            connection.execute("CREATE TRIGGER source_import_deletion_manifest AFTER UPDATE OF status ON source_imports "
                               "FOR EACH ROW EXECUTE FUNCTION eidos_seed_deletion_steps()")
            connection.execute("CREATE TRIGGER tenant_delete_fence_guard BEFORE UPDATE ON tenant_lifecycle_controls "
                               "FOR EACH ROW EXECUTE FUNCTION eidos_guard_tenant_delete_fence()")
            self.assertEqual(connection.execute("SELECT status FROM source_imports WHERE user_id=%s "
                                                "AND source_import_id=%s", (self.user_id, active["source_import_id"])
                                                ).fetchone()[0], "deletion_pending")
            self.assertEqual(connection.execute("SELECT count(*) FROM import_deletion_steps WHERE user_id=%s "
                                                "AND source_import_id=%s", (self.user_id, active["source_import_id"])
                                                ).fetchone()[0], 5)
            self.assertEqual(connection.execute("SELECT status FROM source_imports WHERE user_id=%s "
                                                "AND source_import_id=%s", (self.user_id, terminal["source_import_id"])
                                                ).fetchone()[0], "deleted")

    def test_jobs_outbox_retry_fencing_and_atomic_idempotency(self):
        source_import = self.storage.create_source_import(self.user_id, self.records["source_import"])
        import_id = source_import["source_import_id"]
        kwargs = dict(
            conversation_id="chat_thread_alpha",
            job_type="extract",
            job_version="v1",
            idempotency_key="extract-v1",
        )
        first = self.storage.enqueue_conversation_job(self.user_id, import_id, **kwargs)
        second = self.storage.enqueue_conversation_job(self.user_id, import_id, **kwargs)
        self.assertEqual(first["job_id"], second["job_id"])
        self.assertEqual(UUID(first["job_id"]).version, 7)
        self.assertEqual(UUID(first["job_id"]).variant, RFC_4122)
        event = self.storage.claim_next_outbox_event(self.user_id, "synthetic-worker")
        self.assertEqual(event["event_type"], "conversation_job_queued")
        self.assertEqual(UUID(event["event_id"]).version, 7)
        self.assertEqual(UUID(event["event_id"]).variant, RFC_4122)
        self.assertEqual(UUID(event["lease_token"]).version, 4)
        self.storage.mark_outbox_delivered(self.user_id, event["event_id"], event["lease_token"])
        claim = self.storage.claim_next_job(self.user_id, "synthetic-worker")
        self.assertEqual(claim["job_id"], first["job_id"])
        self.assertEqual(claim["conversation_id"], "chat_thread_alpha")
        self.storage.renew_job_lease(self.user_id, claim["job_id"], claim["lease_token"])
        self.assertEqual(
            self.storage.finish_job(self.user_id, claim["job_id"], claim["lease_token"],
                                    outcome="transient_failure", error_code="SYNTHETIC_TIMEOUT"),
            "retryable_failed",
        )

    def test_deletion_outbox_cancels_queued_job(self):
        source_import = self.storage.create_source_import(self.user_id, self.records["source_import"])
        import_id = source_import["source_import_id"]
        self.storage.enqueue_conversation_job(
            self.user_id, import_id, conversation_id=None, job_type="extract",
            job_version="v1", idempotency_key="extract-v1",
        )
        self.storage.request_import_deletion(self.user_id, import_id)
        self.assertEqual(len(self.storage.get_deletion_manifest(self.user_id, import_id)), 5)
        event = self.storage.claim_next_outbox_event(self.user_id, "synthetic-worker")
        self.assertEqual(event["event_type"], "deletion_requested")
        self.assertEqual(UUID(event["event_id"]).version, 7)
        self.assertEqual(UUID(event["event_id"]).variant, RFC_4122)
        self.assertIsNone(self.storage.claim_next_job(self.user_id, "synthetic-worker"))

    def test_deletion_fences_claimed_conversation_job_and_outbox_lease(self):
        """Verify DB/worker guards; this cannot recall a payload already held by a relay."""
        accepted = self._accept_import(
            import_id="0196f456-789a-7123-8123-456789abc087",
            request_key="deletion-after-outbox-claim",
            job_key="deletion-after-outbox-claim",
        )
        ingest_job = self.storage.claim_next_job(self.user_id, "synthetic-delete-worker")
        ingest_event = self.storage.claim_next_outbox_event(self.user_id, "synthetic-delete-worker")
        self.assertEqual(ingest_event["job_id"], ingest_job["job_id"])
        self.storage.mark_outbox_delivered(
            self.user_id, ingest_event["event_id"], ingest_event["lease_token"]
        )

        conversation_id = "synthetic-delete-race"
        conversation_job_id = self.storage.fanout_import_job(
            self.user_id,
            ingest_job["job_id"],
            ingest_job["lease_token"],
            [{
                "conversation_id": conversation_id,
                "job_type": "ingest_conversation",
                "job_version": "synthetic-v1",
                "idempotency_key": "conversation:synthetic-delete-race",
            }],
        )[0]
        conversation_job = self.storage.claim_next_job(self.user_id, "synthetic-delete-worker")
        self.assertEqual(conversation_job["job_id"], conversation_job_id)
        queued_event = self.storage.claim_next_outbox_event(self.user_id, "synthetic-delete-worker")
        self.assertEqual(queued_event["event_type"], "conversation_job_queued")
        self.assertEqual(queued_event["job_id"], conversation_job_id)

        self.storage.request_import_deletion(self.user_id, accepted["source_import_id"])

        with self.assertRaisesRegex(RecordConflict, "JOB_DISPATCH_FENCED"):
            self.storage.validate_job_dispatch(
                self.user_id, conversation_job_id, conversation_job["lease_token"]
            )
        with self.assertRaisesRegex(RecordConflict, "OUTBOX_LEASE_FENCED"):
            self.storage.mark_outbox_delivered(
                self.user_id, queued_event["event_id"], queued_event["lease_token"]
            )
        self.assertIsNone(self.storage.claim_next_job(self.user_id, "synthetic-delete-worker"))
        deletion_event = self.storage.claim_next_outbox_event(self.user_id, "synthetic-delete-worker")
        self.assertEqual(deletion_event["event_type"], "deletion_requested")

    def test_job_allows_five_retries_after_initial_attempt(self):
        source_import = self.storage.create_source_import(self.user_id, self.records["source_import"])
        import_id = source_import["source_import_id"]
        self.storage.enqueue_conversation_job(
            self.user_id, import_id, conversation_id=None, job_type="extract",
            job_version="v1", idempotency_key="five-retries-v1",
        )
        for attempt in range(1, 7):
            claim = self.storage.claim_next_job(self.user_id, "synthetic-worker")
            self.assertEqual(claim["attempts"], attempt)
            state = self.storage.finish_job(
                self.user_id, claim["job_id"], claim["lease_token"],
                outcome="transient_failure", error_code="SYNTHETIC_TIMEOUT",
            )
            self.assertEqual(state, "terminal_failed" if attempt == 6 else "retryable_failed")
            if attempt < 6:
                with psycopg.connect(DATABASE_URL) as connection:
                    with connection.transaction():
                        connection.execute(
                            "SELECT set_config('eidos.tenant_id', %s, true)",
                            (self.user_id,),
                        )
                        changed = connection.execute(
                            """UPDATE conversation_jobs SET available_at = statement_timestamp()
                               WHERE user_id = %s AND job_id = %s""",
                            (self.user_id, claim["job_id"]),
                        ).rowcount
                        self.assertEqual(changed, 1)
        self.assertIsNone(self.storage.claim_next_job(self.user_id, "synthetic-worker"))

    def test_replay_tuple_is_idempotent_and_versioned(self):
        records = self.records
        self.storage.create_source_import(self.user_id, records["source_import"])
        for message in records["messages"]:
            self.storage.create_message(self.user_id, message)
        original = records["extraction_run"]
        first, created = self.storage.create_or_get_extraction_run(self.user_id, original)
        self.assertTrue(created)

        replay = copy.deepcopy(original)
        replay["extraction_run_id"] = "0196f456-789a-7123-8123-456789abc002"
        replay_result, replay_created = self.storage.create_or_get_extraction_run(self.user_id, replay)
        self.assertFalse(replay_created)
        self.assertEqual(replay_result, first)

        reprocessed = copy.deepcopy(original)
        reprocessed["extraction_run_id"] = "0196f456-789a-7123-8123-456789abc003"
        reprocessed["extractor_version"] = "0.2.1"
        reprocessed["idempotency_key"]["extractor_version"] = "0.2.1"
        new_result, new_created = self.storage.create_or_get_extraction_run(self.user_id, reprocessed)
        self.assertTrue(new_created)
        self.assertEqual(new_result["extractor_version"], "0.2.1")
        self.assertEqual(self.storage.get_extraction_run(self.user_id, first["extraction_run_id"]), first)

    def test_concurrent_replay_submissions_resolve_to_one_run(self):
        records = self.records
        self.storage.create_source_import(self.user_id, records["source_import"])
        for message in records["messages"]:
            self.storage.create_message(self.user_id, message)
        first_request = copy.deepcopy(records["extraction_run"])
        second_request = copy.deepcopy(first_request)
        second_request["extraction_run_id"] = "0196f456-789a-7123-8123-456789abc004"

        with ThreadPoolExecutor(max_workers=2) as executor:
            results = list(
                executor.map(
                    lambda record: self.storage.create_or_get_extraction_run(self.user_id, record),
                    (first_request, second_request),
                )
            )
        self.assertEqual(sum(created for _, created in results), 1)
        self.assertEqual(results[0][0], results[1][0])

    def test_worker_lease_fencing_and_bounded_retry(self):
        records = self.records
        self.storage.create_source_import(self.user_id, records["source_import"])
        for message in records["messages"]:
            self.storage.create_message(self.user_id, message)

        run = copy.deepcopy(records["extraction_run"])
        run["status"] = "queued"
        run["finished_at"] = None
        run["failure_code"] = None
        self.storage.create_or_get_extraction_run(self.user_id, run)
        policy = RetryPolicy(max_attempts=2, base_delay=timedelta(milliseconds=5), max_delay=timedelta(milliseconds=10))
        first = self.storage.claim_next_extraction_run(
            self.user_id, "worker-a", lease_duration=timedelta(milliseconds=20), retry_policy=policy
        )
        self.assertIsNotNone(first)
        time.sleep(0.03)
        second = self.storage.claim_next_extraction_run(
            self.user_id, "worker-b", lease_duration=timedelta(seconds=1), retry_policy=policy
        )
        self.assertIsNotNone(second)
        self.assertNotEqual(first.lease_token, second.lease_token)
        self.assertEqual(second.run["attempt"], 2)
        with self.assertRaises(LeaseLost):
            self.storage.complete_extraction_run(
                self.user_id,
                "worker-a",
                run["extraction_run_id"],
                first.lease_token,
                finished_at="2026-11-24T00:00:00Z",
                metrics={},
            )
        completed = self.storage.complete_extraction_run(
            self.user_id,
            "worker-b",
            run["extraction_run_id"],
            second.lease_token,
            finished_at="2026-11-24T00:00:01Z",
            metrics={},
        )
        self.assertEqual(completed["status"], "succeeded")

        retry_run = copy.deepcopy(run)
        retry_run["extraction_run_id"] = "0196f456-789a-7123-8123-456789abc014"
        retry_run["extractor_version"] = "retry-test-v2"
        retry_run["idempotency_key"] = dict(retry_run["idempotency_key"], extractor_version="retry-test-v2")
        self.storage.create_or_get_extraction_run(self.user_id, retry_run)
        claimed = self.storage.claim_next_extraction_run(
            self.user_id, "worker-c", lease_duration=timedelta(seconds=1), retry_policy=policy
        )
        failed = self.storage.fail_extraction_run(
            self.user_id,
            "worker-c",
            retry_run["extraction_run_id"],
            claimed.lease_token,
            finished_at="2026-11-24T00:00:02Z",
            failure_code="TEMPORARY_STORAGE_FAILURE",
            retryable=True,
            retry_policy=policy,
        )
        self.assertEqual(failed["status"], "retryable_failed")
        self.assertIsNone(
            self.storage.claim_next_extraction_run(
                self.user_id, "worker-d", lease_duration=timedelta(seconds=1), retry_policy=policy
            )
        )
        time.sleep(0.02)
        claimed = self.storage.claim_next_extraction_run(
            self.user_id, "worker-d", lease_duration=timedelta(seconds=1), retry_policy=policy
        )
        self.assertEqual(claimed.run["attempt"], 2)
        exhausted = self.storage.fail_extraction_run(
            self.user_id,
            "worker-d",
            retry_run["extraction_run_id"],
            claimed.lease_token,
            finished_at="2026-11-24T00:00:03Z",
            failure_code="TEMPORARY_STORAGE_FAILURE",
            retryable=True,
            retry_policy=policy,
        )
        self.assertEqual(exhausted["status"], "terminal_failed")

    def test_extraction_outputs_commit_with_fenced_run_completion(self):
        records = self.records
        source_import = records["source_import"] | {"status": "processing"}
        self.storage.create_source_import(self.user_id, source_import)
        for message in records["messages"]:
            self.storage.create_message(self.user_id, message)
        run = copy.deepcopy(records["extraction_run"])
        run["status"] = "queued"
        run["started_at"] = None
        run["finished_at"] = None
        self.storage.create_or_get_extraction_run(self.user_id, run)
        lease = self.storage.claim_next_extraction_run(
            self.user_id,
            "worker-atomic-output",
            lease_duration=timedelta(seconds=5),
            retry_policy=RetryPolicy(
                max_attempts=1,
                base_delay=timedelta(milliseconds=1),
                max_delay=timedelta(milliseconds=1),
            ),
        )
        self.assertIsNotNone(lease)

        kwargs = {
            "candidates": records["observation_candidates"],
            "evidence_spans": records["evidence_spans"],
            "annotations": records["user_annotations"],
            "finished_at": "2026-11-24T00:00:00Z",
            "metrics": {},
        }
        with self.assertRaises(LeaseLost):
            self.storage.persist_extraction_result(
                self.user_id,
                "worker-atomic-output",
                run["extraction_run_id"],
                str(uuid4()),
                **kwargs,
            )
        self.assertIsNone(
            self.storage.get_observation_candidate(
                self.user_id, records["observation_candidates"][0]["observation_candidate_id"]
            )
        )
        self.assertEqual(
            self.storage.get_source_import(self.user_id, source_import["source_import_id"])["status"],
            "processing",
        )

        result = self.storage.persist_extraction_result(
            self.user_id,
            "worker-atomic-output",
            run["extraction_run_id"],
            lease.lease_token,
            **kwargs,
        )
        self.assertEqual(result["extraction_run"]["status"], "succeeded")
        self.assertEqual(result["observation_candidates"], records["observation_candidates"])
        self.assertEqual(result["evidence_spans"], records["evidence_spans"])
        self.assertEqual(result["user_annotations"], records["user_annotations"])
        self.assertEqual(
            self.storage.get_source_import(self.user_id, source_import["source_import_id"])["status"],
            "completed",
        )

    def test_deletion_request_is_idempotent_fences_runs_and_never_claims_completion(self):
        records = self.records
        source_import = self.storage.create_source_import(self.user_id, records["source_import"])
        for message in records["messages"]:
            self.storage.create_message(self.user_id, message)
        run = copy.deepcopy(records["extraction_run"])
        run["status"] = "queued"
        run["finished_at"] = None
        run["failure_code"] = None
        self.storage.create_or_get_extraction_run(self.user_id, run)
        claimed = self.storage.claim_next_extraction_run(
            self.user_id,
            "worker-delete-test",
            lease_duration=timedelta(seconds=30),
            retry_policy=RetryPolicy(max_attempts=3, base_delay=timedelta(seconds=1), max_delay=timedelta(seconds=4)),
        )
        self.assertIsNotNone(claimed)

        deletion = self.storage.request_source_import_deletion(
            self.user_id, source_import["source_import_id"]
        )
        self.assertEqual(deletion["status"], "pending")
        self.assertEqual(
            self.storage.request_source_import_deletion(self.user_id, source_import["source_import_id"]),
            deletion,
        )

        self.assertEqual(
            self.storage.get_extraction_run(self.user_id, run["extraction_run_id"])["status"],
            "cancelled",
        )
        with self.assertRaises(LeaseLost):
            self.storage.complete_extraction_run(
                self.user_id,
                "worker-delete-test",
                run["extraction_run_id"],
                claimed.lease_token,
                finished_at="2026-11-24T00:00:00Z",
                metrics={},
            )
        with self.assertRaises(psycopg.errors.RaiseException):
            with psycopg.connect(DATABASE_URL) as connection:
                connection.execute(
                    "UPDATE source_imports SET status = 'deleted' WHERE user_id = %s AND source_import_id = %s",
                    (self.user_id, source_import["source_import_id"]),
                )

    def test_content_parts_keep_order_and_extensions_for_evidence_links(self):
        records = self.records
        self.storage.create_source_import(self.user_id, records["source_import"])
        message = copy.deepcopy(records["messages"][0])
        message["message_id"] = "0196f456-789a-7123-8123-456789abc005"
        message["source_message_id"] = "storage-test-multi-part"
        message["sequence"] = 3
        message["source_record_locator"]["record_index"] = 99
        message["content_parts"] = [
            {
                "content_part_id": "0196f456-789a-7123-8123-456789abc006",
                "type": "text",
                "text": "First exact text.",
                "origin": "synthetic-test",
            },
            {
                "content_part_id": "0196f456-789a-7123-8123-456789abc007",
                "type": "text",
                "text": "Second exact text.",
            },
        ]
        message["content_digest"] = _message_digest(message["original_role"], message["sequence"], message["content_parts"])
        stored = self.storage.create_message(self.user_id, message)
        self.assertEqual(stored, message)
        self.assertEqual([part["text"] for part in stored["content_parts"]], ["First exact text.", "Second exact text."])

    def test_annotation_revisions_append_without_overwriting(self):
        records = self.records
        self.storage.create_source_import(self.user_id, records["source_import"])
        for message in records["messages"]:
            self.storage.create_message(self.user_id, message)
        self.storage.create_or_get_extraction_run(self.user_id, records["extraction_run"])
        for candidate in records["observation_candidates"]:
            self.storage.create_observation_candidate(self.user_id, candidate)
        for evidence in records["evidence_spans"]:
            self.storage.create_evidence_span(self.user_id, evidence)
        first = records["user_annotations"][0]
        stored_first = self.storage.append_user_annotation(self.user_id, first)
        second = copy.deepcopy(first)
        second["user_annotation_id"] = "0196f456-789a-7123-8123-456789abc008"
        second["revision"] = 2
        second["action"] = "edit"
        second["edited_claim"] = "A user-authored revised claim."
        second["supersedes_annotation_id"] = first["user_annotation_id"]
        second["evidence_span_ids"] = [records["evidence_spans"][0]["evidence_span_id"]]
        stored_second = self.storage.append_user_annotation(self.user_id, second)
        self.assertEqual(self.storage.get_user_annotation(self.user_id, first["user_annotation_id"]), stored_first)
        self.assertEqual(stored_second, second)
        with self.assertRaises(RecordConflict):
            self.storage.append_user_annotation(self.user_id, second | {"revision": 3})

    def test_review_intents_assign_revisions_and_supersede_atomically(self):
        records = self.records
        self.storage.create_source_import(self.user_id, records["source_import"])
        for message in records["messages"]:
            self.storage.create_message(self.user_id, message)
        self.storage.create_or_get_extraction_run(self.user_id, records["extraction_run"])
        candidate = records["observation_candidates"][0]
        self.storage.create_observation_candidate(self.user_id, candidate)
        evidence = records["evidence_spans"][0]
        self.storage.create_evidence_span(self.user_id, evidence)

        intent = {
            "user_annotation_id": "0196f456-789a-7123-8123-456789abc008",
            "candidate_id": candidate["observation_candidate_id"],
            "action": "accept",
            "edited_claim": None,
            "interpretation": "Confirmed by the user.",
            "recorded_at": "2026-11-24T00:00:00Z",
            "evidence_span_ids": [evidence["evidence_span_id"]],
        }
        first = self.storage.append_review_intent(self.user_id, intent)
        self.assertEqual(first["revision"], 1)
        self.assertIsNone(first["supersedes_annotation_id"])
        self.assertEqual(self.storage.append_review_intent(self.user_id, intent), first)

        second = self.storage.append_review_intent(
            self.user_id,
            intent | {"user_annotation_id": "0196f456-789a-7123-8123-456789abc009"},
        )
        self.assertEqual(second["revision"], 2)
        self.assertEqual(second["supersedes_annotation_id"], first["user_annotation_id"])
        self.assertEqual(second["evidence_span_ids"], [evidence["evidence_span_id"]])

    def test_annotation_rejects_evidence_from_another_candidate(self):
        records = self.records
        self.storage.create_source_import(self.user_id, records["source_import"])
        for message in records["messages"]:
            self.storage.create_message(self.user_id, message)
        self.storage.create_or_get_extraction_run(self.user_id, records["extraction_run"])
        for candidate in records["observation_candidates"]:
            self.storage.create_observation_candidate(self.user_id, candidate)
        for evidence in records["evidence_spans"]:
            self.storage.create_evidence_span(self.user_id, evidence)

        annotation = copy.deepcopy(records["user_annotations"][0])
        annotation["evidence_span_ids"] = [records["evidence_spans"][1]["evidence_span_id"]]
        with self.assertRaisesRegex(StorageValidationError, "ANNOTATION_EVIDENCE_CANDIDATE_MISMATCH"):
            self.storage.append_user_annotation(self.user_id, annotation)


if __name__ == "__main__":
    unittest.main()
