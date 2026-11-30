"""Guarded PostgreSQL software-correctness checks for v0.6 lexical candidates."""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import unittest
from dataclasses import replace
from pathlib import Path
from urllib.parse import urlsplit
from unittest.mock import patch
from uuid import uuid4

import psycopg

from eidos.dataset.sources import SourceMessage, SourceRecord
from eidos.retrieval.v06_corpus import map_synthetic_source_record
from eidos.retrieval.v06_corpus_manifest import build_synthetic_corpus_manifest
from eidos.retrieval.v06_index_lineage import IndexLineageSpec
from eidos.retrieval.v06_postgres_lexical_candidates import (
    retrieve_postgres_lexical_candidates,
)
from eidos.storage import CanonicalStorage
from eidos.storage.migrations import apply_migrations
from scripts.v06.build_grounded_answer_preview_data import INDEX_CONFIG


DATABASE_URL = os.environ.get("V02_SYNTHETIC_DATABASE_URL")
CLUSTER_PID = os.environ.get("EIDOS_V06_M6_CLUSTER_PID")
EXPECTED_PORT = 55448
EXPECTED_DATABASE_PREFIX = "eidos_v06_m6_lexical_"
SOURCE_PATH = (
    Path(__file__).resolve().parents[2]
    / "evals/fixtures/m4-synthetic-journey-v1.json"
)


def _checked_in_records():
    fixture_bytes = SOURCE_PATH.read_bytes()
    fixture = json.loads(fixture_bytes)
    if (
        fixture.get("fixture_status") != "synthetic_only"
        or not isinstance(fixture.get("message"), dict)
    ):
        raise AssertionError("CHECKED_IN_SYNTHETIC_FIXTURE_REQUIRED")
    message = fixture["message"]
    source = SourceRecord(
        source_record_id=fixture["fixture_id"],
        conversation_group_id=fixture["fixture_id"],
        messages=(SourceMessage(
            message_id=message["id"],
            content_part_id=message["content_part_id"],
            message_ordinal=0,
            role=message["role"],
            locale=None,
            source_time=None,
            text=message["text"],
        ),),
    )
    return map_synthetic_source_record(source), fixture


def _lineage(records, index_ref_id):
    corpus_manifest = build_synthetic_corpus_manifest(records)
    return IndexLineageSpec(
        source_release_ref_id="m4-synthetic-morning-walk-v1",
        corpus_manifest_sha256=corpus_manifest.sha256,
        index_ref_id=index_ref_id,
        index_config_ref_id="exact-source-span-no-normalization-v1",
        index_config_sha256=hashlib.sha256(INDEX_CONFIG).hexdigest(),
        locale_filter=None,
        filter_ref_ids=(),
    )


def _validate_database_target(database_url: str, expected_pid: int) -> None:
    parsed = urlsplit(database_url)
    name = parsed.path.rsplit("/", 1)[-1]
    if (
        parsed.scheme not in {"postgres", "postgresql"}
        or parsed.hostname != "127.0.0.1"
        or parsed.port != EXPECTED_PORT
        or parsed.username != "eidos_test"
        or parsed.password is not None
        or parsed.query
        or parsed.fragment
        or "?" in database_url
        or "#" in database_url
        or not name.startswith(EXPECTED_DATABASE_PREFIX)
        or not name.endswith("_synthetic")
        or expected_pid < 2
    ):
        raise RuntimeError("V06_M6_TEST_DATABASE_TARGET_NOT_ALLOWED")
    try:
        result = subprocess.run(
            ["lsof", "-nP", f"-iTCP:{EXPECTED_PORT}", "-sTCP:LISTEN", "-t"],
            check=True,
            capture_output=True,
            text=True,
            timeout=3,
        )
    except (OSError, subprocess.SubprocessError):
        raise RuntimeError("V06_M6_TEST_CLUSTER_OWNER_UNVERIFIED") from None
    pids = {line.strip() for line in result.stdout.splitlines() if line.strip().isdigit()}
    if pids != {str(expected_pid)}:
        raise RuntimeError("V06_M6_TEST_CLUSTER_OWNER_MISMATCH")


