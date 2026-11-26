"""Disposable-PostgreSQL M8 acceptance across real v0.2 import workers."""

from __future__ import annotations

import copy
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from io import BytesIO
import json
import os
from pathlib import Path
from threading import Barrier
import time
import unittest
from urllib.parse import parse_qs, urlsplit
from uuid import uuid4
from zipfile import ZIP_DEFLATED, ZipFile

import psycopg

from eidos.api.data_lifecycle import DataLifecycleApplication
from eidos.api.imports import ImportApplication
from eidos.api.moonphase import MoonphaseApplication
from eidos.ingestion.synthetic_export_adapter import (
    SYNTHETIC_EXPORT_FORMAT,
    SYNTHETIC_EXPORT_MEMBER,
    SyntheticZipExportAdapter,
)
from eidos.ingestion.synthetic_import_coordinator import ConsentGrant, SyntheticImportWorker, TrustedPrincipal
from eidos.ingestion.synthetic_import_coordinator import _uuid7
from eidos.ingestion.upload_preflight import UploadPreflightLimits
from eidos.storage import CanonicalStorage, RecordConflict
from eidos.storage.migrations import apply_migrations
from eidos.worker.m4_synthetic_path import process_m4_synthetic_journey
from eidos.worker.moonphase_snapshots import process_moonphase_snapshot


ROOT = Path(__file__).resolve().parents[2]
FIXTURE_DIR = ROOT / "evals" / "fixtures" / "v02-multi-import"
M4_FIXTURE_PATH = ROOT / "evals" / "fixtures" / "m4-synthetic-journey-v1.json"
ULM_REGISTRY_PATH = ROOT / "evals" / "fixtures" / "ulm-synthetic-v1.json"
RECORD_TEMPLATE_PATH = ROOT / "evals" / "fixtures" / "vertical-slice-synthetic-v1.json"
DATABASE_URL = os.environ.get("V02_SYNTHETIC_DATABASE_URL")
LIMITS = UploadPreflightLimits(1_000_000, 20, 500_000, 900_000, 100.0)


def _archive(fixture: dict, *, add_unsupported: bool = False) -> bytes:
    conversation = fixture["source"]
    # Keep these records synthetic and derived from the checked-in A/B fixture
    # semantics, while expressing them in the narrow format the real extractor
    # currently supports.
    activity, feeling, repeat_time = (
        ("short garden walk", "calm", "tomorrow")
        if fixture["fixture_id"] == "v02-import-a"
        else ("quiet library visit", "focused", "next week")
    )
    messages = []
    for message in conversation["messages"]:
        text = f"After my {activity}, I felt {feeling} and want to do it again {repeat_time}."
        event_time = message["event_time"]
        if fixture["fixture_id"] == "v02-import-a":
            event_time = {
                "kind": "unknown", "start": None, "end": None,
                "precision": "unknown", "source_expression": None,
            }
        messages.append({
            "role": message["role"],
            "source_message_id": message["source_message_id"],
            "content_parts": [{"type": "text", "text": text}],
            "event_time": event_time,
        })
    m4_source = json.loads(M4_FIXTURE_PATH.read_text())
    m4_event_time = conversation["messages"][0]["event_time"]
    if fixture["fixture_id"] == "v02-import-a":
        m4_event_time = {
            "kind": "unknown", "start": None, "end": None,
            "precision": "unknown", "source_expression": None,
        }
    messages.append({
        "role": m4_source["message"]["role"],
        "source_message_id": f"m4-reviewed-{fixture['fixture_id']}",
        "content_parts": [{"type": "text", "text": m4_source["message"]["text"]}],
        "event_time": m4_event_time,
    })
    if add_unsupported:
        messages.append({
            "role": "assistant", "source_message_id": "synthetic-unsupported-part",
            "content_parts": [{"type": "image", "url": "synthetic://opaque-image"}],
            "event_time": {"kind": "unknown", "start": None, "end": None,
                           "precision": "unknown", "source_expression": None},
        })
    conversations = [{"conversation_id": conversation["conversation_id"], "messages": messages}]
    for suffix in ("context-a", "context-b"):
        context_message = {
            "role": "assistant", "source_message_id": f"synthetic-{suffix}-message",
            "content_parts": [{"type": "text", "text": "Synthetic assistant context only."}],
            "event_time": {"kind": "unknown", "start": None, "end": None,
                           "precision": "unknown", "source_expression": None},
        }
        if add_unsupported and suffix == "context-b":
            context_message["content_parts"] = [{"type": "image", "url": "synthetic://opaque-image"}]
        conversations.append({
            "conversation_id": f"{conversation['conversation_id']}_{suffix}",
            "messages": [context_message],
        })
    result = BytesIO()
    with ZipFile(result, "w", ZIP_DEFLATED) as archive:
        archive.writestr(SYNTHETIC_EXPORT_MEMBER, json.dumps({
            "format": SYNTHETIC_EXPORT_FORMAT, "conversations": conversations,
        }, ensure_ascii=False))
    return result.getvalue()


