from __future__ import annotations

import copy
import json
import os
import unittest
from datetime import timedelta
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import time
from uuid import uuid4

import psycopg
from jsonschema import Draft202012Validator, FormatChecker
from psycopg.errors import ForeignKeyViolation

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
        self.assertEqual(stored_evidence, records["evidence_spans"])

        stored_annotations = [
            self.storage.append_user_annotation(self.user_id, record)
            for record in records["user_annotations"]
        ]
        self.assertEqual(stored_annotations, records["user_annotations"])

        entity_records = [source_import, *stored_messages, stored_run, *stored_candidates, *stored_evidence, *stored_annotations]
        for record in entity_records:
            self.validator.validate(record)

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
        stored = self.storage.create_source_import(self.user_id, original)

        duplicate = copy.deepcopy(original)
        duplicate["source_import_id"] = "0196f456-789a-7123-8123-456789abc009"
        duplicate["recorded_at"] = "2026-02-01T10:00:00Z"
        duplicate["source_locator"] = "synthetic://reuploaded-file"
        second = self.storage.create_source_import(self.user_id, duplicate)
        self.assertNotEqual(second["source_import_id"], stored["source_import_id"])
        self.assertEqual(second["source_content_hash"], stored["source_content_hash"])

        concurrent_duplicates = [copy.deepcopy(duplicate), copy.deepcopy(duplicate)]
        concurrent_duplicates[1]["source_import_id"] = "0196f456-789a-7123-8123-456789abc011"
        with ThreadPoolExecutor(max_workers=2) as executor:
            duplicate_results = list(
                executor.map(
                    lambda record: self.storage.create_source_import(self.user_id, record),
                    concurrent_duplicates,
                )
            )
        self.assertEqual(len({result["source_import_id"] for result in duplicate_results}), 2)

        other_tenant_record = copy.deepcopy(original)
        other_tenant_record["source_import_id"] = "0196f456-789a-7123-8123-456789abc010"
        other_tenant_record["user_id"] = self.other_user_id
        self.assertEqual(
            self.storage.create_source_import(self.other_user_id, other_tenant_record),
            other_tenant_record,
        )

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

    def test_cross_tenant_row_links_are_rejected_by_composite_foreign_key(self):
        records = self.records
        self.storage.create_source_import(self.user_id, records["source_import"])
        with self.assertRaises(ForeignKeyViolation):
            with psycopg.connect(DATABASE_URL) as connection:
                connection.execute(
                    """
                    INSERT INTO messages (
                        user_id, message_id, source_import_id, conversation_id,
                        source_record_index, locator_parser_version, role, sequence,
                        observed_at, recorded_at, parser_version, content_digest,
                        provenance, schema_version
                    ) VALUES (
                        %s, %s, %s, 'cross-tenant', 99, '1', 'user', 99,
                        '2026-01-01T00:00:00Z', '2026-01-01T00:00:00Z', '1',
                        'sha256:jcs-rfc8785-message-v1:' || repeat('a', 64), '{}', '1'
                    )
                    """,
                    (
                        self.other_user_id,
                        "0196f456-789a-7123-8123-456789abc001",
                        records["source_import"]["source_import_id"],
                    ),
                )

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