class V06LexicalFilterPreflightTests(unittest.TestCase):
    def test_mixed_source_imports_abstain_without_storage_access(self) -> None:
        records, _ = _checked_in_records()
        second_locator = replace(
            records[0].source_locator,
            source_record_id="second-synthetic-source",
        )
        mixed_records = (records[0], replace(records[0], source_locator=second_locator))

        class NoStorageAccess:
            def __getattr__(self, name):
                raise AssertionError("STORAGE_MUST_NOT_BE_ACCESSED")

        response = retrieve_postgres_lexical_candidates(
            NoStorageAccess(),
            "synthetic-test-tenant",
            "synthetic-index-ref",
            mixed_records,
            query="enjoy",
            query_ref_id="fixed-m4-software-smoke-v1",
        )
        self.assertEqual(response["status"], "abstained")
        self.assertEqual(response["abstention_reason"], "MULTIPLE_SOURCE_IMPORTS")
        self.assertEqual(response["candidates"], [])

    def test_unsupported_filter_abstains_without_storage_access(self) -> None:
        class NoStorageAccess:
            def __getattr__(self, name):
                raise AssertionError("STORAGE_MUST_NOT_BE_ACCESSED")

        response = retrieve_postgres_lexical_candidates(
            NoStorageAccess(),
            "synthetic-test-tenant",
            "synthetic-index-ref",
            (),
            query="private query should not be returned",
            query_ref_id="fixed-m4-software-smoke-v1",
            filters={"event_time": "unknown"},
        )
        self.assertEqual(response["status"], "abstained")
        self.assertEqual(response["abstention_reason"], "UNSUPPORTED_FILTER")
        self.assertNotIn("private query should not be returned", json.dumps(response))