class _Consent:
    def verify(self, _principal, required_scope):
        return ConsentGrant("019b5a10-0000-7000-8000-000000000099", "synthetic-v1", (required_scope,))


@unittest.skipUnless(DATABASE_URL, "V02_SYNTHETIC_DATABASE_URL is not configured")
class V02ImportToMoonphaseAcceptanceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        parsed = urlsplit(DATABASE_URL)
        database_name = parsed.path.rsplit("/", 1)[-1]
        params = parse_qs(parsed.query)
        hostaddr = params.get("hostaddr", [])
        if (
            parsed.scheme not in {"postgres", "postgresql"}
            or parsed.hostname not in {"127.0.0.1", "localhost", "::1"}
            or not database_name.endswith("_synthetic")
            or any(key in params for key in ("service", "servicefile", "dbname", "host"))
            or any(value not in {"127.0.0.1", "::1"} for value in hostaddr)
        ):
            raise RuntimeError("V02_TEST_DATABASE_MUST_BE_LOOPBACK_DISPOSABLE_SYNTHETIC")
        apply_migrations(DATABASE_URL)

    def setUp(self):
        self.user_id = f"m8-v02-acceptance-{uuid4()}"
        self.principal = TrustedPrincipal(self.user_id, True)
        self.storage = CanonicalStorage(DATABASE_URL)
        self.app = ImportApplication(
            consent_verifier=_Consent(), adapter=SyntheticZipExportAdapter(LIMITS),
            storage=self.storage, preflight_limits=LIMITS,
        )
        self.worker = SyntheticImportWorker(self.storage, SyntheticZipExportAdapter(LIMITS))
        self.created_imports: list[str] = []
        self.deletion_pending = False

    def tearDown(self):
        try:
            with psycopg.connect(DATABASE_URL) as connection, connection.transaction():
                connection.execute("SELECT set_config('eidos.tenant_id', %s, true)", (self.user_id,))
                for table in (
                    "tenant_import_selection_requests", "tenant_import_selection_members",
                    "tenant_aggregation_outbox", "tenant_aggregation_snapshots",
                    "source_import_deletion_requests", "import_deletion_steps",
                    "tenant_deletion_store_proofs",
                    "tenant_import_selections", "user_annotation_evidence_spans", "user_annotations",
                    "evidence_spans", "observation_candidates", "extraction_run_inputs", "extraction_runs",
                    "message_source_time_sidecars", "message_content_parts", "messages", "source_imports",
                    "tenant_lifecycle_controls",
                ):
                    if table == "tenant_lifecycle_controls" and self.deletion_pending:
                        continue
                    if table == "tenant_deletion_store_proofs" and self.deletion_pending:
                        continue
                    connection.execute(f"DELETE FROM {table} WHERE user_id=%s", (self.user_id,))
        finally:
            with psycopg.connect(DATABASE_URL) as connection, connection.transaction():
                connection.execute(
                    "ALTER TABLE evidence_spans VALIDATE CONSTRAINT "
                    "evidence_direct_attribution_disabled_until_trusted_source"
                )
                self.assertTrue(connection.execute(
                    "SELECT convalidated FROM pg_constraint "
                    "WHERE conname='evidence_direct_attribution_disabled_until_trusted_source'"
                ).fetchone()[0])

    def _process_import(self, import_id: str, archive: bytes) -> None:
        ingest = self.storage.claim_next_job(self.user_id, "m8-synthetic-worker")
        self.assertEqual(ingest["source_import_id"], import_id)
        self.worker.process_ingest_job(self.user_id, ingest, archive)
        while True:
            job = self.storage.claim_next_job(self.user_id, "m8-synthetic-worker")
            if job is None:
                break
            self.worker.process_conversation_job(self.user_id, job, archive)

    def _accept_and_process(self, archive: bytes, key: str) -> str:
        response = self.app.post_import(archive, principal=self.principal, idempotency_key=key)
        self.assertEqual(response.status_code, 202)
        import_id = response.body["source_import_id"]
        self.created_imports.append(import_id)
        self._process_import(import_id, archive)
        return import_id

    def _accept_with_terminal_review(
        self, archive: bytes, key: str, candidate_conversation_id: str,
        reviewed_source_message_id: str,
    ) -> str:
        import_id, terminal_job = self._stage_with_terminal_review(
            archive, key, candidate_conversation_id, reviewed_source_message_id,
        )
        self.worker.process_conversation_job(self.user_id, terminal_job, archive)
        return import_id

    def _stage_with_terminal_review(
        self, archive: bytes, key: str, candidate_conversation_id: str,
        reviewed_source_message_id: str,
    ) -> tuple[str, dict]:
        response = self.app.post_import(archive, principal=self.principal, idempotency_key=key)
        self.assertEqual(response.status_code, 202)
        import_id = response.body["source_import_id"]
        self.created_imports.append(import_id)
        ingest = self.storage.claim_next_job(self.user_id, "m8-synthetic-worker")
        self.assertEqual(ingest["source_import_id"], import_id)
        self.worker.process_ingest_job(self.user_id, ingest, archive)

        jobs = []
        while True:
            job = self.storage.claim_next_job(self.user_id, "m8-synthetic-worker")
            if job is None:
                break
            jobs.append(job)
        candidate_jobs = [job for job in jobs if job["conversation_id"] == candidate_conversation_id]
        other_jobs = [job for job in jobs if job["conversation_id"] != candidate_conversation_id]
        self.assertEqual(len(candidate_jobs), 1)
        self.assertGreaterEqual(len(other_jobs), 2)

        for job in other_jobs[:-1]:
            self.worker.process_conversation_job(self.user_id, job, archive)
        self.worker.process_conversation_job(self.user_id, candidate_jobs[0], archive)
        self.assertEqual(self.storage.get_import_status(self.user_id, import_id)["status"], "processing")
        with psycopg.connect(DATABASE_URL) as connection:
            connection.execute("SELECT set_config('eidos.tenant_id', %s, true)", (self.user_id,))
            self.assertGreater(connection.execute(
                "SELECT count(*) FROM evidence_spans WHERE user_id=%s AND source_import_id=%s",
                (self.user_id, import_id),
            ).fetchone()[0], 0)
            self.assertGreater(connection.execute(
                "SELECT count(*) FROM observation_candidates c "
                "JOIN extraction_runs r USING (user_id, extraction_run_id) "
                "WHERE c.user_id=%s AND c.source_import_id=%s "
                "AND r.extractor_name='deterministic_fixture_extractor' "
                "AND c.candidate_status='quarantined'", (self.user_id, import_id),
            ).fetchone()[0], 0)
        self._seed_pre_reviewed_m4_evidence(import_id, reviewed_source_message_id)
        return import_id, other_jobs[-1]

    def _wait_for_tenant_lock_waiters(self, expected: int) -> None:
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            with psycopg.connect(DATABASE_URL) as connection:
                count = connection.execute(
                    """SELECT count(*) FROM pg_stat_activity
                       WHERE datname=current_database() AND pid<>pg_backend_pid()
                         AND wait_event_type='Lock'
                         AND position('FROM tenant_lifecycle_controls' in query)>0"""
                ).fetchone()[0]
            if count >= expected:
                return
            time.sleep(0.01)
        self.fail(f"expected {expected} tenant lifecycle lock waiters")

    def _seed_pre_reviewed_m4_evidence(self, import_id: str, source_message_id: str) -> None:
        """Bind the approved M4 fixture to an exact canonical imported message."""
        source = json.loads(M4_FIXTURE_PATH.read_text())
        registry = json.loads(ULM_REGISTRY_PATH.read_text())
        if source.get("fixture_status") != "synthetic_only":
            raise RuntimeError("PRE_REVIEWED_SYNTHETIC_FIXTURE_REQUIRED")
        with psycopg.connect(DATABASE_URL) as connection:
            connection.execute("SELECT set_config('eidos.tenant_id', %s, true)", (self.user_id,))
            message_row = connection.execute(
                "SELECT message_id FROM messages WHERE user_id=%s AND source_import_id=%s "
                "AND source_message_id=%s AND role='user'",
                (self.user_id, import_id, source_message_id),
            ).fetchone()
        self.assertIsNotNone(message_row)
        message = self.storage.get_message(self.user_id, str(message_row[0]))
        self.assertEqual(message["role"], source["message"]["role"])
        self.assertEqual(len(message["content_parts"]), 1)
        content_part = message["content_parts"][0]
        self.assertEqual(content_part["type"], "text")
        self.assertEqual(content_part["text"], source["message"]["text"])
        source["user_id"] = self.user_id
        source["message"]["id"] = message["message_id"]
        source["message"]["content_part_id"] = content_part["content_part_id"]
        journey = process_m4_synthetic_journey(source, registry)["pdm_observation"]
        self.assertEqual(
            content_part["text"][journey["evidence"]["start_offset"]:journey["evidence"]["end_offset"]],
            journey["evidence"]["exact_text"],
        )

        records = copy.deepcopy(json.loads(RECORD_TEMPLATE_PATH.read_text())["expected_records"])
        for entity in ("messages", "observation_candidates", "evidence_spans"):
            for record in records[entity]:
                record["user_id"] = self.user_id
        records["extraction_run"]["user_id"] = self.user_id
        now = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
        run = records["extraction_run"]
        run_id = _uuid7()
        extractor_name = "pre_reviewed_m4_synthetic_fixture"
        extractor_version = journey["extractor_rule_version"]
        run.update(
            extraction_run_id=run_id, source_import_id=import_id,
            input_message_ids=[message["message_id"]], extractor_name=extractor_name,
            extractor_version=extractor_version, started_at=now, finished_at=now,
        )
        run["idempotency_key"] = {
            "source_import_id": import_id,
            "operation": "observation_extraction",
            "input_message_ids": [message["message_id"]],
            "parser_version": message["parser_version"],
            "extractor_name": extractor_name,
            "extractor_version": extractor_version,
            "schema_version": run["schema_version"],
        }
        self.storage.create_or_get_extraction_run(self.user_id, run)

        candidate = records["observation_candidates"][0]
        candidate_id = _uuid7()
        candidate.update(
            observation_candidate_id=candidate_id, source_import_id=import_id,
            extraction_run_id=run_id, dimension_id=journey["dimension_id"],
            claim=journey["claim"], event_time=journey["event_time"],
            candidate_status="quarantined", created_at=now,
        )
        self.storage.create_observation_candidate(self.user_id, candidate)
        self.assertEqual(
            self.storage.get_observation_candidate(self.user_id, candidate_id)["candidate_status"],
            "quarantined",
        )
        evidence = records["evidence_spans"][0]
        evidence_id = _uuid7()
        fixture_span = journey["evidence"]
        evidence.update(
            evidence_span_id=evidence_id, source_import_id=import_id,
            observation_candidate_id=candidate_id, message_id=message["message_id"],
            content_part_id=content_part["content_part_id"],
            start_offset=fixture_span["start_offset"], end_offset=fixture_span["end_offset"],
            attribution={
                "start_offset": fixture_span["start_offset"],
                "end_offset": fixture_span["end_offset"],
                "role": "user", "kind": "user_authored", "adoption": "explicit",
                "adoption_scope": "surrounding_user_span",
            },
        )
        self.storage.create_evidence_span(self.user_id, evidence)

        with psycopg.connect(DATABASE_URL) as connection, connection.transaction():
            connection.execute("SELECT set_config('eidos.tenant_id', %s, true)", (self.user_id,))
            connection.execute(
                "ALTER TABLE evidence_spans DROP CONSTRAINT evidence_direct_attribution_disabled_until_trusted_source"
            )
            try:
                connection.execute(
                    """UPDATE evidence_spans SET validation_status='valid',
                       attribution_status='direct_evidence', attribution_reason='USER_AUTHORED_SPAN',
                       label_verification='verified' WHERE user_id=%s AND evidence_span_id=%s""",
                    (self.user_id, evidence_id),
                )
                connection.execute(
                    """UPDATE observation_candidates SET candidate_status='evidence_validated'
                       WHERE user_id=%s AND observation_candidate_id=%s""", (self.user_id, candidate_id),
                )
            finally:
                connection.execute(
                    "ALTER TABLE evidence_spans ADD CONSTRAINT evidence_direct_attribution_disabled_until_trusted_source "
                    "CHECK (attribution_status <> 'direct_evidence') NOT VALID"
                )
            self.assertEqual(connection.execute(
                "SELECT convalidated FROM pg_constraint WHERE conname=%s",
                ("evidence_direct_attribution_disabled_until_trusted_source",),
            ).fetchone()[0], False)
        self.assertEqual(
            self.storage.get_observation_candidate(self.user_id, candidate_id)["candidate_status"],
            "evidence_validated",
        )
        with psycopg.connect(DATABASE_URL) as connection:
            connection.execute("SELECT set_config('eidos.tenant_id', %s, true)", (self.user_id,))
            self.assertGreater(connection.execute(
                "SELECT count(*) FROM observation_candidates c "
                "JOIN extraction_runs r USING (user_id, extraction_run_id) "
                "WHERE c.user_id=%s AND c.source_import_id=%s "
                "AND r.extractor_name='deterministic_fixture_extractor' "
                "AND c.candidate_status='quarantined'", (self.user_id, import_id),
            ).fetchone()[0], 0)

    def _drain_snapshots(self):
        while process_moonphase_snapshot(self.storage, self.user_id, "m8-snapshot-worker") is not None:
            pass

    def _assert_grounded_evidence(
        self, response, import_ids: set[str], expected_quote: str, expected_times: dict[str, dict],
    ) -> None:
        traces = response.body["evidence"]
        self.assertEqual({trace["source_import_id"] for trace in traces}, import_ids)
        self.assertEqual(len(traces), len(import_ids))
        self.assertEqual(len({trace["message_id"] for trace in traces}), len(import_ids))
        self.assertEqual(len({trace["evidence_span_id"] for trace in traces}), len(import_ids))
        for trace in traces:
            import_id = trace["source_import_id"]
            self.assertTrue(trace["evidence_span_id"])
            self.assertTrue(trace["message_id"])
            self.assertEqual(trace["exact_text"], expected_quote)
            self.assertEqual(trace["event_time"], expected_times[import_id])
            record = next(
                row for row in self.storage.list_candidate_exploration_records_for_import(self.user_id, import_id)
                if row["candidate"]["observation_candidate_id"] == trace["observation_candidate_id"]
            )
            span = next(item for item in record["evidence_spans"]
                        if item["evidence_span_id"] == trace["evidence_span_id"])
            message = next(item for item in record["source_messages"]
                           if item["message_id"] == trace["message_id"])
            part = next(item for item in message["content_parts"]
                        if item["content_part_id"] == span["content_part_id"])
            self.assertEqual((span["start_offset"], span["end_offset"]),
                             (trace["start_offset"], trace["end_offset"]))
            self.assertEqual(part["text"][trace["start_offset"] : trace["end_offset"]], expected_quote)

    def test_b_terminal_auto_include_preserves_concurrent_a_exclusion(self):
        fixture_a = json.loads((FIXTURE_DIR / "import-a.json").read_text())
        fixture_b = json.loads((FIXTURE_DIR / "import-b.json").read_text())
        archive_a = _archive(fixture_a)
        archive_b = _archive(fixture_b, add_unsupported=True)
        accepted_a = self._accept_with_terminal_review(
            archive_a, "m8-race-a", fixture_a["source"]["conversation_id"],
            f"m4-reviewed-{fixture_a['fixture_id']}",
        )
        self._drain_snapshots()
        self.assertEqual(self.storage.get_import_selection(self.user_id)["selected_import_ids"], [accepted_a])

        accepted_b, terminal_job = self._stage_with_terminal_review(
            archive_b, "m8-race-b", fixture_b["source"]["conversation_id"],
            f"m4-reviewed-{fixture_b['fixture_id']}",
        )
        before_race = self.storage.get_import_selection(self.user_id)
        self.assertEqual(before_race["selected_import_ids"], [accepted_a])
        self.assertEqual(self.storage.get_import_status(self.user_id, accepted_b)["status"], "processing")

        # Hold the tenant serialization row. Queue the selection update first,
        # then B's final worker commit; releasing it deterministically orders
        # the exclusion before terminal auto-inclusion.
        with ThreadPoolExecutor(max_workers=2) as executor:
            with psycopg.connect(DATABASE_URL) as lock_holder:
                with lock_holder.transaction():
                    lock_holder.execute("SELECT set_config('eidos.tenant_id', %s, true)", (self.user_id,))
                    lock_holder.execute(
                        "SELECT user_id FROM tenant_lifecycle_controls WHERE user_id=%s FOR UPDATE",
                        (self.user_id,),
                    )
                    selection_future = executor.submit(
                        self.storage.replace_import_selection,
                        self.user_id, [], expected_version=before_race["selection_version"],
                        idempotency_key="m8-race-exclude-a",
                    )
                    self._wait_for_tenant_lock_waiters(1)
                    completion_future = executor.submit(
                        self.worker.process_conversation_job,
                        self.user_id, terminal_job, archive_b,
                    )
                    self._wait_for_tenant_lock_waiters(2)
            exclusion = selection_future.result(timeout=10)
            completion = completion_future.result(timeout=10)

        self.assertEqual(exclusion["selection_version"], before_race["selection_version"] + 1)
        self.assertEqual(completion["job_state"], "succeeded")
        self.assertEqual(self.storage.get_import_status(self.user_id, accepted_b)["status"], "completed_with_errors")
        latest_selection = self.storage.get_import_selection(self.user_id)
        self.assertEqual(latest_selection["selected_import_ids"], [accepted_b])
        self.assertNotIn(accepted_a, latest_selection["selected_import_ids"])

        self._drain_snapshots()
        moon = MoonphaseApplication(storage=self.storage)
        snapshot = moon.get_moonphase(principal=self.principal)
        stored_snapshot = self.storage.get_moonphase_snapshot(self.user_id)
        self.assertEqual(snapshot.body["status"], "completed")
        self.assertEqual(snapshot.body["selected_import_ids"], [accepted_b])
        self.assertEqual(snapshot.body["selection_version"], latest_selection["selection_version"])
        self.assertEqual(stored_snapshot["snapshot_selection_version"], latest_selection["selection_version"])
        self.assertEqual(snapshot.body["lineage"]["selected_source_import_ids"], [accepted_b])
        self.assertEqual(snapshot.body["lineage"]["included_source_import_ids"], [accepted_b])
        self.assertEqual(len(snapshot.body["observations"]), 1)
        self.assertEqual([row["source_import_id"] for row in snapshot.body["observations"]], [accepted_b])

        answer = moon.answer({"question": "morning walks"}, principal=self.principal)
        self.assertEqual(answer.body["status"], "answered")
        self.assertEqual(answer.body["source_import_ids"], [accepted_b])
        self._assert_grounded_evidence(
            answer, {accepted_b}, "I enjoy morning walks.", {
                accepted_b: fixture_b["source"]["messages"][0]["event_time"],
            },
        )

        # Replaying the same terminal status is a no-op for selection and snapshot versions.
        before_replay = self.storage.get_moonphase_snapshot(self.user_id)
        with psycopg.connect(DATABASE_URL) as connection, connection.transaction():
            connection.execute("SELECT set_config('eidos.tenant_id', %s, true)", (self.user_id,))
            connection.execute(
                "UPDATE source_imports SET status=status WHERE user_id=%s AND source_import_id=%s",
                (self.user_id, accepted_b),
            )
        self._drain_snapshots()
        after_replay = self.storage.get_moonphase_snapshot(self.user_id)
        self.assertEqual(after_replay["selection_version"], before_replay["selection_version"])
        self.assertEqual(after_replay["snapshot_version"], before_replay["snapshot_version"])
        self.assertEqual(after_replay["selected_import_ids"], [accepted_b])
        self.assertEqual(len(after_replay["observations"]), 1)

    def test_real_ingestion_to_cumulative_moonphase(self):
        fixture_a = json.loads((FIXTURE_DIR / "import-a.json").read_text())
        fixture_b = json.loads((FIXTURE_DIR / "import-b.json").read_text())
        archive_a, archive_b = _archive(fixture_a), _archive(fixture_b, add_unsupported=True)

        invalid = self.app.post_import(b"not-a-zip", principal=self.principal, idempotency_key="bad-archive")
        self.assertEqual(invalid.status_code, 422)
        accepted_a = self._accept_with_terminal_review(
            archive_a, "m8-a", fixture_a["source"]["conversation_id"],
            f"m4-reviewed-{fixture_a['fixture_id']}",
        )
        self.assertEqual(self.storage.get_import_selection(self.user_id)["selected_import_ids"], [accepted_a])
        moon = MoonphaseApplication(storage=self.storage)
        self._drain_snapshots()
        a_answer = moon.answer({"question": "morning walks"}, principal=self.principal)
        self.assertEqual(a_answer.body["status"], "answered")
        self.assertEqual(a_answer.body["source_import_ids"], [accepted_a])
        self._assert_grounded_evidence(
            a_answer, {accepted_a}, "I enjoy morning walks.", {
                accepted_a: {"kind": "unknown", "start": None, "end": None,
                             "precision": "unknown", "source_expression": None},
            },
        )
        a_unknown_time = moon.answer({"question": "When morning walks?"}, principal=self.principal)
        self.assertEqual(a_unknown_time.body["status"], "abstained")
        self.assertEqual(a_unknown_time.body["reason"], "unknown_time")
        replay_a = self.app.post_import(archive_a, principal=self.principal, idempotency_key="m8-a")
        self.assertEqual(replay_a.body["source_import_id"], accepted_a)
        mismatch = self.app.post_import(archive_b, principal=self.principal, idempotency_key="m8-a")
        self.assertEqual(mismatch.status_code, 409)

        same_bytes_new_intent = self.app.post_import(archive_a, principal=self.principal, idempotency_key="m8-a-new-intent")
        self.assertEqual(same_bytes_new_intent.status_code, 202)
        self.assertNotEqual(same_bytes_new_intent.body["source_import_id"], accepted_a)
        distinct_a2 = same_bytes_new_intent.body["source_import_id"]
        self.created_imports.append(distinct_a2)
        self._process_import(distinct_a2, archive_a)
        with psycopg.connect(DATABASE_URL) as connection:
            connection.execute("SELECT set_config('eidos.tenant_id', %s, true)", (self.user_id,))
            hashes = connection.execute(
                "SELECT source_content_hash, accepted_at, retention_due_at FROM source_imports "
                "WHERE user_id=%s AND source_import_id=ANY(%s::uuid[])",
                (self.user_id, [accepted_a, distinct_a2]),
            ).fetchall()
        self.assertEqual(len(hashes), 2)
        self.assertEqual(hashes[0][0], hashes[1][0])
        self.assertTrue(all(item[2] > item[1] for item in hashes))
        self.assertNotEqual(hashes[0][2], hashes[1][2])
        self.assertEqual(self.storage.get_import_selection(self.user_id)["selected_import_ids"], [accepted_a])
        with psycopg.connect(DATABASE_URL) as connection:
            connection.execute("SELECT set_config('eidos.tenant_id', %s, true)", (self.user_id,))
            self.assertGreater(connection.execute(
                "SELECT count(*) FROM observation_candidates WHERE user_id=%s AND source_import_id=%s "
                "AND candidate_status='quarantined'", (self.user_id, distinct_a2),
            ).fetchone()[0], 0)
        accepted_b = self._accept_with_terminal_review(
            archive_b, "m8-b", fixture_b["source"]["conversation_id"],
            f"m4-reviewed-{fixture_b['fixture_id']}",
        )
        self.assertEqual(
            set(self.storage.get_import_selection(self.user_id)["selected_import_ids"]),
            {accepted_a, accepted_b},
        )

        for import_id in (accepted_a, accepted_b):
            with psycopg.connect(DATABASE_URL) as connection:
                connection.execute("SELECT set_config('eidos.tenant_id', %s, true)", (self.user_id,))
                self.assertGreater(connection.execute(
                    "SELECT count(*) FROM messages WHERE user_id=%s AND source_import_id=%s",
                    (self.user_id, import_id),
                ).fetchone()[0], 0)

        self.assertEqual(self.storage.get_import_status(self.user_id, accepted_b)["status"], "completed_with_errors")
        listed = moon.list_imports(principal=self.principal, limit=20)
        self.assertEqual(listed.status_code, 200)
        listed_ids = {item["source_import_id"] for item in listed.body["items"]}
        self.assertEqual(listed_ids, {accepted_a, accepted_b, distinct_a2})
        self.assertTrue(all(not ({"content", "source_content_hash", "raw_text"} & set(item))
                            for item in listed.body["items"]))
        selection = self.storage.get_import_selection(self.user_id)
        self.assertEqual(set(selection["selected_import_ids"]), {accepted_a, accepted_b})
        self._drain_snapshots()
        snapshot = moon.get_moonphase(principal=self.principal)
        self.assertEqual(snapshot.status_code, 200)
        self.assertEqual(snapshot.body["status"], "completed")
        self.assertEqual(set(snapshot.body["selected_import_ids"]), {accepted_a, accepted_b})
        answered = moon.answer({"question": "morning walks"}, principal=self.principal)
        self.assertEqual(answered.status_code, 200)
        self.assertEqual(answered.body["status"], "answered", answered.body)
        self.assertEqual(set(answered.body["source_import_ids"]), {accepted_a, accepted_b})
        self._assert_grounded_evidence(
            answered, {accepted_a, accepted_b}, "I enjoy morning walks.", {
                accepted_a: {"kind": "unknown", "start": None, "end": None,
                             "precision": "unknown", "source_expression": None},
                accepted_b: fixture_b["source"]["messages"][0]["event_time"],
            },
        )
        unsupported = moon.answer({"question": "Tell me about kayaking."}, principal=self.principal)
        self.assertEqual(unsupported.body["status"], "abstained")
        excluded = self.storage.replace_import_selection(
            self.user_id, [accepted_b], expected_version=selection["selection_version"],
            idempotency_key="m8-exclude-a",
        )
        self.assertEqual(moon.get_moonphase(principal=self.principal).body["observations"], [])
        self._drain_snapshots()
        self.assertEqual(moon.get_moonphase(principal=self.principal).body["selected_import_ids"], [accepted_b])
        b_answer = moon.answer({"question": "morning walks"}, principal=self.principal)
        self.assertEqual(b_answer.body["status"], "answered")
        self.assertEqual(b_answer.body["source_import_ids"], [accepted_b])
        self._assert_grounded_evidence(
            b_answer, {accepted_b}, "I enjoy morning walks.", {
                accepted_b: fixture_b["source"]["messages"][0]["event_time"],
            },
        )
        emptied = self.storage.replace_import_selection(
            self.user_id, [], expected_version=excluded["selection_version"],
            idempotency_key="m8-empty",
        )
        self._drain_snapshots()
        empty_snapshot = moon.get_moonphase(principal=self.principal)
        self.assertEqual(empty_snapshot.body["status"], "completed")
        self.assertEqual(empty_snapshot.body["selected_import_ids"], [])
        self.assertEqual(empty_snapshot.body["observations"], [])
        readded = self.storage.replace_import_selection(
            self.user_id, [accepted_a, accepted_b], expected_version=emptied["selection_version"],
            idempotency_key="m8-reinclude",
        )
        self._drain_snapshots()
        self.assertEqual(
            moon.get_moonphase(principal=self.principal).body["selection_version"],
            readded["selection_version"],
        )
        self.assertEqual(set(moon.get_moonphase(principal=self.principal).body["selected_import_ids"]),
                         {accepted_a, accepted_b})

        # Two independent connections race the same expected version. Row
        # serialization permits one replacement and rejects the stale writer.
        race_version = self.storage.get_import_selection(self.user_id)["selection_version"]
        barrier = Barrier(2)

        def replace_from_race(import_id: str, key: str) -> tuple[str, str | None]:
            barrier.wait(timeout=10)
            try:
                result = self.storage.replace_import_selection(
                    self.user_id, [import_id], expected_version=race_version,
                    idempotency_key=key,
                )
                return "updated", str(result["selection_version"])
            except RecordConflict as error:
                return "conflict", str(error)

        with ThreadPoolExecutor(max_workers=2) as executor:
            race_results = list(executor.map(
                lambda args: replace_from_race(*args),
                ((accepted_a, "m8-race-a"), (accepted_b, "m8-race-b")),
            ))
        self.assertCountEqual([result[0] for result in race_results], ["updated", "conflict"])
        self.assertIn(("conflict", "SELECTION_VERSION_MISMATCH"), race_results)
        self._drain_snapshots()
        self.assertEqual(len(moon.get_moonphase(principal=self.principal).body["selected_import_ids"]), 1)

        # Permanent processing failure ends after this single attempt.
        permanent = self.app.post_import(
            archive_a, principal=self.principal, idempotency_key="m8-permanent-failure"
        )
        self.assertEqual(permanent.status_code, 202)
        permanent_import = permanent.body["source_import_id"]
        self.created_imports.append(permanent_import)
        permanent_job = self.storage.claim_next_job(self.user_id, "m8-synthetic-worker")
        self.assertEqual(permanent_job["source_import_id"], permanent_import)
        self.assertEqual(self.storage.finish_job(
            self.user_id, permanent_job["job_id"], permanent_job["lease_token"],
            outcome="permanent_failure", error_code="SYNTHETIC_PERMANENT_FAILURE",
        ), "terminal_failed")
        self.assertEqual(
            self.storage.get_import_status(self.user_id, permanent_import)["job_state_counts"]["terminal_failed"],
            1,
        )
        self.assertIsNone(self.storage.claim_next_job(self.user_id, "m8-synthetic-worker"))

        # Start tenant-wide deletion while a new import job is queued.
        queued = self.app.post_import(
            archive_a, principal=self.principal, idempotency_key="m8-before-tenant-delete"
        )
        self.assertEqual(queued.status_code, 202)
        self.created_imports.append(queued.body["source_import_id"])
        deletion = DataLifecycleApplication(storage=self.storage, consent_verifier=object())
        pending = deletion.delete_data(principal=self.principal, idempotency_key="m8-delete-all")
        self.deletion_pending = pending.status_code == 202
        self.assertEqual(pending.status_code, 202)
        self.assertEqual(pending.body["state"], "pending")
        self.assertEqual(moon.list_imports(principal=self.principal).status_code, 404)
        self.assertEqual(moon.get_moonphase(principal=self.principal).status_code, 404)
        self.assertEqual(moon.answer({"question": "What helps me feel calm?"}, principal=self.principal).status_code, 404)
        with self.assertRaisesRegex(RecordConflict, "TENANT_DATA_DISABLED"):
            self.storage.claim_next_job(self.user_id, "m8-synthetic-worker")

        # Test-fixture-only NOT_FOUND results stand in for non-PostgreSQL stores
        # in this isolated synthetic database; they are not provider/backup proof.
        stores = ("live_index_cache", "object_versions", "provider_copies", "backups")
        for store in stores[:-1]:
            self.assertFalse(self.storage.complete_tenant_deletion_store(
                self.user_id, store, evidence_ref=f"evidence:{store}:synthetic-none",
                result_code="NOT_FOUND",
            ))
        self.assertTrue(self.storage.complete_tenant_deletion_store(
            self.user_id, stores[-1], evidence_ref=f"evidence:{stores[-1]}:synthetic-none",
            result_code="NOT_FOUND",
        ))
        self.deletion_pending = False
        with self.assertRaisesRegex(RecordConflict, "TENANT_DATA_DISABLED"):
            self.storage.claim_next_job(self.user_id, "m8-synthetic-worker")
        self.assertEqual(moon.list_imports(principal=self.principal).status_code, 404)
        with psycopg.connect(DATABASE_URL) as connection:
            connection.execute("SELECT set_config('eidos.tenant_id', %s, true)", (self.user_id,))
            for table in (
                "source_imports", "messages", "message_content_parts",
                "message_source_time_sidecars", "extraction_runs", "extraction_run_inputs",
                "observation_candidates", "evidence_spans", "user_annotations",
                "user_annotation_evidence_spans",
                "tenant_aggregation_outbox", "tenant_aggregation_snapshots",
                "tenant_import_selection_members", "tenant_import_selection_requests",
                "tenant_import_selections",
            ):
                self.assertEqual(connection.execute(
                    f"SELECT count(*) FROM {table} WHERE user_id=%s", (self.user_id,),
                ).fetchone()[0], 0)
            self.assertEqual(connection.execute(
                "SELECT count(*) FROM tenant_aggregation_snapshots "
                "WHERE user_id=%s AND cardinality(selected_import_ids)>0", (self.user_id,),
            ).fetchone()[0], 0)


if __name__ == "__main__":
    unittest.main()
