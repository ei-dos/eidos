"""Disposable-PostgreSQL acceptance for synthetic multi-import selection."""

from __future__ import annotations

import copy
import json
import os
import unittest
from pathlib import Path
from urllib.parse import urlsplit

import psycopg

from eidos.api.moonphase import MoonphaseApplication
from eidos.ingestion.synthetic import _message_digest
from eidos.ingestion.synthetic_import_coordinator import TrustedPrincipal
from eidos.ingestion.synthetic_import_coordinator import _uuid7
from eidos.worker.m4_synthetic_path import process_m4_synthetic_journey
from eidos.storage import CanonicalStorage, RecordConflict, StorageValidationError
from eidos.storage.migrations import apply_migrations
from eidos.worker.moonphase_snapshots import process_moonphase_snapshot


ROOT = Path(__file__).resolve().parents[2]
FIXTURE_PATH = ROOT / "evals/fixtures/vertical-slice-synthetic-v1.json"
M4_FIXTURE_PATH = ROOT / "evals/fixtures/m4-synthetic-journey-v1.json"
ULM_FIXTURE_PATH = ROOT / "evals/fixtures/ulm-synthetic-v1.json"
DATABASE_URL = os.environ.get("V02_SYNTHETIC_DATABASE_URL")


def _load_records(user_id: str) -> dict:
    fixture = json.loads(FIXTURE_PATH.read_text(encoding="utf-8"))
    records = copy.deepcopy(fixture["expected_records"])
    records["source_import"]["user_id"] = user_id
    for entity in ("messages", "observation_candidates", "evidence_spans"):
        for record in records[entity]:
            record["user_id"] = user_id
    records["extraction_run"]["user_id"] = user_id
    return records


def _require_disposable_database(database_url: str) -> None:
    parsed = urlsplit(database_url)
    database_name = parsed.path.rsplit("/", 1)[-1]
    if (
        parsed.hostname not in {"127.0.0.1", "localhost", "::1"}
        or not database_name.endswith("_synthetic")
        or parsed.port == 5432
    ):
        raise RuntimeError("V02_TEST_DATABASE_MUST_BE_LOOPBACK_DISPOSABLE_SYNTHETIC")