@unittest.skipUnless(
    DATABASE_URL and CLUSTER_PID,
    "owned disposable v0.6 synthetic PostgreSQL target is not configured",
)
class V06PostgresLexicalCandidateTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        _validate_database_target(DATABASE_URL, int(CLUSTER_PID))
        apply_migrations(DATABASE_URL)
        with psycopg.connect(DATABASE_URL) as connection:
            database_name, host, port = connection.execute(
                "SELECT current_database(), host(inet_server_addr()), inet_server_port()"
            ).fetchone()
        expected_name = urlsplit(DATABASE_URL).path.rsplit("/", 1)[-1]
        if (database_name, host, port) != (expected_name, "127.0.0.1", EXPECTED_PORT):
            raise RuntimeError("V06_M6_TEST_DATABASE_TARGET_MISMATCH")

    def setUp(self) -> None:
        self.user_id = f"v06-m6-lexical-{uuid4()}"
        self.index_ref_id = "v06-m6-postgres-lexical-smoke"
        self.storage = CanonicalStorage(DATABASE_URL)
        self.records, self.fixture = _checked_in_records()
        self.storage.replace_v06_synthetic_index_snapshot(
            self.user_id,
            self.records,
            _lineage(self.records, self.index_ref_id),
        )

    def tearDown(self) -> None:
        with psycopg.connect(DATABASE_URL) as connection:
            with connection.transaction():
                connection.execute("SELECT set_config('eidos.tenant_id', %s, true)", (self.user_id,))
                connection.execute(
                    "DELETE FROM tenant_lifecycle_controls WHERE user_id = %s",
                    (self.user_id,),
                )

    def _lookup(self, query: str, **kwargs):
        return retrieve_postgres_lexical_candidates(
            self.storage,
            self.user_id,
            self.index_ref_id,
            self.records,
            query=query,
            query_ref_id="fixed-m4-software-smoke-v1",
            **kwargs,
        )

    def test_postgres_lexical_hit_is_source_bound_and_reproducible(self) -> None:
        first = self._lookup("enjoy")
        replay = self._lookup("enjoy")
        self.assertEqual(first, replay)
        self.assertEqual(first["status"], "candidate_evidence")
        self.assertEqual(first["evaluation_status"], "NOT_EVALUATED")
        self.assertEqual(first["semantic_support"], "NOT_EVALUATED")
        self.assertFalse(first["final_answer_produced"])
        self.assertEqual(first["identity"]["query_ref_id"], "fixed-m4-software-smoke-v1")
        self.assertEqual(len(first["identity"]["query_sha256"]), 64)
        self.assertEqual(
            first["identity"]["index_config_ref_id"],
            "exact-source-span-no-normalization-v1",
        )
        self.assertEqual(len(first["identity"]["index_config_sha256"]), 64)
        self.assertEqual(len(first["identity"]["query_config_sha256"]), 64)
        candidate = first["candidates"][0]
        self.assertEqual(candidate["source_record_id"], self.fixture["fixture_id"])
        self.assertEqual(candidate["message_id"], self.fixture["message"]["id"])
        self.assertEqual(candidate["content_part_id"], self.fixture["message"]["content_part_id"])
        self.assertEqual(candidate["role"], "user")
        self.assertEqual((candidate["start_offset"], candidate["end_offset"]), (0, len(self.fixture["message"]["text"])))
        self.assertEqual(candidate["source_time"], None)
        self.assertEqual(candidate["source_time_status"], "unknown")
        self.assertEqual(candidate["source_binding"], "VERIFIED_AGAINST_PROVIDED_CORPUS_RECORD_BYTES")
        serialized = json.dumps(first, sort_keys=True)
        self.assertNotIn(self.fixture["message"]["text"], serialized)
        self.assertNotIn("enjoy", serialized)

    def test_filters_scope_candidates_and_unknown_time_abstains(self) -> None:
        locator = self.records[0].source_locator
        filtered = self._lookup("enjoy", filters={"message_id": locator.message_id})
        wrong_scope = self._lookup("enjoy", filters={"source_record_id": "other-source"})
        unknown_time = self._lookup("enjoy", requires_source_time=True)
        self.assertEqual(filtered["status"], "candidate_evidence")
        self.assertEqual(wrong_scope["status"], "abstained")
        self.assertEqual(wrong_scope["abstention_reason"], "NO_LEXICAL_HIT")
        self.assertEqual(unknown_time["status"], "abstained")
        self.assertEqual(unknown_time["abstention_reason"], "UNKNOWN_SOURCE_TIME")
        self.assertEqual(unknown_time["candidates"], [])

    def test_explicit_source_time_filter_fallback_requires_same_generation_hit(self) -> None:
        requested_time = "2025-02-03T09:00:00+09:00"

        # The checked-in M4 record has an unknown source time. The filtered
        # lookup misses it, but the adapter's diagnostic lookup must find the
        # lexical hit in the same indexed generation before reporting why the
        # requested time cannot be verified.
        unknown_time_hit = self._lookup(
            "enjoy", filters={"source_time": requested_time}
        )
        self.assertEqual(unknown_time_hit["status"], "abstained")
        self.assertEqual(unknown_time_hit["abstention_reason"], "UNKNOWN_SOURCE_TIME")
        self.assertEqual(unknown_time_hit["candidates"], [])

        # A true lexical no-hit must not be upgraded merely because its source
        # time is unknown.
        no_lexical_hit = self._lookup(
            "kayak", filters={"source_time": requested_time}
        )
        self.assertEqual(no_lexical_hit["status"], "abstained")
        self.assertEqual(no_lexical_hit["abstention_reason"], "NO_LEXICAL_HIT")
        self.assertEqual(no_lexical_hit["candidates"], [])

        # Re-index the same checked-in synthetic text with only its source-time
        # metadata made known. A different requested time is a known mismatch,
        # not an unknown-time hit.
        known_time = "2025-02-03T08:00:00+09:00"
        known_locator = replace(self.records[0].source_locator, source_time=known_time)
        known_record = replace(
            self.records[0],
            source_locator=known_locator,
            source_time_status="provided",
        )
        known_records = (known_record,)
        known_index_ref_id = f"{self.index_ref_id}-known-time"
        self.storage.replace_v06_synthetic_index_snapshot(
            self.user_id,
            known_records,
            _lineage(known_records, known_index_ref_id),
        )
        known_mismatch = retrieve_postgres_lexical_candidates(
            self.storage,
            self.user_id,
            known_index_ref_id,
            known_records,
            query="enjoy",
            query_ref_id="fixed-m4-software-smoke-v1",
            filters={"source_time": requested_time},
        )
        self.assertEqual(known_mismatch["status"], "abstained")
        self.assertEqual(known_mismatch["abstention_reason"], "NO_LEXICAL_HIT")
        self.assertEqual(known_mismatch["candidates"], [])

    def test_unsupported_query_and_filter_abstain_without_answer(self) -> None:
        unsupported_query = self._lookup("!!!")
        unsupported_filter = self._lookup("enjoy", filters={"event_time": "2026-11-30"})
        self.assertEqual(unsupported_query["abstention_reason"], "UNSUPPORTED_QUERY")
        self.assertEqual(unsupported_filter["abstention_reason"], "UNSUPPORTED_FILTER")
        self.assertEqual(unsupported_filter["candidates"], [])
        self.assertFalse(unsupported_filter["final_answer_produced"])

    def test_storage_lookup_rejects_mixed_source_imports(self) -> None:
        second = replace(
            self.records[0],
            corpus_record_id=self.records[0].corpus_record_id + "-second",
            source_locator=replace(
                self.records[0].source_locator,
                source_record_id="second-synthetic-source",
            ),
        )
        with patch.object(self.storage, "_connect", side_effect=AssertionError("NO_DB_EXPECTED")):
            response = self.storage.lookup_v06_synthetic_index_lexical(
                self.user_id,
                self.index_ref_id,
                (self.records[0], second),
                "enjoy",
            )
        self.assertEqual(response["lookup_status"], "ABSTAIN")
        self.assertEqual(response["abstention_reason"], "MULTIPLE_SOURCE_IMPORTS")
        self.assertEqual(response["matches"], [])


if __name__ == "__main__":
    unittest.main()
