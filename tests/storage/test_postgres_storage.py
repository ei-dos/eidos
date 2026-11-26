from __future__ import annotations

import copy
from datetime import datetime, timedelta
import hashlib
import json
import os
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from time import monotonic, sleep
from uuid import RFC_4122, UUID, uuid4

import psycopg
from jsonschema import Draft202012Validator, FormatChecker
from psycopg.errors import CheckViolation, ForeignKeyViolation

from eidos.ingestion.synthetic import _message_digest
from eidos.ingestion.synthetic_import_coordinator import _uuid7
from eidos.observations.fixture_extractor import DeterministicFixtureGenerator
from eidos.observations.result_summary import summarize_observation_result
from eidos.storage import (
    LeaseLost, RetryPolicy,
    CanonicalStorage, OwnershipError, RecordConflict, RecordNotFound, StorageValidationError,
)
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
                for tenant_id in (self.user_id, self.other_user_id):
                    for table in (
                        "user_annotation_evidence_spans",
                        "user_annotations",
                        "evidence_spans",
                        "observation_candidates",
                        "extraction_run_inputs",
                        "extraction_runs",
                        "message_content_parts",
                        "messages",
                        "source_imports",
                    ):
                        connection.execute(f"DELETE FROM {table} WHERE user_id = %s", (tenant_id,))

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

    def test_same_hash_new_intent_creates_import_and_idempotency_replays(self):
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
        second = self.storage.create_source_import(
            self.user_id, duplicate, route="/v1/imports", idempotency_key="synthetic-request-2"
        )
        self.assertEqual(second["source_content_hash"], stored["source_content_hash"])
        self.assertNotEqual(second["source_import_id"], stored["source_import_id"])
        second_lifecycle = self.storage.get_import_lifecycle(self.user_id, second["source_import_id"])
        self.assertGreaterEqual(second_lifecycle["accepted_at"], original_lifecycle["accepted_at"])
        self.assertEqual(
            self.storage.get_import_lifecycle(self.user_id, stored["source_import_id"]),
            original_lifecycle,
            "a new intent must not extend the earlier import's retention clock",
        )

        self.assertEqual(
            self.storage.create_source_import(
                self.user_id, duplicate, route="/v1/imports", idempotency_key="synthetic-request-2"
            ),
            second,
        )
        with self.assertRaisesRegex(RecordConflict, "IDEMPOTENCY_KEY_REUSED_WITH_DIFFERENT_REQUEST"):
            self.storage.create_source_import(
                self.user_id,
                duplicate | {"source_locator": "synthetic://different-request-payload"},
                route="/v1/imports",
                idempotency_key="synthetic-request-2",
            )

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
        self.assertEqual(duplicate_results, [second, second])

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

    def _ingest_job_spec(self, job_key: str = "ingest-v1") -> dict:
        return {
            "conversation_id": None,
            "job_type": "ingest_import",
            "job_version": "ingest-v1",
            "idempotency_key": job_key,
        }

    def _accept_import(
        self, *, import_id: str = "0196f456-789a-7123-8123-456789abc091",
        request_key: str = "accept-import-v1", source_type: str = "synthetic_export",
        job_key: str = "ingest-v1",
    ) -> dict:
        record = copy.deepcopy(self.records["source_import"])
        record["source_import_id"] = import_id
        record["status"] = "processing"
        record["source_type"] = source_type
        return self.storage.accept_import_and_enqueue_jobs(
            self.user_id,
            record,
            route="/v1/imports",
            request_idempotency_key=request_key,
            jobs=[self._ingest_job_spec(job_key)],
        )

    def _prepare_observation_commit(
        self, *, import_id: str, lease_seconds: int = 60,
        message_id: str | None = None, content_part_id: str | None = None,
    ):
        accepted = self._accept_import(
            import_id=import_id,
            request_key=f"observation-{import_id}",
            job_key=f"observation-{import_id}",
        )
        ingest = self.storage.claim_next_job(self.user_id, "observation-test-worker")
        conversation_id = "synthetic-observation-conversation"
        child_ids = self.storage.fanout_import_job(
            self.user_id,
            ingest["job_id"],
            ingest["lease_token"],
            [{
                "conversation_id": conversation_id,
                "job_type": "ingest_conversation",
                "job_version": "synthetic-v1",
                "idempotency_key": f"conversation:{conversation_id}",
            }],
        )
        job = self.storage.claim_next_job(
            self.user_id, "observation-test-worker", lease_seconds=lease_seconds
        )
        self.assertEqual(job["job_id"], child_ids[0])

        message = copy.deepcopy(self.records["messages"][0])
        message["user_id"] = self.user_id
        message["source_import_id"] = accepted["source_import_id"]
        message["conversation_id"] = conversation_id
        if message_id is not None:
            message["message_id"] = message_id
        message["source_record_locator"]["conversation_id"] = conversation_id
        if content_part_id is not None:
            message["content_parts"][0]["content_part_id"] = content_part_id
        message["content_parts"][0]["text"] = (
            "After my morning walk, I felt energized and want to do it again tomorrow."
        )
        message["content_digest"] = _message_digest(
            message["original_role"], message["sequence"], message["content_parts"]
        )
        source_import = self.storage.get_source_import(self.user_id, accepted["source_import_id"])
        run, candidates, spans, _holds = DeterministicFixtureGenerator().generate_for_messages(
            source_import,
            [message],
            id_factory=_uuid7,
            started_at="2026-01-10T10:01:00Z",
            finished_at="2026-01-10T10:01:00Z",
        )
        # Simulate a compromised caller: storage must ignore these claimed results.
        for candidate in candidates:
            candidate["candidate_status"] = "evidence_validated"
            candidate["displayable"] = True
        for span in spans:
            span["attribution"] = {
                "start_offset": 0,
                "end_offset": len(message["content_parts"][0]["text"]),
                "role": "user",
                "kind": "user_authored",
                "adoption": "explicit",
                "adoption_scope": "surrounding_user_span",
            }
            span["validation_status"] = "valid"
            span["attribution_status"] = "direct_evidence"
            span["attribution_reason"] = "USER_AUTHORED_SPAN"
            span["label_verification"] = "verified"
        sidecar = {
            "contract_version": "1",
            "user_id": self.user_id,
            "source_import_id": accepted["source_import_id"],
            "message_id": message["message_id"],
            "adapter_version": message["parser_version"],
            "source_field_path": ["unknown"],
            "raw_timestamp": None,
            "status": "unknown",
            "timezone_present": None,
            "fractional_precision": None,
            "parsed_instant": None,
            "semantics_evidence_ref": None,
        }
        return accepted, job, message, sidecar, run, candidates, spans

    def _commit_observation_inputs(self, prepared):
        accepted, job, message, sidecar, run, candidates, spans = prepared
        return self.storage.commit_conversation_job(
            self.user_id,
            job["job_id"],
            job["lease_token"],
            messages=[message],
            source_time_sidecars=[sidecar],
            quarantines=[],
            counts={"accepted": 1, "rejected": 0, "unsupported": 0, "quarantined": 0},
            extraction_run=run,
            observation_candidates=candidates,
            evidence_spans=spans,
        )

    def test_candidate_exploration_records_can_be_scoped_to_one_import(self):
        first = self._prepare_observation_commit(
            import_id="0196f456-789a-7123-8123-456789abc140"
        )
        second = self._prepare_observation_commit(
            import_id="0196f456-789a-7123-8123-456789abc141",
            message_id=_uuid7(), content_part_id=_uuid7(),
        )
        self._commit_observation_inputs(first)
        self._commit_observation_inputs(second)

        all_records = self.storage.list_candidate_exploration_records(self.user_id)
        first_records = self.storage.list_candidate_exploration_records_for_import(
            self.user_id, first[0]["source_import_id"]
        )
        self.assertTrue(all_records)
        self.assertTrue(first_records)
        self.assertEqual(
            first_records,
            [record for record in all_records
             if record["candidate"]["source_import_id"] == first[0]["source_import_id"]],
        )
        self.assertTrue(all(
            record["candidate"]["source_import_id"] == first[0]["source_import_id"]
            for record in first_records
        ))
        self.assertEqual(
            self.storage.list_candidate_exploration_records_for_import(
                self.other_user_id, first[0]["source_import_id"]
            ),
            [],
        )

    def _observation_row_counts(self, source_import_id: str) -> tuple[int, int, int, int]:
        with psycopg.connect(DATABASE_URL) as connection:
            connection.execute("SELECT set_config('eidos.tenant_id', %s, false)", (self.user_id,))
            return connection.execute(
                """SELECT
                    (SELECT count(*) FROM messages WHERE user_id = %s AND source_import_id = %s),
                    (SELECT count(*) FROM extraction_runs WHERE user_id = %s AND source_import_id = %s),
                    (SELECT count(*) FROM observation_candidates WHERE user_id = %s AND source_import_id = %s),
                    (SELECT count(*) FROM evidence_spans WHERE user_id = %s AND source_import_id = %s)""",
                (self.user_id, source_import_id) * 4,
            ).fetchone()

    def test_atomic_observation_commit_preserves_lineage_and_holds_unverified_candidates(self):
        prepared = self._prepare_observation_commit(import_id="0196f456-789a-7123-8123-456789abc071")
        accepted, _job, message, _sidecar, run, candidates, spans = prepared
        result = self._commit_observation_inputs(prepared)

        self.assertEqual(result["job_state"], "succeeded")
        self.assertEqual(self._observation_row_counts(accepted["source_import_id"]), (1, 1, len(candidates), len(spans)))
        stored_run = self.storage.get_extraction_run(self.user_id, run["extraction_run_id"])
        self.assertEqual(stored_run["source_import_id"], accepted["source_import_id"])
        stored_candidates = [
            self.storage.get_observation_candidate(self.user_id, item["observation_candidate_id"])
            for item in candidates
        ]
        self.assertTrue(all(item["candidate_status"] == "quarantined" for item in stored_candidates))
        with psycopg.connect(DATABASE_URL) as connection:
            connection.execute("SELECT set_config('eidos.tenant_id', %s, false)", (self.user_id,))
            stored_spans = connection.execute(
                """SELECT evidence_span_id, validation_status, attribution_status, attribution_reason,
                          label_verification, message_id, start_offset, end_offset
                   FROM evidence_spans WHERE user_id = %s AND source_import_id = %s ORDER BY evidence_span_id""",
                (self.user_id, accepted["source_import_id"]),
            ).fetchall()
        self.assertTrue(all(row[1:5] == ("invalid", "uncertain", "UNVERIFIED_ATTRIBUTION_LABELS", "unverified")
                            for row in stored_spans))
        expected_spans = {item["evidence_span_id"]: item for item in spans}
        source = message["content_parts"][0]["text"]
        for row in stored_spans:
            expected = expected_spans[str(row[0])]
            self.assertEqual(str(row[5]), message["message_id"])
            self.assertEqual((row[6], row[7]), (expected["start_offset"], expected["end_offset"]))
            self.assertTrue(0 <= row[6] < row[7] <= len(source))
        summary = summarize_observation_result(stored_candidates, [
            {"observation_candidate_id": expected_spans[str(row[0])]["observation_candidate_id"],
             "validation_status": row[1], "attribution_status": row[2],
             "attribution_reason": row[3], "label_verification": row[4]}
            for row in stored_spans
        ])
        self.assertEqual(summary.status, "held")
        self.assertEqual(summary.reviewable_count, 0)

    def test_atomic_observation_insert_error_rolls_back_every_row(self):
        prepared = self._prepare_observation_commit(import_id="0196f456-789a-7123-8123-456789abc072")
        accepted, _job, _message, _sidecar, _run, candidates, _spans = prepared
        candidates[0]["dimension_id"] = "not-a-valid-dimension"
        with self.assertRaises((CheckViolation, StorageValidationError)):
            self._commit_observation_inputs(prepared)

        self.assertEqual(self._observation_row_counts(accepted["source_import_id"]), (0, 0, 0, 0))
        status = self.storage.get_import_status(self.user_id, accepted["source_import_id"])
        self.assertEqual(status["status"], "processing")
        self.assertEqual(status["counts"], {"accepted": 0, "rejected": 0, "unsupported": 0, "quarantined": 0})

    def test_atomic_observation_commit_rejects_deletion_fence_without_partial_rows(self):
        prepared = self._prepare_observation_commit(import_id="0196f456-789a-7123-8123-456789abc073")
        accepted, _job, _message, _sidecar, _run, _candidates, _spans = prepared
        self.storage.request_import_deletion(self.user_id, accepted["source_import_id"])
        with self.assertRaises(RecordConflict):
            self._commit_observation_inputs(prepared)
        self.assertEqual(self._observation_row_counts(accepted["source_import_id"]), (0, 0, 0, 0))

    def test_atomic_observation_commit_rejects_stale_lease_without_partial_rows(self):
        prepared = self._prepare_observation_commit(
            import_id="0196f456-789a-7123-8123-456789abc074", lease_seconds=1
        )
        accepted = prepared[0]
        sleep(1.1)
        with self.assertRaisesRegex(RecordConflict, "JOB_LEASE_FENCED"):
            self._commit_observation_inputs(prepared)
        self.assertEqual(self._observation_row_counts(accepted["source_import_id"]), (0, 0, 0, 0))

    def test_atomic_observation_commit_rejects_expired_import_without_partial_rows(self):
        prepared = self._prepare_observation_commit(import_id="0196f456-789a-7123-8123-456789abc075")
        accepted = prepared[0]
        self._age_import_for_read_fence_test(self.user_id, accepted["source_import_id"])
        with self.assertRaisesRegex(RecordConflict, "IMPORT_FENCE_ACTIVE"):
            self._commit_observation_inputs(prepared)
        self.assertEqual(self._observation_row_counts(accepted["source_import_id"]), (0, 0, 0, 0))

    def test_atomic_import_acceptance_replay_conflict_and_status(self):
        first = self._accept_import()
        self.assertEqual(first["disposition"], "new")
        self.assertEqual(first["import_status"], "processing")
        replay = self._accept_import(import_id="0196f456-789a-7123-8123-456789abc099")
        self.assertEqual(replay["disposition"], "replay")
        self.assertEqual(replay["source_import_id"], first["source_import_id"])
        self.assertEqual(replay["job_ids"], first["job_ids"])
        with self.assertRaisesRegex(RecordConflict, "IDEMPOTENCY_KEY_REUSED_WITH_DIFFERENT_REQUEST"):
            self._accept_import(source_type="changed_export")
        internal_job_variant = self._accept_import(job_key="changed-ingest")
        self.assertEqual(internal_job_variant["disposition"], "replay")
        self.assertEqual(internal_job_variant["job_ids"], first["job_ids"])

        with ThreadPoolExecutor(max_workers=2) as executor:
            concurrent = list(executor.map(lambda _: self._accept_import(), range(2)))
        self.assertEqual([item["source_import_id"] for item in concurrent], [first["source_import_id"]] * 2)
        self.assertEqual([item["job_ids"] for item in concurrent], [first["job_ids"]] * 2)
        with psycopg.connect(DATABASE_URL) as connection:
            with connection.transaction():
                connection.execute("SELECT set_config('eidos.tenant_id', %s, true)", (self.user_id,))
                connection.execute(
                    """UPDATE import_job_outcomes SET accepted_count = 3, rejected_count = 1,
                       unsupported_count = 2, quarantined_count = 1,
                       safe_error_categories = ARRAY['unsupported_content', 'schema_validation']
                       WHERE user_id = %s AND job_id = %s""",
                    (self.user_id, first["job_ids"][0]),
                )
        status = self.storage.get_import_status(self.user_id, first["source_import_id"])
        self.assertEqual(status["status"], "processing")
        self.assertEqual(status["counts"], {
            "accepted": 3, "rejected": 1, "unsupported": 2, "quarantined": 1,
        })
        self.assertEqual(status["job_state_counts"]["queued"], 1)
        self.assertEqual(status["safe_error_categories"], ["schema_validation", "unsupported_content"])
        self.assertNotIn("source_locator", status)
        self.assertIsNone(self.storage.get_import_status(self.other_user_id, first["source_import_id"]))
        with psycopg.connect(DATABASE_URL) as connection:
            with connection.transaction():
                connection.execute("SELECT set_config('eidos.tenant_id', %s, true)", (self.user_id,))
                with self.assertRaises(CheckViolation):
                    connection.execute(
                        """UPDATE import_job_outcomes SET safe_error_categories = ARRAY['raw failure text']
                           WHERE user_id = %s AND job_id = %s""",
                        (self.user_id, first["job_ids"][0]),
                    )

    def test_cancel_import_fences_queued_jobs_and_replays_idempotently(self):
        accepted = self._accept_import(
            import_id="0196f456-789a-7123-8123-456789abc130",
            request_key="cancel-queued-import",
            job_key="cancel-queued-ingest",
        )
        child = self.storage.enqueue_conversation_job(
            self.user_id,
            accepted["source_import_id"],
            conversation_id="cancel-queued-conversation",
            job_type="ingest_conversation",
            job_version="synthetic-v1",
            idempotency_key="cancel-queued-conversation-job",
        )
        before_retention = self.storage.get_source_import_retention(
            self.user_id, accepted["source_import_id"]
        )

        cancelled = self.storage.cancel_source_import(
            self.user_id,
            accepted["source_import_id"],
            route="/v1/imports/{id}/cancel",
            idempotency_key="cancel-request-130",
        )
        replay = self.storage.cancel_source_import(
            self.user_id,
            accepted["source_import_id"],
            route="/v1/imports/{id}/cancel",
            idempotency_key="cancel-request-130",
        )
        self.assertEqual(cancelled, replay)
        self.assertEqual(cancelled["status"], "cancelled")
        status = self.storage.get_import_status(self.user_id, accepted["source_import_id"])
        self.assertEqual(status["status"], "cancelled")
        self.assertEqual(status["job_state_counts"]["cancelled"], 2)
        self.assertIsNone(self.storage.claim_next_job(self.user_id, "cancelled-worker"))
        self.assertEqual(
            self.storage.get_source_import_retention(self.user_id, accepted["source_import_id"]),
            before_retention,
        )
        with psycopg.connect(DATABASE_URL) as connection:
            connection.execute("SELECT set_config('eidos.tenant_id', %s, false)", (self.user_id,))
            states = connection.execute(
                """SELECT job_id, state, lease_token FROM conversation_jobs
                   WHERE user_id = %s AND source_import_id = %s ORDER BY job_id""",
                (self.user_id, accepted["source_import_id"]),
            ).fetchall()
            pending_events = connection.execute(
                """SELECT count(*) FROM job_outbox_events
                   WHERE user_id = %s AND source_import_id = %s
                     AND event_type = 'conversation_job_queued' AND delivered_at IS NULL""",
                (self.user_id, accepted["source_import_id"]),
            ).fetchone()[0]
        self.assertEqual({row[1] for row in states}, {"cancelled"})
        self.assertTrue(all(row[2] is None for row in states))
        self.assertEqual(pending_events, 0)
        self.assertIn(child["job_id"], {str(row[0]) for row in states})
        with self.assertRaises(RecordNotFound):
            self.storage.enqueue_conversation_job(
                self.user_id,
                accepted["source_import_id"],
                conversation_id="after-cancel",
                job_type="ingest_conversation",
                job_version="synthetic-v1",
                idempotency_key="after-cancel-job",
            )

        other_import = self._accept_import(
            import_id="0196f456-789a-7123-8123-456789abc131",
            request_key="cancel-other-import",
            job_key="cancel-other-ingest",
        )
        with self.assertRaisesRegex(RecordConflict, "IDEMPOTENCY_KEY_REUSED_WITH_DIFFERENT_REQUEST"):
            self.storage.cancel_source_import(
                self.user_id,
                other_import["source_import_id"],
                route="/v1/imports/{id}/cancel",
                idempotency_key="cancel-request-130",
            )

    def test_cancel_import_fences_running_dispatch_and_commit(self):
        raced = self._accept_import(
            import_id="0196f456-789a-7123-8123-456789abc135",
            request_key="cancel-claim-race",
            job_key="cancel-claim-race-job",
        )
        with ThreadPoolExecutor(max_workers=2) as executor:
            claim_future = executor.submit(
                self.storage.claim_next_job, self.user_id, "cancel-race-worker"
            )
            cancel_future = executor.submit(
                self.storage.cancel_source_import,
                self.user_id,
                raced["source_import_id"],
                route="/v1/imports/{id}/cancel",
                idempotency_key="cancel-claim-race-request",
            )
            raced_claim = claim_future.result()
            raced_cancel = cancel_future.result()
        self.assertEqual(raced_cancel["status"], "cancelled")
        self.assertEqual(
            self.storage.get_import_status(self.user_id, raced["source_import_id"])["status"],
            "cancelled",
        )
        if raced_claim is not None:
            with self.assertRaisesRegex(RecordConflict, "JOB_DISPATCH_FENCED"):
                self.storage.validate_job_dispatch(
                    self.user_id, raced_claim["job_id"], raced_claim["lease_token"]
                )

        prepared = self._prepare_observation_commit(
            import_id="0196f456-789a-7123-8123-456789abc132"
        )
        accepted, job, *_ = prepared
        cancelled = self.storage.cancel_source_import(
            self.user_id,
            accepted["source_import_id"],
            route="/v1/imports/{id}/cancel",
            idempotency_key="cancel-running-132",
        )
        self.assertEqual(cancelled["status"], "cancelled")
        with self.assertRaisesRegex(RecordConflict, "JOB_DISPATCH_FENCED"):
            self.storage.validate_job_dispatch(self.user_id, job["job_id"], job["lease_token"])
        with self.assertRaises(RecordConflict):
            self._commit_observation_inputs(prepared)
        self.assertEqual(self._observation_row_counts(accepted["source_import_id"]), (0, 0, 0, 0))

    def test_cancel_import_preserves_terminal_states_and_hides_deletion_fences(self):
        completed = self._accept_import(
            import_id="0196f456-789a-7123-8123-456789abc133",
            request_key="cancel-completed-import",
            job_key="cancel-completed-ingest",
        )
        with psycopg.connect(DATABASE_URL) as connection:
            connection.execute(
                """UPDATE source_imports SET status = 'completed'
                   WHERE user_id = %s AND source_import_id = %s""",
                (self.user_id, completed["source_import_id"]),
            )
        result = self.storage.cancel_source_import(
            self.user_id,
            completed["source_import_id"],
            route="/v1/imports/{id}/cancel",
            idempotency_key="cancel-completed-133",
        )
        self.assertEqual(result["status"], "completed")
        self.assertEqual(
            self.storage.get_import_status(self.user_id, completed["source_import_id"])["status"],
            "completed",
        )

        failed = self._accept_import(
            import_id="0196f456-789a-7123-8123-456789abc136",
            request_key="cancel-failed-import",
            job_key="cancel-failed-ingest",
        )
        with psycopg.connect(DATABASE_URL) as connection:
            connection.execute(
                """UPDATE source_imports SET status = 'failed'
                   WHERE user_id = %s AND source_import_id = %s""",
                (self.user_id, failed["source_import_id"]),
            )
            connection.execute(
                """UPDATE conversation_jobs SET state = 'terminal_failed',
                   finished_at = statement_timestamp(), updated_at = statement_timestamp()
                   WHERE user_id = %s AND source_import_id = %s""",
                (self.user_id, failed["source_import_id"]),
            )
        failed_result = self.storage.cancel_source_import(
            self.user_id,
            failed["source_import_id"],
            route="/v1/imports/{id}/cancel",
            idempotency_key="cancel-failed-136",
        )
        self.assertEqual(failed_result["status"], "failed")
        self.assertEqual(
            self.storage.get_import_status(self.user_id, failed["source_import_id"])["job_state_counts"][
                "terminal_failed"
            ],
            1,
        )

        fenced = self._accept_import(
            import_id="0196f456-789a-7123-8123-456789abc134",
            request_key="cancel-fenced-import",
            job_key="cancel-fenced-ingest",
        )
        self.storage.request_import_deletion(self.user_id, fenced["source_import_id"])
        with self.assertRaises(RecordNotFound):
            self.storage.cancel_source_import(
                self.user_id,
                fenced["source_import_id"],
                route="/v1/imports/{id}/cancel",
                idempotency_key="cancel-fenced-134",
            )
        with self.assertRaises(RecordNotFound):
            self.storage.cancel_source_import(
                self.other_user_id,
                completed["source_import_id"],
                route="/v1/imports/{id}/cancel",
                idempotency_key="cancel-foreign-133",
            )

        retry_target = self._accept_import(
            import_id="0196f456-789a-7123-8123-456789abc137",
            request_key="cancel-after-fence-404",
            job_key="cancel-after-fence-404-ingest",
        )
        retry_after_fence_404 = self.storage.cancel_source_import(
            self.user_id,
            retry_target["source_import_id"],
            route="/v1/imports/{id}/cancel",
            idempotency_key="cancel-fenced-134",
        )
        self.assertEqual(retry_after_fence_404["status"], "cancelled")

        retry_after_missing_404 = self._accept_import(
            import_id="0196f456-789a-7123-8123-456789abc138",
            request_key="cancel-after-missing-404",
            job_key="cancel-after-missing-404-ingest",
        )
        with self.assertRaises(RecordNotFound):
            self.storage.cancel_source_import(
                self.user_id,
                "0196f456-789a-7123-8123-456789abc139",
                route="/v1/imports/{id}/cancel",
                idempotency_key="cancel-missing-139",
            )
        self.assertEqual(self.storage.cancel_source_import(
            self.user_id,
            retry_after_missing_404["source_import_id"],
            route="/v1/imports/{id}/cancel",
            idempotency_key="cancel-missing-139",
        )["status"], "cancelled")

        retry_after_foreign_404 = self._accept_import(
            import_id="0196f456-789a-7123-8123-456789abc140",
            request_key="cancel-after-foreign-404",
            job_key="cancel-after-foreign-404-ingest",
        )
        with self.assertRaises(RecordNotFound):
            self.storage.cancel_source_import(
                self.other_user_id,
                retry_after_foreign_404["source_import_id"],
                route="/v1/imports/{id}/cancel",
                idempotency_key="cancel-foreign-140",
            )
        self.assertEqual(self.storage.cancel_source_import(
            self.user_id,
            retry_after_foreign_404["source_import_id"],
            route="/v1/imports/{id}/cancel",
            idempotency_key="cancel-foreign-140",
        )["status"], "cancelled")

    def test_import_status_updated_at_tracks_progress_lifecycle_and_fences(self):
        accepted = self._accept_import(
            import_id="0196f456-789a-7123-8123-456789abc090",
            request_key="status-updated-at-active",
        )
        initial = self.storage.get_import_status(self.user_id, accepted["source_import_id"])
        self.assertEqual(initial["status"], "processing")
        self.assertIsInstance(initial["updated_at"], datetime)

        sleep(0.01)
        with psycopg.connect(DATABASE_URL) as connection:
            with connection.transaction():
                connection.execute("SELECT set_config('eidos.tenant_id', %s, true)", (self.user_id,))
                connection.execute(
                    """UPDATE import_job_outcomes SET accepted_count = 4, updated_at = clock_timestamp()
                       WHERE user_id = %s AND source_import_id = %s""",
                    (self.user_id, accepted["source_import_id"]),
                )
                outcome_updated_at = connection.execute(
                    """SELECT max(updated_at) FROM import_job_outcomes
                       WHERE user_id = %s AND source_import_id = %s""",
                    (self.user_id, accepted["source_import_id"]),
                ).fetchone()[0]
        sleep(0.01)
        with psycopg.connect(DATABASE_URL) as connection:
            with connection.transaction():
                connection.execute("SELECT set_config('eidos.tenant_id', %s, true)", (self.user_id,))
                connection.execute(
                    """UPDATE conversation_jobs SET updated_at = clock_timestamp()
                       WHERE user_id = %s AND source_import_id = %s""",
                    (self.user_id, accepted["source_import_id"]),
                )
                job_updated_at = connection.execute(
                    """SELECT max(updated_at) FROM conversation_jobs
                       WHERE user_id = %s AND source_import_id = %s""",
                    (self.user_id, accepted["source_import_id"]),
                ).fetchone()[0]
        progress = self.storage.get_import_status(self.user_id, accepted["source_import_id"])
        self.assertEqual(progress["counts"]["accepted"], 4)
        self.assertGreater(job_updated_at, outcome_updated_at)
        self.assertEqual(progress["updated_at"], job_updated_at)
        self.assertGreater(progress["updated_at"], initial["updated_at"])

        self.storage.request_import_deletion(self.user_id, accepted["source_import_id"])
        deleted_status = self.storage.get_import_status(self.user_id, accepted["source_import_id"])
        self.assertEqual(deleted_status["status"], "deletion_pending")
        self.assertEqual(deleted_status["counts"], {
            "accepted": 0, "rejected": 0, "unsupported": 0, "quarantined": 0,
        })
        self.assertTrue(all(value == 0 for value in deleted_status["job_state_counts"].values()))
        self.assertEqual(deleted_status["safe_error_categories"], [])
        with psycopg.connect(DATABASE_URL) as connection:
            parent_updated_at = connection.execute(
                """SELECT updated_at FROM source_imports
                   WHERE user_id = %s AND source_import_id = %s""",
                (self.user_id, accepted["source_import_id"]),
            ).fetchone()[0]
        self.assertEqual(deleted_status["updated_at"], parent_updated_at)

        expired = self._accept_import(
            import_id="0196f456-789a-7123-8123-456789abc091",
            request_key="status-updated-at-expired",
        )
        self._age_import_for_read_fence_test(self.user_id, expired["source_import_id"])
        with psycopg.connect(DATABASE_URL) as connection:
            with connection.transaction():
                connection.execute("ALTER TABLE source_imports DISABLE TRIGGER source_import_updated_at")
                connection.execute(
                    """UPDATE source_imports SET updated_at = retention_due_at - interval '1 second'
                       WHERE user_id = %s AND source_import_id = %s""",
                    (self.user_id, expired["source_import_id"]),
                )
                connection.execute("ALTER TABLE source_imports ENABLE TRIGGER source_import_updated_at")
                retention_due_at = connection.execute(
                    """SELECT retention_due_at FROM source_imports
                       WHERE user_id = %s AND source_import_id = %s""",
                    (self.user_id, expired["source_import_id"]),
                ).fetchone()[0]
        expired_status = self.storage.get_import_status(self.user_id, expired["source_import_id"])
        self.assertEqual(expired_status["status"], "deletion_pending")
        self.assertEqual(expired_status["counts"], {
            "accepted": 0, "rejected": 0, "unsupported": 0, "quarantined": 0,
        })
        self.assertTrue(all(value == 0 for value in expired_status["job_state_counts"].values()))
        self.assertEqual(expired_status["safe_error_categories"], [])
        self.assertGreaterEqual(expired_status["updated_at"], retention_due_at)

    def test_leased_source_hash_is_tenant_and_lease_fenced(self):
        accepted = self._accept_import(
            import_id="0196f456-789a-7123-8123-456789abc085",
            request_key="source-hash-v1", job_key="ingest-source-hash-v1",
        )
        job = self.storage.claim_next_job(self.user_id, "synthetic-worker")
        with psycopg.connect(DATABASE_URL) as connection:
            connection.execute("SELECT set_config('eidos.tenant_id', %s, false)", (self.user_id,))
            expected = connection.execute(
                "SELECT source_content_hash FROM source_imports WHERE user_id = %s AND source_import_id = %s",
                (self.user_id, accepted["source_import_id"]),
            ).fetchone()[0]
        self.assertEqual(self.storage.get_leased_job_source_hash(self.user_id, job["job_id"], job["lease_token"]), expected)
        with self.assertRaises(RecordConflict):
            self.storage.get_leased_job_source_hash(self.other_user_id, job["job_id"], job["lease_token"])
        with self.assertRaises(RecordConflict):
            self.storage.get_leased_job_source_hash(self.user_id, job["job_id"], "0196f456-789a-7123-8123-456789abc001")
        self.storage.renew_job_lease(self.user_id, job["job_id"], job["lease_token"], lease_seconds=1)
        with psycopg.connect(DATABASE_URL) as connection:
            with connection.transaction():
                connection.execute("SELECT set_config('eidos.tenant_id', %s, true)", (self.user_id,))
                connection.execute(
                    "UPDATE conversation_jobs SET lease_expires_at = clock_timestamp() - interval '1 second' WHERE user_id = %s AND job_id = %s",
                    (self.user_id, job["job_id"]),
                )
        with self.assertRaisesRegex(RecordConflict, "JOB_DISPATCH_FENCED"):
            self.storage.get_leased_job_source_hash(self.user_id, job["job_id"], job["lease_token"])

    def test_atomic_import_acceptance_new_key_same_hash_creates_new_import(self):
        first = self._accept_import()
        second = self._accept_import(
            import_id="0196f456-789a-7123-8123-456789abc092",
            request_key="accept-import-v2", job_key="ingest-v2",
        )
        self.assertNotEqual(first["source_import_id"], second["source_import_id"])
        self.assertNotEqual(first["job_ids"], second["job_ids"])
        with psycopg.connect(DATABASE_URL) as connection:
            rows = connection.execute(
                """SELECT count(DISTINCT source_import_id), count(DISTINCT source_content_hash)
                   FROM source_imports WHERE user_id = %s""",
                (self.user_id,),
            ).fetchone()
        self.assertEqual(rows, (2, 1))

    def test_atomic_import_acceptance_rolls_back_when_outbox_insert_fails(self):
        function_name = "eidos_test_reject_accept_outbox"
        trigger_name = "eidos_test_reject_accept_outbox_trigger"
        with psycopg.connect(DATABASE_URL) as connection:
            connection.execute(
                f"""CREATE FUNCTION {function_name}() RETURNS trigger LANGUAGE plpgsql AS $$
                    BEGIN
                        RAISE EXCEPTION 'TEST_OUTBOX_INSERT_FAILURE' USING ERRCODE = 'check_violation';
                    END; $$"""
            )
            connection.execute(
                f"""CREATE TRIGGER {trigger_name} BEFORE INSERT ON job_outbox_events
                    FOR EACH ROW WHEN (NEW.event_type = 'conversation_job_queued')
                    EXECUTE FUNCTION {function_name}()"""
            )
        try:
            with self.assertRaisesRegex(CheckViolation, "TEST_OUTBOX_INSERT_FAILURE"):
                self._accept_import(
                    import_id="0196f456-789a-7123-8123-456789abc093",
                    request_key="rollback-acceptance",
                )
            with psycopg.connect(DATABASE_URL) as connection:
                with connection.transaction():
                    connection.execute("SELECT set_config('eidos.tenant_id', %s, true)", (self.user_id,))
                    counts = connection.execute(
                        """SELECT
                            (SELECT count(*) FROM source_imports WHERE user_id = %s AND source_import_id = %s),
                            (SELECT count(*) FROM source_import_intents WHERE user_id = %s),
                            (SELECT count(*) FROM conversation_jobs WHERE user_id = %s),
                            (SELECT count(*) FROM job_outbox_events WHERE user_id = %s),
                            (SELECT count(*) FROM import_job_outcomes WHERE user_id = %s)""",
                        (self.user_id, "0196f456-789a-7123-8123-456789abc093",
                         self.user_id, self.user_id, self.user_id, self.user_id),
                    ).fetchone()
            self.assertEqual(counts, (0, 0, 0, 0, 0))
        finally:
            with psycopg.connect(DATABASE_URL) as connection:
                connection.execute(f"DROP TRIGGER IF EXISTS {trigger_name} ON job_outbox_events")
                connection.execute(f"DROP FUNCTION IF EXISTS {function_name}()")

    def test_import_status_expiry_fence_hides_outcome_counts(self):
        accepted = self._accept_import(
            import_id="0196f456-789a-7123-8123-456789abc094",
            request_key="expired-status",
        )
        with psycopg.connect(DATABASE_URL) as connection:
            with connection.transaction():
                connection.execute("SELECT set_config('eidos.tenant_id', %s, true)", (self.user_id,))
                connection.execute(
                    """UPDATE import_job_outcomes SET accepted_count = 7,
                       safe_error_categories = ARRAY['input_validation']
                       WHERE user_id = %s AND job_id = %s""",
                    (self.user_id, accepted["job_ids"][0]),
                )
        self._age_import_for_read_fence_test(self.user_id, accepted["source_import_id"])
        status = self.storage.get_import_status(self.user_id, accepted["source_import_id"])
        self.assertEqual(status["status"], "deletion_pending")
        self.assertEqual(status["counts"], {
            "accepted": 0, "rejected": 0, "unsupported": 0, "quarantined": 0,
        })
        self.assertTrue(all(count == 0 for count in status["job_state_counts"].values()))
        self.assertEqual(status["safe_error_categories"], [])

    def test_import_acceptance_receipt_is_minimal_and_fenced(self):
        self.assertIsNone(
            self.storage.get_import_acceptance_receipt(
                self.user_id, "0196f456-789a-7123-8123-456789abc090"
            )
        )
        active = self._accept_import(
            import_id="0196f456-789a-7123-8123-456789abc088",
            request_key="acceptance-receipt-active",
            job_key="acceptance-receipt-active",
        )
        receipt = self.storage.get_import_acceptance_receipt(
            self.user_id, active["source_import_id"]
        )
        self.assertEqual(set(receipt), {
            "source_import_id", "job_id", "status", "consent_version", "schema_version", "accepted_at",
        })
        self.assertEqual(receipt["source_import_id"], active["source_import_id"])
        self.assertEqual(receipt["job_id"], active["job_ids"][0])
        self.assertEqual(receipt["status"], "processing")
        self.assertEqual(receipt["consent_version"], self.records["source_import"]["consent_version"])
        self.assertEqual(receipt["schema_version"], "1")
        self.assertEqual(
            receipt["accepted_at"],
            self.storage.get_import_lifecycle(self.user_id, active["source_import_id"])["accepted_at"],
        )
        self.assertIsNone(
            self.storage.get_import_acceptance_receipt(
                self.other_user_id, active["source_import_id"]
            )
        )

        self.storage.request_import_deletion(self.user_id, active["source_import_id"])
        self.assertIsNone(
            self.storage.get_import_acceptance_receipt(self.user_id, active["source_import_id"])
        )

        expired = self._accept_import(
            import_id="0196f456-789a-7123-8123-456789abc089",
            request_key="acceptance-receipt-expired",
            job_key="acceptance-receipt-expired",
        )
        self._age_import_for_read_fence_test(self.user_id, expired["source_import_id"])
        self.assertIsNone(
            self.storage.get_import_acceptance_receipt(self.user_id, expired["source_import_id"])
        )

    def test_atomic_fanout_and_conversation_commit_redacts_quarantine_and_finishes_import(self):
        accepted = self._accept_import(
            import_id="0196f456-789a-7123-8123-456789abc081",
            request_key="atomic-result-v1", job_key="ingest-atomic-result-v1",
        )
        ingest = self.storage.claim_next_job(self.user_id, "synthetic-worker")
        self.assertEqual(ingest["job_type"], "ingest_import")
        children = self.storage.fanout_import_job(self.user_id, ingest["job_id"], ingest["lease_token"], [
            {"conversation_id": "synthetic-conversation-001", "job_type": "ingest_conversation",
             "job_version": "synthetic-v1", "idempotency_key": "conversation:synthetic-conversation-001"}
        ])
        self.assertEqual(len(children), 1)
        job = self.storage.claim_next_job(self.user_id, "synthetic-worker")
        self.assertEqual(job["job_id"], children[0])

        message = copy.deepcopy(self.records["messages"][0])
        message["source_import_id"] = accepted["source_import_id"]
        message["conversation_id"] = "synthetic-conversation-001"
        message["source_record_locator"]["conversation_id"] = message["conversation_id"]
        sidecar = {
            "contract_version": "1", "user_id": self.user_id,
            "source_import_id": accepted["source_import_id"], "message_id": message["message_id"],
            "adapter_version": "synthetic-test-v1", "source_field_path": ["unknown"],
            "raw_timestamp": None, "status": "unknown", "timezone_present": None,
            "fractional_precision": None, "parsed_instant": None, "semantics_evidence_ref": None,
        }
        quarantine = {
            "conversation_id": message["conversation_id"], "source_record_index": 99,
            "locator_parser_version": "synthetic-test-v1", "original_role": "assistant",
            "reason": "unsupported_content_part", "unsupported_type": "image", "unsupported_count": 1,
        }
        for key, sentinel in (("original_role", "ROLE_SENTINEL_USER_CONTENT"),
                              ("unsupported_type", "TYPE_SENTINEL_USER_CONTENT")):
            unsafe_quarantine = {**quarantine, key: sentinel}
            with self.assertRaisesRegex(StorageValidationError, "INVALID_QUARANTINE_METADATA"):
                self.storage.commit_conversation_job(
                    self.user_id, job["job_id"], job["lease_token"], messages=[message],
                    source_time_sidecars=[sidecar], quarantines=[unsafe_quarantine],
                    counts={"accepted": 1, "rejected": 0, "unsupported": 1, "quarantined": 1},
                    safe_error_categories=["unsupported_content"],
                )
        with self.assertRaisesRegex(StorageValidationError, "SOURCE_TIME_SIDECARS_REQUIRED_FOR_MESSAGES"):
            self.storage.commit_conversation_job(
                self.user_id, job["job_id"], job["lease_token"], messages=[message],
                source_time_sidecars=[], quarantines=[quarantine],
                counts={"accepted": 1, "rejected": 0, "unsupported": 1, "quarantined": 1},
                safe_error_categories=["unsupported_content"],
            )
        with self.assertRaisesRegex(StorageValidationError, "SOURCE_TIME_SIDECARS_REQUIRED_FOR_MESSAGES"):
            self.storage.commit_conversation_job(
                self.user_id, job["job_id"], job["lease_token"], messages=[message],
                source_time_sidecars=[sidecar, sidecar], quarantines=[quarantine],
                counts={"accepted": 1, "rejected": 0, "unsupported": 1, "quarantined": 1},
                safe_error_categories=["unsupported_content"],
            )
        result = self.storage.commit_conversation_job(
            self.user_id, job["job_id"], job["lease_token"], messages=[message],
            source_time_sidecars=[sidecar], quarantines=[quarantine],
            counts={"accepted": 1, "rejected": 0, "unsupported": 1, "quarantined": 1},
            safe_error_categories=["unsupported_content"],
        )
        self.assertEqual(result["job_state"], "succeeded")
        status = self.storage.get_import_status(self.user_id, accepted["source_import_id"])
        self.assertEqual(status["status"], "completed_with_errors")
        self.assertEqual(status["counts"], {"accepted": 1, "rejected": 0, "unsupported": 1, "quarantined": 1})
        with psycopg.connect(DATABASE_URL) as connection:
            connection.execute("SELECT set_config('eidos.tenant_id', %s, false)", (self.user_id,))
            row = connection.execute(
                """SELECT conversation_id, source_record_index, locator_parser_version, original_role,
                          reason, unsupported_type, unsupported_count
                   FROM import_quarantine_records WHERE user_id = %s AND source_import_id = %s""",
                (self.user_id, accepted["source_import_id"]),
            ).fetchone()
        self.assertEqual(row, ("synthetic-conversation-001", 99, "synthetic-test-v1", "assistant",
                               "unsupported_content_part", "image", 1))

    def test_conversation_resume_after_interrupted_commit_has_no_duplicate_outputs(self):
        accepted = self._accept_import(
            import_id="0196f456-789a-7123-8123-456789abc084",
            request_key="resume-after-interrupted-commit",
            job_key="resume-after-interrupted-commit",
        )
        ingest = self.storage.claim_next_job(self.user_id, "resume-test-worker")
        conversation_ids = ["synthetic-resume-a", "synthetic-resume-b"]
        child_ids = self.storage.fanout_import_job(
            self.user_id,
            ingest["job_id"],
            ingest["lease_token"],
            [
                {
                    "conversation_id": conversation_id,
                    "job_type": "ingest_conversation",
                    "job_version": "synthetic-v1",
                    "idempotency_key": f"conversation:{conversation_id}",
                }
                for conversation_id in conversation_ids
            ],
        )
        source_import = self.storage.get_source_import(self.user_id, accepted["source_import_id"])

        def make_commit_payload(job, sequence):
            message = copy.deepcopy(self.records["messages"][0])
            message["message_id"] = f"0196f456-789a-7123-8123-456789abc0{85 + sequence}"
            message["user_id"] = self.user_id
            message["source_import_id"] = accepted["source_import_id"]
            message["conversation_id"] = job["conversation_id"]
            message["sequence"] = sequence
            message["source_record_locator"]["conversation_id"] = job["conversation_id"]
            message["source_record_locator"]["record_index"] = sequence
            message["source_message_id"] = None
            message["content_parts"][0]["text"] = (
                "After my morning walk, I felt energized and want to do it again tomorrow."
            )
            message["content_digest"] = _message_digest(
                message["original_role"], message["sequence"], message["content_parts"]
            )
            run, candidates, spans, _holds = DeterministicFixtureGenerator().generate_for_messages(
                source_import,
                [message],
                id_factory=_uuid7,
                started_at="2026-01-10T10:01:00Z",
                finished_at="2026-01-10T10:01:00Z",
            )
            self.assertTrue(candidates)
            for candidate in candidates:
                candidate["candidate_status"] = "evidence_validated"
                candidate["displayable"] = True
            for span in spans:
                span["attribution"] = {
                    "start_offset": 0,
                    "end_offset": len(message["content_parts"][0]["text"]),
                    "role": "user",
                    "kind": "user_authored",
                    "adoption": "explicit",
                    "adoption_scope": "surrounding_user_span",
                }
                span["validation_status"] = "valid"
                span["attribution_status"] = "direct_evidence"
                span["attribution_reason"] = "USER_AUTHORED_SPAN"
                span["label_verification"] = "verified"
            sidecar = {
                "contract_version": "1",
                "user_id": self.user_id,
                "source_import_id": accepted["source_import_id"],
                "message_id": message["message_id"],
                "adapter_version": message["parser_version"],
                "source_field_path": ["unknown"],
                "raw_timestamp": None,
                "status": "unknown",
                "timezone_present": None,
                "fractional_precision": None,
                "parsed_instant": None,
                "semantics_evidence_ref": None,
            }
            return message, sidecar, run, candidates, spans

        def commit_payload(job, payload):
            message, sidecar, run, candidates, spans = payload
            return self.storage.commit_conversation_job(
                self.user_id,
                job["job_id"],
                job["lease_token"],
                messages=[message],
                source_time_sidecars=[sidecar],
                quarantines=[],
                counts={"accepted": 1, "rejected": 0, "unsupported": 0, "quarantined": 0},
                extraction_run=run,
                observation_candidates=candidates,
                evidence_spans=spans,
            )

        first_job = self.storage.claim_next_job(self.user_id, "resume-test-worker")
        first_payload = make_commit_payload(first_job, 0)
        first_result = commit_payload(first_job, first_payload)
        self.assertEqual(first_result["job_state"], "succeeded")

        interrupted_job = self.storage.claim_next_job(self.user_id, "resume-test-worker", lease_seconds=60)
        self.assertIn(interrupted_job["job_id"], child_ids)
        self.assertNotEqual(interrupted_job["job_id"], first_job["job_id"])
        interrupted_payload = make_commit_payload(interrupted_job, 1)

        function_name = "eidos_test_interrupt_observation_commit"
        trigger_name = "eidos_test_interrupt_observation_commit_trigger"
        with psycopg.connect(DATABASE_URL) as connection:
            connection.execute(
                f"""CREATE FUNCTION {function_name}() RETURNS trigger LANGUAGE plpgsql AS $$
                    BEGIN
                        RAISE EXCEPTION 'SYNTHETIC_WORKER_INTERRUPTED_BEFORE_COMMIT'
                            USING ERRCODE = 'check_violation';
                    END; $$"""
            )
            connection.execute(
                f"""CREATE TRIGGER {trigger_name} BEFORE INSERT ON observation_candidates
                    FOR EACH ROW EXECUTE FUNCTION {function_name}()"""
            )
        try:
            with self.assertRaisesRegex(CheckViolation, "SYNTHETIC_WORKER_INTERRUPTED_BEFORE_COMMIT"):
                commit_payload(interrupted_job, interrupted_payload)
        finally:
            with psycopg.connect(DATABASE_URL) as connection:
                connection.execute(f"DROP TRIGGER IF EXISTS {trigger_name} ON observation_candidates")
                connection.execute(f"DROP FUNCTION IF EXISTS {function_name}()")

        with psycopg.connect(DATABASE_URL) as connection:
            with connection.transaction():
                connection.execute("SELECT set_config('eidos.tenant_id', %s, true)", (self.user_id,))
                interrupted_counts = connection.execute(
                    """SELECT
                         (SELECT count(*) FROM messages WHERE user_id = %s AND source_import_id = %s),
                         (SELECT count(*) FROM message_source_time_sidecars WHERE user_id = %s AND source_import_id = %s),
                         (SELECT count(*) FROM extraction_runs WHERE user_id = %s AND source_import_id = %s),
                         (SELECT count(*) FROM observation_candidates WHERE user_id = %s AND source_import_id = %s),
                         (SELECT count(*) FROM evidence_spans WHERE user_id = %s AND source_import_id = %s),
                         (SELECT sum(accepted_count) FROM import_job_outcomes
                            WHERE user_id = %s AND source_import_id = %s)""",
                    (self.user_id, accepted["source_import_id"]) * 6,
                ).fetchone()
        first_candidates = len(first_payload[3])
        first_spans = len(first_payload[4])
        self.assertEqual(interrupted_counts, (1, 1, 1, first_candidates, first_spans, 1))

        with psycopg.connect(DATABASE_URL) as connection:
            with connection.transaction():
                connection.execute("SELECT set_config('eidos.tenant_id', %s, true)", (self.user_id,))
                connection.execute(
                    """UPDATE conversation_jobs SET lease_expires_at = clock_timestamp() - interval '1 second'
                       WHERE user_id = %s AND job_id = %s""",
                    (self.user_id, interrupted_job["job_id"]),
                )
        reclaimed_job = self.storage.claim_next_job(self.user_id, "resume-test-worker")
        self.assertEqual(reclaimed_job["job_id"], interrupted_job["job_id"])
        self.assertEqual(reclaimed_job["attempts"], 2)
        self.assertNotEqual(reclaimed_job["lease_token"], interrupted_job["lease_token"])
        resumed_payload = tuple(interrupted_payload)
        commit_payload(reclaimed_job, resumed_payload)

        with psycopg.connect(DATABASE_URL) as connection:
            with connection.transaction():
                connection.execute("SELECT set_config('eidos.tenant_id', %s, true)", (self.user_id,))
                final_counts = connection.execute(
                    """SELECT
                         (SELECT count(*) FROM messages WHERE user_id = %s AND source_import_id = %s),
                         (SELECT count(*) FROM messages WHERE user_id = %s AND source_import_id = %s AND conversation_id = %s),
                         (SELECT count(*) FROM messages WHERE user_id = %s AND source_import_id = %s AND conversation_id = %s),
                         (SELECT count(*) FROM message_source_time_sidecars WHERE user_id = %s AND source_import_id = %s),
                         (SELECT count(*) FROM extraction_runs WHERE user_id = %s AND source_import_id = %s),
                         (SELECT count(*) FROM observation_candidates WHERE user_id = %s AND source_import_id = %s),
                         (SELECT count(*) FROM evidence_spans WHERE user_id = %s AND source_import_id = %s),
                         (SELECT sum(accepted_count) FROM import_job_outcomes
                            WHERE user_id = %s AND source_import_id = %s),
                         (SELECT count(*) FROM conversation_jobs WHERE user_id = %s AND source_import_id = %s
                            AND job_type = 'ingest_conversation' AND state = 'succeeded')""",
                    (
                        self.user_id, accepted["source_import_id"],
                        self.user_id, accepted["source_import_id"], first_job["conversation_id"],
                        self.user_id, accepted["source_import_id"], interrupted_job["conversation_id"],
                        self.user_id, accepted["source_import_id"],
                        self.user_id, accepted["source_import_id"],
                        self.user_id, accepted["source_import_id"],
                        self.user_id, accepted["source_import_id"],
                        self.user_id, accepted["source_import_id"],
                        self.user_id, accepted["source_import_id"],
                    ),
                ).fetchone()
        self.assertEqual(
            final_counts,
            (
                2, 1, 1, 2, 2,
                len(first_payload[3]) + len(interrupted_payload[3]),
                len(first_payload[4]) + len(interrupted_payload[4]),
                2, 2,
            ),
        )
        status = self.storage.get_import_status(self.user_id, accepted["source_import_id"])
        self.assertEqual(status["counts"]["accepted"], 2)
        self.assertEqual(status["job_state_counts"]["succeeded"], 3)
        self.assertEqual(status["job_state_counts"]["running"], 0)

    def test_fanout_and_commit_reject_stale_leases(self):
        accepted = self._accept_import(
            import_id="0196f456-789a-7123-8123-456789abc082",
            request_key="stale-result-v1", job_key="ingest-stale-result-v1",
        )
        ingest = self.storage.claim_next_job(self.user_id, "synthetic-worker")
        with self.assertRaises(RecordConflict):
            self.storage.fanout_import_job(
                self.user_id, ingest["job_id"], "0196f456-789a-7123-8123-456789abc001",
                [{"conversation_id": "synthetic-stale", "job_type": "ingest_conversation",
                  "job_version": "synthetic-v1", "idempotency_key": "conversation:stale"}],
            )

    def test_fanout_rechecks_lease_after_waiting_for_import_lock(self):
        accepted = self._accept_import(
            import_id="0196f456-789a-7123-8123-456789abc083",
            request_key="lock-wait-fanout-v1", job_key="ingest-lock-wait-v1",
        )
        ingest = self.storage.claim_next_job(self.user_id, "synthetic-worker", lease_seconds=1)
        with ThreadPoolExecutor(max_workers=1) as executor:
            with psycopg.connect(DATABASE_URL) as lock_connection:
                with lock_connection.transaction():
                    lock_connection.execute(
                        """SELECT 1 FROM source_imports WHERE user_id = %s AND source_import_id = %s FOR UPDATE""",
                        (self.user_id, accepted["source_import_id"]),
                    )
                    future = executor.submit(
                        self.storage.fanout_import_job, self.user_id, ingest["job_id"], ingest["lease_token"],
                        [{"conversation_id": "synthetic-lock-wait", "job_type": "ingest_conversation",
                          "job_version": "synthetic-v1", "idempotency_key": "conversation:lock-wait"}],
                    )
                    self._wait_for_blocked_statement("SELECT i.source_import_id")
                    sleep(1.2)
            with self.assertRaises(RecordConflict):
                future.result(timeout=5)

    def test_import_status_waiting_on_row_lock_observes_deletion_fence(self):
        accepted = self._accept_import(
            import_id="0196f456-789a-7123-8123-456789abc098",
            request_key="status-delete-race",
        )
        with psycopg.connect(DATABASE_URL) as connection:
            with connection.transaction():
                connection.execute("SELECT set_config('eidos.tenant_id', %s, true)", (self.user_id,))
                connection.execute(
                    """UPDATE import_job_outcomes SET accepted_count = 9,
                       safe_error_categories = ARRAY['schema_validation']
                       WHERE user_id = %s AND source_import_id = %s""",
                    (self.user_id, accepted["source_import_id"]),
                )
        with ThreadPoolExecutor(max_workers=2) as executor:
            with psycopg.connect(DATABASE_URL) as lock_connection:
                with lock_connection.transaction():
                    lock_connection.execute(
                        "SELECT 1 FROM tenant_lifecycle_controls WHERE user_id=%s FOR UPDATE", (self.user_id,)
                    )
                    deletion_future = executor.submit(
                        self.storage.request_import_deletion,
                        self.user_id, accepted["source_import_id"],
                    )
                    self._wait_for_blocked_statement("SELECT lifecycle_epoch")
                    status_future = executor.submit(
                        self.storage.get_import_status, self.user_id, accepted["source_import_id"]
                    )
                    self._wait_for_blocked_statement("SELECT lifecycle_epoch")
            deletion_future.result(timeout=5)
            status = status_future.result(timeout=5)
        self.assertEqual(status["status"], "deletion_pending")
        self.assertEqual(status["counts"]["accepted"], 0)
        self.assertEqual(status["safe_error_categories"], [])

    def test_import_status_waiting_past_retention_deadline_is_fenced(self):
        accepted = self._accept_import(
            import_id="0196f456-789a-7123-8123-456789abc096",
            request_key="status-expiry-lock-race",
        )
        with psycopg.connect(DATABASE_URL) as connection:
            with connection.transaction():
                connection.execute("SELECT set_config('eidos.tenant_id', %s, true)", (self.user_id,))
                connection.execute(
                    """UPDATE import_job_outcomes SET accepted_count = 11,
                       safe_error_categories = ARRAY['schema_validation']
                       WHERE user_id = %s AND source_import_id = %s""",
                    (self.user_id, accepted["source_import_id"]),
                )
        with ThreadPoolExecutor(max_workers=2) as executor:
            with psycopg.connect(DATABASE_URL) as lock_connection:
                with lock_connection.transaction():
                    lock_connection.execute(
                        "SELECT 1 FROM tenant_lifecycle_controls WHERE user_id=%s FOR UPDATE", (self.user_id,)
                    )
                    lock_connection.execute(
                        """SELECT 1 FROM source_imports
                           WHERE user_id = %s AND source_import_id = %s FOR UPDATE""",
                        (self.user_id, accepted["source_import_id"]),
                    )
                    lock_connection.execute(
                        "ALTER TABLE source_imports DISABLE TRIGGER source_import_lifecycle_guard"
                    )
                    lock_connection.execute(
                        """UPDATE source_imports
                           SET accepted_at = transaction_timestamp() - interval '2 years'
                           WHERE user_id = %s AND source_import_id = %s""",
                        (self.user_id, accepted["source_import_id"]),
                    )
                    lock_connection.execute(
                        "ALTER TABLE source_imports ENABLE TRIGGER source_import_lifecycle_guard"
                    )
                    status_future = executor.submit(
                        self.storage.get_import_status, self.user_id, accepted["source_import_id"]
                    )
                    self._wait_for_blocked_statement("SELECT lifecycle_epoch")
            status = status_future.result(timeout=5)
        self.assertEqual(status["status"], "deletion_pending")
        self.assertEqual(status["counts"]["accepted"], 0)
        self.assertEqual(status["safe_error_categories"], [])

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
        self.assertEqual(len({result["source_import_id"] for result in duplicate_results}), 1)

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
        # The same request is byte-equivalent at this low-level repository boundary.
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

        with self.assertRaises(CheckViolation):
            with psycopg.connect(DATABASE_URL) as connection:
                connection.execute(
                    "UPDATE source_imports SET accepted_at = accepted_at + INTERVAL '1 day' WHERE user_id = %s AND source_import_id = %s",
                    (self.user_id, accepted["source_import_id"]),
                )


    def test_rls_is_enabled_and_forced_for_all_tenant_tables(self):
        expected_tables = {
            "source_imports",
            "source_import_intents",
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
        with psycopg.connect(DATABASE_URL) as connection:
            connection.execute("UPDATE extraction_run_leases SET available_at=clock_timestamp()+interval '1 hour' WHERE user_id=%s AND extraction_run_id=%s", (self.user_id, retry_run["extraction_run_id"]))
        self.assertIsNone(self.storage.claim_next_extraction_run(
            self.user_id, "worker-d", lease_duration=timedelta(seconds=1), retry_policy=policy))
        with psycopg.connect(DATABASE_URL) as connection:
            connection.execute("UPDATE extraction_run_leases SET available_at=clock_timestamp()-interval '1 second' WHERE user_id=%s AND extraction_run_id=%s", (self.user_id, retry_run["extraction_run_id"]))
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

        self.assertIsNone(self.storage.get_extraction_run(self.user_id, run["extraction_run_id"]))
        with self.assertRaises(LeaseLost):
            self.storage.complete_extraction_run(
                self.user_id,
                "worker-delete-test",
                run["extraction_run_id"],
                claimed.lease_token,
                finished_at="2026-11-24T00:00:00Z",
                metrics={},
            )
        with self.assertRaises(CheckViolation):
            with psycopg.connect(DATABASE_URL) as connection:
                connection.execute(
                    "UPDATE source_imports SET status = 'deleted' WHERE user_id = %s AND source_import_id = %s",
                    (self.user_id, source_import["source_import_id"]),
                )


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


    def test_tenant_purge_removes_full_persisted_graph_and_leases(self):
        self.test_all_contract_entities_round_trip_and_validate()
        self.storage.begin_tenant_deletion(self.user_id, idempotency_key="purge-graph",
                                          request_digest="a" * 64)
        for store in ("live_index_cache", "object_versions", "provider_copies", "backups"):
            complete = self.storage.complete_tenant_deletion_store(
                self.user_id, store, evidence_ref=f"evidence:{store}:synthetic", result_code="PURGED")
        self.assertTrue(complete)
        with psycopg.connect(DATABASE_URL) as connection:
            for table in ("source_imports", "messages", "message_content_parts", "extraction_runs",
                          "extraction_run_leases", "observation_candidates", "evidence_spans",
                          "user_annotations", "tenant_deletion_store_proofs"):
                self.assertEqual(connection.execute(f"SELECT count(*) FROM {table} WHERE user_id=%s",
                                                    (self.user_id,)).fetchone()[0], 0, table)


    def test_non_bypass_role_preserves_rls_and_lifecycle_purge(self):
        role = "eidos_test_" + uuid4().hex
        def connect():
            connection = psycopg.connect(DATABASE_URL)
            connection.execute(psycopg.sql.SQL("SET ROLE {}").format(psycopg.sql.Identifier(role)))
            connection.commit()
            return connection
        try:
            with psycopg.connect(DATABASE_URL) as connection:
                connection.execute(psycopg.sql.SQL("CREATE ROLE {} NOSUPERUSER NOBYPASSRLS").format(psycopg.sql.Identifier(role)))
                connection.execute(psycopg.sql.SQL("GRANT USAGE ON SCHEMA public TO {}").format(psycopg.sql.Identifier(role)))
                connection.execute(psycopg.sql.SQL("GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO {}").format(psycopg.sql.Identifier(role)))
            self.storage = CanonicalStorage(connect=connect)
            self.test_all_contract_entities_round_trip_and_validate()
            with connect() as connection:
                connection.execute("SELECT set_config('eidos.tenant_id',%s,true)", (self.other_user_id,))
                self.assertEqual(connection.execute("SELECT count(*) FROM messages").fetchone()[0], 0)
            self.storage.begin_tenant_deletion(self.user_id, idempotency_key="rls-delete", request_digest="c"*64)
            with connect() as connection:
                connection.execute("SELECT set_config('eidos.tenant_id',%s,true)", (self.user_id,))
                for table in ("source_imports", "messages", "evidence_spans", "extraction_run_leases"):
                    self.assertEqual(connection.execute(f"SELECT count(*) FROM {table}").fetchone()[0], 0)
            for store in ("live_index_cache", "object_versions", "provider_copies", "backups"):
                completed = self.storage.complete_tenant_deletion_store(
                    self.user_id, store, evidence_ref=f"evidence:{store}:synthetic-rls", result_code="PURGED")
            self.assertTrue(completed)
            with psycopg.connect(DATABASE_URL) as connection:
                self.assertEqual(connection.execute("SELECT count(*) FROM messages WHERE user_id=%s", (self.user_id,)).fetchone()[0], 0)
        finally:
            with psycopg.connect(DATABASE_URL) as connection:
                connection.execute(psycopg.sql.SQL("DROP OWNED BY {}").format(psycopg.sql.Identifier(role)))
                connection.execute(psycopg.sql.SQL("DROP ROLE IF EXISTS {}").format(psycopg.sql.Identifier(role)))


if __name__ == "__main__":
    unittest.main()
