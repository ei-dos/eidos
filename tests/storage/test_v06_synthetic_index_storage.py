"""Disposable PostgreSQL checks for conditional synthetic index storage."""

from __future__ import annotations

import hashlib
import os
import unittest
from pathlib import Path
from urllib.parse import urlsplit
from uuid import uuid4

import psycopg

from eidos.dataset.contracts import SourceLocator
from eidos.dataset.sources import parse_synthetic_source_record
from eidos.retrieval.v06_corpus import (
    CORPUS_RECORD_SCHEMA_VERSION,
    CorpusRecord,
    CorpusSourceSpan,
    map_synthetic_source_record,
)
from eidos.retrieval.v06_corpus_manifest import build_synthetic_corpus_manifest
from eidos.retrieval.v06_exact_term_response import adapt_exact_term_lookup
from eidos.retrieval.v06_index_lineage import IndexLineageSpec
from eidos.storage import CanonicalStorage
from eidos.storage.migrations import apply_migrations


DATABASE_URL = os.environ.get("V02_SYNTHETIC_DATABASE_URL")
EXPECTED_DATABASE_PREFIX = "eidos_v06_index_"


def _require_disposable_database(database_url: str) -> None:
    parsed = urlsplit(database_url)
    database_name = parsed.path.rsplit("/", 1)[-1]
    if (
        parsed.scheme not in {"postgres", "postgresql"}
        or parsed.hostname not in {"127.0.0.1", "localhost", "::1"}
        or parsed.port in {None, 5432}
        or not database_name.startswith(EXPECTED_DATABASE_PREFIX)
        or not database_name.endswith("_synthetic")
    ):
        raise RuntimeError("V06_INDEX_TEST_DATABASE_MUST_BE_LOOPBACK_DISPOSABLE_SYNTHETIC")


def _record(source_record_id: str, term: str, *, source_time: str | None = None) -> CorpusRecord:
    text = f"synthetic {term} example"
    start = len("synthetic ")
    end = start + len(term)
    return CorpusRecord(
        corpus_record_id=f"corpus-{source_record_id}",
        schema_version=CORPUS_RECORD_SCHEMA_VERSION,
        candidate_status="synthetic_conditional",
        source_locator=SourceLocator(
            source_record_id=source_record_id,
            conversation_group_id=f"group-{source_record_id}",
            message_id=f"message-{source_record_id}",
            content_part_id=f"part-{source_record_id}",
            message_ordinal=2,
            role="user",
            source_time=source_time,
        ),
        source_time_status="provided" if source_time is not None else "unknown",
        text=text,
        source_span=CorpusSourceSpan(
            start_offset=start,
            end_offset=end,
            text_sha256=hashlib.sha256(text.encode("utf-8")).hexdigest(),
        ),
    )


def _spec(
    config_sha256: str = "b" * 64,
    corpus_manifest_sha256: str = "0" * 64,
) -> IndexLineageSpec:
    return IndexLineageSpec(
        source_release_ref_id="synthetic-release-ref",
        corpus_manifest_sha256=corpus_manifest_sha256,
        index_ref_id="synthetic-index-ref",
        index_config_ref_id="synthetic-config-ref",
        index_config_sha256=config_sha256,
        locale_filter=None,
        filter_ref_ids=("synthetic-filter-ref",),
    )