@unittest.skipUnless(DATABASE_URL, "V02_SYNTHETIC_DATABASE_URL is not configured")
class MultiImportSelectionPostgresTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        _require_disposable_database(DATABASE_URL)
        apply_migrations(DATABASE_URL)

    def setUp(self) -> None:
        self.user_id = f"v02-selection-test-{_uuid7()}"
        self.other_user_id = f"v02-selection-other-{_uuid7()}"
        self.records = _load_records(self.user_id)
        self.storage = CanonicalStorage(DATABASE_URL)
        self.imports: list[str] = []

    def tearDown(self) -> None:
        with psycopg.connect(DATABASE_URL) as connection:
            with connection.transaction():
                for tenant_id in (self.user_id, self.other_user_id):
                    for table in (
                        "tenant_import_selection_requests",
                        "tenant_import_selection_members",
                        "tenant_aggregation_outbox",
                        "tenant_aggregation_snapshots",
                        "tenant_import_selections",
                        "user_annotation_evidence_spans",
                        "user_annotations",
                        "evidence_spans",
                        "observation_candidates",
                        "extraction_run_inputs",
                        "extraction_runs",
                        "message_source_time_sidecars",
                        "message_content_parts",
                        "messages",
                        "source_imports",
                        "tenant_lifecycle_controls",
                    ):
                        connection.execute(f"DELETE FROM {table} WHERE user_id = %s", (tenant_id,))
                connection.execute(
                    "ALTER TABLE evidence_spans VALIDATE CONSTRAINT "
                    "evidence_direct_attribution_disabled_until_trusted_source"
                )

    def _seed_pre_reviewed_synthetic_import(self, index: int) -> str:
        """Persist one checked-in synthetic example as pre-reviewed test evidence.

        The migration intentionally disables direct-evidence labels until a
        trusted review source exists. This helper temporarily relaxes that
        constraint only in the disposable test database; application ingestion
        and runtime never call this path.
        """
        records = copy.deepcopy(self.records)
        source = json.loads(M4_FIXTURE_PATH.read_text(encoding="utf-8"))
        registry = json.loads(ULM_FIXTURE_PATH.read_text(encoding="utf-8"))
        if source.get("fixture_status") != "synthetic_only":
            raise RuntimeError("PRE_REVIEWED_SYNTHETIC_FIXTURE_REQUIRED")
        journey = process_m4_synthetic_journey(source, registry)["pdm_observation"]
        source_import = records["source_import"]
        source_import_id = _uuid7()
        source_import.update(
            source_import_id=source_import_id,
            status="processing",
            source_locator=f"fixture://v02/pre-reviewed-synthetic-{index}",
        )
        self.storage.create_source_import(self.user_id, source_import)

        message = records["messages"][0]
        message_id = _uuid7()
        content_part_id = _uuid7()
        message.update(
            message_id=message_id,
            source_import_id=source_import_id,
            conversation_id=f"synthetic-v02-conversation-{index}",
            source_message_id=f"synthetic-v02-message-{index}",
        )
        message["source_record_locator"].update(
            conversation_id=message["conversation_id"], record_index=index
        )
        message["content_parts"][0].update(
            content_part_id=content_part_id,
            text=source["message"]["text"],
        )
        message["provenance"].update(
            source_locator=source_import["source_locator"], record_index=index
        )
        message["content_digest"] = _message_digest(
            message["original_role"], message["sequence"], message["content_parts"]
        )
        self.storage.create_message(self.user_id, message)

        run = records["extraction_run"]
        run_id = _uuid7()
        run.update(extraction_run_id=run_id, source_import_id=source_import_id,
                   input_message_ids=[message_id])
        run["idempotency_key"].update(
            source_import_id=source_import_id, input_message_ids=[message_id]
        )
        self.storage.create_or_get_extraction_run(self.user_id, run)

        candidate = records["observation_candidates"][0]
        candidate_id = _uuid7()
        candidate.update(
            observation_candidate_id=candidate_id,
            source_import_id=source_import_id,
            extraction_run_id=run_id,
            dimension_id=journey["dimension_id"],
            claim=journey["claim"],
            event_time=journey["event_time"],
        )
        self.storage.create_observation_candidate(self.user_id, candidate)

        evidence = records["evidence_spans"][0]
        evidence_id = _uuid7()
        exact_text = message["content_parts"][0]["text"]
        fixture_evidence = journey["evidence"]
        evidence.update(
            evidence_span_id=evidence_id,
            source_import_id=source_import_id,
            observation_candidate_id=candidate_id,
            message_id=message_id,
            content_part_id=content_part_id,
            start_offset=fixture_evidence["start_offset"],
            end_offset=fixture_evidence["end_offset"],
            attribution={
                "start_offset": fixture_evidence["start_offset"],
                "end_offset": fixture_evidence["end_offset"],
                "role": "user",
                "kind": "user_authored",
                "adoption": "explicit",
                "adoption_scope": "surrounding_user_span",
            },
        )
        self.storage.create_evidence_span(self.user_id, evidence)
        self.assertEqual(
            self.storage.get_observation_candidate(self.user_id, candidate_id)["candidate_status"],
            "quarantined",
            "ordinary unverified evidence must stay quarantined",
        )

        with psycopg.connect(DATABASE_URL) as connection:
            with connection.transaction():
                connection.execute(
                    "ALTER TABLE evidence_spans DROP CONSTRAINT "
                    "evidence_direct_attribution_disabled_until_trusted_source"
                )
                connection.execute(
                    """UPDATE evidence_spans SET validation_status='valid',
                       attribution_status='direct_evidence', attribution_reason='USER_AUTHORED_SPAN',
                       label_verification='verified'
                       WHERE user_id=%s AND evidence_span_id=%s""",
                    (self.user_id, evidence_id),
                )
                connection.execute(
                    """UPDATE observation_candidates SET candidate_status='evidence_validated'
                       WHERE user_id=%s AND observation_candidate_id=%s""",
                    (self.user_id, candidate_id),
                )
                connection.execute(
                    "ALTER TABLE evidence_spans ADD CONSTRAINT "
                    "evidence_direct_attribution_disabled_until_trusted_source "
                    "CHECK (attribution_status <> 'direct_evidence') NOT VALID"
                )
                connection.execute(
                    """UPDATE source_imports SET status='completed'
                       WHERE user_id=%s AND source_import_id=%s""",
                    (self.user_id, source_import_id),
                )
        self.imports.append(source_import_id)
        return source_import_id

    def _drain_snapshot_outbox(self) -> None:
        while process_moonphase_snapshot(self.storage, self.user_id, "v02-test-worker") is not None:
            pass

    def test_cumulative_selection_replay_expiry_and_delete_fences(self) -> None:
        first = self._seed_pre_reviewed_synthetic_import(1)
        # Only the explicit pre-reviewed test fixture path qualifies for inclusion.
        self.assertEqual(self.storage.get_import_selection(self.user_id)["selected_import_ids"], [first])
        second = self._seed_pre_reviewed_synthetic_import(2)
        initial_selection = self.storage.get_import_selection(self.user_id)
        self.assertEqual(set(initial_selection["selected_import_ids"]), {first, second})
        self._drain_snapshot_outbox()
        combined = self.storage.get_moonphase_snapshot(self.user_id)
        self.assertEqual(combined["status"], "completed")
        self.assertEqual(len(combined["observations"]), 2)
        self.assertEqual(
            {item["source_import_id"] for item in combined["observations"]}, {first, second}
        )
        answer = MoonphaseApplication(storage=self.storage).answer(
            {"question": "morning walks"},
            principal=TrustedPrincipal(self.user_id, True),
        )
        self.assertEqual(answer.status_code, 200)
        self.assertEqual(answer.body["status"], "answered")
        self.assertEqual(set(answer.body["source_import_ids"]), {first, second})
        self.assertEqual(
            {item["exact_text"] for item in answer.body["evidence"]}, {"I enjoy morning walks."}
        )
        unchanged = self.storage.replace_import_selection(
            self.user_id, sorted([first, second]),
            expected_version=combined["selection_version"], idempotency_key="v02-unchanged-set",
        )
        self.assertEqual(unchanged["status"], "completed")
        self.assertEqual(unchanged["selection_version"], combined["selection_version"])
        self.assertEqual(unchanged["snapshot_version"], combined["snapshot_version"])

        excluded = self.storage.replace_import_selection(
            self.user_id, [second], expected_version=combined["selection_version"],
            idempotency_key="v02-exclude-first",
        )
        self.assertEqual(self.storage.get_moonphase_snapshot(self.user_id)["observations"], [])
        self._drain_snapshot_outbox()
        second_only = self.storage.get_moonphase_snapshot(self.user_id)
        self.assertEqual([item["source_import_id"] for item in second_only["observations"]], [second])
        replay = self.storage.replace_import_selection(
            self.user_id, [second], expected_version=combined["selection_version"],
            idempotency_key="v02-exclude-first",
        )
        self.assertTrue(replay["replayed"])
        self.assertEqual(replay["snapshot_version"], excluded["snapshot_version"])
        with self.assertRaisesRegex(RecordConflict, "IDEMPOTENCY_KEY_REUSED_WITH_DIFFERENT_REQUEST"):
            self.storage.replace_import_selection(
                self.user_id, [], expected_version=combined["selection_version"],
                idempotency_key="v02-exclude-first",
            )

        restored = self.storage.replace_import_selection(
            self.user_id, [first, second], expected_version=excluded["selection_version"],
            idempotency_key="v02-reinclude-both",
        )
        self._drain_snapshot_outbox()
        self.assertEqual(len(self.storage.get_moonphase_snapshot(self.user_id)["observations"]), 2)

        with psycopg.connect(DATABASE_URL) as connection:
            with connection.transaction():
                connection.execute("ALTER TABLE source_imports DISABLE TRIGGER source_import_lifecycle_guard")
                connection.execute(
                    """UPDATE source_imports SET accepted_at=clock_timestamp()-interval '2 years'
                       WHERE user_id=%s AND source_import_id=%s""", (self.user_id, first),
                )
                connection.execute("ALTER TABLE source_imports ENABLE TRIGGER source_import_lifecycle_guard")
        after_expiry = self.storage.get_import_selection(self.user_id)
        self.assertEqual(after_expiry["selected_import_ids"], [second])
        with self.assertRaisesRegex(RecordConflict, "IDEMPOTENCY_KEY_REUSED_WITH_DIFFERENT_REQUEST"):
            self.storage.replace_import_selection(
                self.user_id, [second], expected_version=restored["selection_version"],
                idempotency_key="v02-reinclude-both",
            )
        self._drain_snapshot_outbox()
        expired_snapshot = self.storage.get_moonphase_snapshot(self.user_id)
        self.assertEqual([item["source_import_id"] for item in expired_snapshot["observations"]], [second])
        with psycopg.connect(DATABASE_URL) as connection:
            remaining_refs = connection.execute(
                """SELECT count(*) FROM tenant_aggregation_snapshots
                   WHERE user_id=%s AND %s::uuid=ANY(selected_import_ids)""",
                (self.user_id, first),
            ).fetchone()[0]
        self.assertEqual(remaining_refs, 0)

        self.storage.request_source_import_deletion(self.user_id, second)
        deletion_fenced = self.storage.get_moonphase_snapshot(self.user_id)
        self.assertEqual(deletion_fenced["observations"], [])
        self.assertNotIn(second, deletion_fenced["selected_import_ids"])
        self.assertGreater(deletion_fenced["selection_version"], restored["selection_version"])
        with self.assertRaisesRegex(RecordConflict, "IDEMPOTENCY_KEY_REUSED_WITH_DIFFERENT_REQUEST"):
            self.storage.replace_import_selection(
                self.user_id, [], expected_version=restored["selection_version"],
                idempotency_key="v02-reinclude-both",
            )


if __name__ == "__main__":
    unittest.main()