@unittest.skipUnless(DATABASE_URL, "V02_SYNTHETIC_DATABASE_URL is not configured")
class V06SyntheticIndexPostgresTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        _require_disposable_database(DATABASE_URL)
        apply_migrations(DATABASE_URL)
        with psycopg.connect(DATABASE_URL) as connection:
            database_name, address, port = connection.execute(
                "SELECT current_database(), inet_server_addr(), inet_server_port()"
            ).fetchone()
            if (
                not database_name.startswith(EXPECTED_DATABASE_PREFIX)
                or not database_name.endswith("_synthetic")
                or str(address) not in {"127.0.0.1", "::1"}
                or port == 5432
            ):
                raise RuntimeError("V06_INDEX_TEST_DATABASE_TARGET_MISMATCH")

    def setUp(self) -> None:
        self.user_id = f"v06-index-test-{uuid4()}"
        self.storage = CanonicalStorage(DATABASE_URL)

    def tearDown(self) -> None:
        with psycopg.connect(DATABASE_URL) as connection:
            with connection.transaction():
                connection.execute(
                    "SELECT set_config('eidos.tenant_id', %s, true)",
                    (self.user_id,),
                )
                connection.execute(
                    "DELETE FROM tenant_lifecycle_controls WHERE user_id = %s",
                    (self.user_id,),
                )

    def _active(self) -> dict:
        return self.storage.get_v06_synthetic_index_snapshot(
            self.user_id,
            "synthetic-index-ref",
        )

    def test_create_replay_and_exact_source_lineage_are_deterministic(self) -> None:
        record = _record("source-a", "cooking")
        first = self.storage.replace_v06_synthetic_index_snapshot(
            self.user_id,
            (record,),
            _spec(),
        )
        replay = self.storage.replace_v06_synthetic_index_snapshot(
            self.user_id,
            (record,),
            _spec(),
        )
        snapshot = self._active()

        self.assertTrue(first["changed"])
        self.assertFalse(replay["changed"])
        self.assertEqual(first["active_index_identity_id"], replay["active_index_identity_id"])
        self.assertEqual(first["entry_count"], 1)
        self.assertEqual(snapshot["preparation_status"], "PREPARATION_ONLY")
        self.assertFalse(snapshot["runnable"])
        entry = snapshot["entries"][0]
        self.assertEqual(entry["source_record_id"], "source-a")
        self.assertEqual(entry["message_id"], "message-source-a")
        self.assertEqual(entry["content_part_id"], "part-source-a")
        self.assertEqual(entry["role"], "user")
        self.assertEqual((entry["start_offset"], entry["end_offset"]), (10, 17))
        self.assertEqual(entry["source_text_sha256"], hashlib.sha256(record.text.encode()).hexdigest())
        self.assertEqual(entry["span_sha256"], hashlib.sha256(b"cooking").hexdigest())
        self.assertEqual(entry["source_time"], None)
        self.assertEqual(entry["source_time_status"], "unknown")
        self.assertNotIn("cooking", repr(snapshot))

        with psycopg.connect(DATABASE_URL) as connection:
            with connection.transaction():
                connection.execute("SELECT set_config('eidos.tenant_id', %s, true)", (self.user_id,))
                self.assertEqual(connection.execute(
                    "SELECT count(*) FROM v06_synthetic_index_generations WHERE user_id=%s AND active",
                    (self.user_id,),
                ).fetchone()[0], 1)
                self.assertEqual(connection.execute(
                    "SELECT count(*) FROM v06_synthetic_index_entries WHERE user_id=%s",
                    (self.user_id,),
                ).fetchone()[0], 1)

    def test_changed_input_or_config_replaces_active_generation(self) -> None:
        original = _record("source-a", "cooking")
        first = self.storage.replace_v06_synthetic_index_snapshot(
            self.user_id,
            (original,),
            _spec(),
        )
        changed_input = _record("source-a", "baking")
        second = self.storage.replace_v06_synthetic_index_snapshot(
            self.user_id,
            (changed_input,),
            _spec(),
        )
        third = self.storage.replace_v06_synthetic_index_snapshot(
            self.user_id,
            (changed_input,),
            _spec("c" * 64),
        )
        snapshot = self._active()

        self.assertNotEqual(first["active_index_identity_id"], second["active_index_identity_id"])
        self.assertNotEqual(second["active_index_identity_id"], third["active_index_identity_id"])
        self.assertEqual(snapshot["index_identity_id"], third["active_index_identity_id"])
        self.assertEqual(len(snapshot["entries"]), 1)
        self.assertEqual(snapshot["entries"][0]["span_sha256"], hashlib.sha256(b"baking").hexdigest())
        self.assertEqual(snapshot["entries"][0]["source_record_id"], "source-a")
        with psycopg.connect(DATABASE_URL) as connection:
            with connection.transaction():
                connection.execute("SELECT set_config('eidos.tenant_id', %s, true)", (self.user_id,))
                active_count, generation_count = connection.execute(
                    """SELECT count(*) FILTER (WHERE active), count(*)
                       FROM v06_synthetic_index_generations WHERE user_id=%s""",
                    (self.user_id,),
                ).fetchone()
                self.assertEqual(active_count, 1)
                self.assertEqual(generation_count, 3)

    def test_tombstone_removes_entries_and_stale_replay_cannot_resurrect(self) -> None:
        records = (
            _record("source-a", "cooking"),
            _record("source-b", "baking", source_time="2026-11-30T01:02:03Z"),
        )
        self.storage.replace_v06_synthetic_index_snapshot(self.user_id, records, _spec())
        deleted = self.storage.replace_v06_synthetic_index_snapshot(
            self.user_id,
            records,
            _spec(),
            delete_source_record_ids=("source-a",),
        )
        replay = self.storage.replace_v06_synthetic_index_snapshot(
            self.user_id,
            records,
            _spec(),
        )
        snapshot = self._active()

        self.assertEqual(deleted["deleted_entry_count"], 1)
        self.assertFalse(replay["changed"])
        self.assertEqual(len(snapshot["entries"]), 1)
        entry = snapshot["entries"][0]
        self.assertEqual(entry["source_record_id"], "source-b")
        self.assertEqual(entry["source_time"], "2026-11-30T01:02:03Z")
        self.assertEqual(entry["source_time_status"], "provided")
        self.assertEqual(
            self.storage.lookup_v06_synthetic_index_exact_term(
                self.user_id, "synthetic-index-ref", "cooking"
            )["abstention_reason"],
            "NO_EXACT_HIT",
        )
        surviving_lookup = self.storage.lookup_v06_synthetic_index_exact_term(
            self.user_id, "synthetic-index-ref", "baking"
        )
        self.assertEqual(surviving_lookup["lookup_status"], "EXACT_HIT")
        self.assertEqual(
            [match["source_record_id"] for match in surviving_lookup["matches"]],
            ["source-b"],
        )
        with psycopg.connect(DATABASE_URL) as connection:
            with connection.transaction():
                connection.execute("SELECT set_config('eidos.tenant_id', %s, true)", (self.user_id,))
                self.assertEqual(connection.execute(
                    """SELECT count(*) FROM v06_synthetic_index_entries
                       WHERE user_id=%s AND source_record_id='source-a'""",
                    (self.user_id,),
                ).fetchone()[0], 0)
                self.assertEqual(connection.execute(
                    """SELECT count(*) FROM v06_synthetic_index_source_tombstones
                       WHERE user_id=%s AND source_record_id='source-a'""",
                    (self.user_id,),
                ).fetchone()[0], 1)

    def test_lookup_uses_exact_bytes_returns_all_hits_and_abstains_on_miss(self) -> None:
        records = (
            _record("source-a", "cooking"),
            _record("source-b", "cooking", source_time="2026-11-30T01:02:03Z"),
            _record("source-c", "Cooking"),
        )
        self.storage.replace_v06_synthetic_index_snapshot(self.user_id, records, _spec())

        exact = self.storage.lookup_v06_synthetic_index_exact_term(
            self.user_id,
            "synthetic-index-ref",
            "cooking",
        )
        self.assertEqual(exact["lookup_status"], "EXACT_HIT")
        self.assertIsNone(exact["abstention_reason"])
        self.assertEqual(exact["index_preparation_status"], "PREPARATION_ONLY")
        self.assertEqual(exact["lookup_scope"], "LOCAL_SYNTHETIC_BASELINE")
        self.assertEqual(exact["evaluation_status"], "NOT_EVALUATED")
        self.assertEqual(exact["source_release_ref_id"], "synthetic-release-ref")
        self.assertEqual(len(exact["manifest_sha256"]), 64)
        self.assertEqual(
            [match["source_record_id"] for match in exact["matches"]],
            ["source-a", "source-b"],
        )
        self.assertEqual(
            (exact["matches"][0]["start_offset"], exact["matches"][0]["end_offset"]),
            (10, 17),
        )
        self.assertEqual(exact["matches"][0]["source_time"], None)
        self.assertEqual(exact["matches"][0]["source_time_status"], "unknown")
        self.assertEqual(
            (exact["matches"][1]["message_id"], exact["matches"][1]["content_part_id"]),
            ("message-source-b", "part-source-b"),
        )
        self.assertNotIn("cooking", repr(exact))

        case_exact = self.storage.lookup_v06_synthetic_index_exact_term(
            self.user_id,
            "synthetic-index-ref",
            "Cooking",
        )
        self.assertEqual(
            [match["source_record_id"] for match in case_exact["matches"]],
            ["source-c"],
        )

        for miss in ("cook", "cooking ", ""):
            with self.subTest(miss=miss):
                abstained = self.storage.lookup_v06_synthetic_index_exact_term(
                    self.user_id,
                    "synthetic-index-ref",
                    miss,
                )
                self.assertEqual(abstained["lookup_status"], "ABSTAIN")
                self.assertEqual(abstained["abstention_reason"], "NO_EXACT_HIT")
                self.assertEqual(abstained["matches"], [])

    def test_lookup_without_active_snapshot_abstains(self) -> None:
        result = self.storage.lookup_v06_synthetic_index_exact_term(
            self.user_id,
            "missing-index-ref",
            "cooking",
        )

        self.assertEqual(result["lookup_status"], "ABSTAIN")
        self.assertEqual(result["abstention_reason"], "NO_ACTIVE_INDEX")
        self.assertEqual(result["matches"], [])

    def test_repository_lookup_adapts_against_checked_in_synthetic_source(self) -> None:
        fixture_path = (
            Path(__file__).resolve().parents[2]
            / "evals/fixtures/v05/sources/m1-source-record-v1.json"
        )
        source_bytes = fixture_path.read_bytes()
        source_record = parse_synthetic_source_record(
            source_bytes,
            expected_sha256=hashlib.sha256(source_bytes).hexdigest(),
        )
        corpus_records = map_synthetic_source_record(source_record)
        user_record = next(record for record in corpus_records if record.source_locator.role == "user")
        corpus_manifest = build_synthetic_corpus_manifest(corpus_records)
        self.storage.replace_v06_synthetic_index_snapshot(
            self.user_id,
            corpus_records,
            _spec(corpus_manifest_sha256=corpus_manifest.sha256),
        )

        lookup_result = self.storage.lookup_v06_synthetic_index_exact_term(
            self.user_id,
            "synthetic-index-ref",
            user_record.text,
        )
        candidate_response = adapt_exact_term_lookup(
            user_record.text,
            lookup_result,
            corpus_records,
        )

        self.assertEqual(lookup_result["lookup_scope"], "LOCAL_SYNTHETIC_BASELINE")
        self.assertEqual(lookup_result["evaluation_status"], "NOT_EVALUATED")
        self.assertEqual(candidate_response["status"], "candidate_evidence")
        self.assertEqual(candidate_response["evaluation_status"], "NOT_EVALUATED")
        self.assertEqual(candidate_response["semantic_support"], "NOT_EVALUATED")
        self.assertFalse(candidate_response["final_answer_produced"])
        self.assertEqual(len(candidate_response["candidates"]), 1)
        candidate = candidate_response["candidates"][0]
        self.assertEqual(candidate["corpus_record_id"], user_record.corpus_record_id)
        self.assertEqual(candidate["source_record_id"], user_record.source_locator.source_record_id)
        self.assertEqual(candidate["message_id"], user_record.source_locator.message_id)
        self.assertEqual(candidate["content_part_id"], user_record.source_locator.content_part_id)
        self.assertEqual(candidate["exact_text"], user_record.text)
        self.assertEqual(candidate["source_time"], user_record.source_locator.source_time)
        self.assertEqual(candidate["source_time_status"], "provided")

    def test_delete_all_leaves_no_active_generation(self) -> None:
        record = _record("source-a", "cooking")
        self.storage.replace_v06_synthetic_index_snapshot(self.user_id, (record,), _spec())
        result = self.storage.replace_v06_synthetic_index_snapshot(
            self.user_id,
            (record,),
            _spec(),
            delete_source_record_ids=("source-a",),
        )

        self.assertEqual(result["state"], "empty")
        self.assertIsNone(self._active())


if __name__ == "__main__":
    unittest.main()
