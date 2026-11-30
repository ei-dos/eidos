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
from eidos.ingestion.synthetic_import_coordinator import _uuid7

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


DATABASE_URL = os.environ.get("EIDOS_V06_M4_BINDING_SYNTHETIC_DATABASE_URL")
CLUSTER_PID = os.environ.get("EIDOS_V06_M4_BINDING_CLUSTER_PID")
EXPECTED_PORT = 55449
EXPECTED_DATABASE_NAME = "eidos_v06_m4_binding_synthetic"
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
            # Canonical storage IDs are UUIDs; use an ephemeral ID for this
            # descriptive fixture locator while preserving its text and message.
            content_part_id=_uuid7(),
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


def _seed_canonical_import(database_url: str, user_id: str, source_import_id: str, records) -> None:
    consent_record_id = _uuid7()
    with psycopg.connect(database_url) as connection:
        with connection.transaction():
            connection.execute("SELECT set_config('eidos.tenant_id', %s, true)", (user_id,))
            connection.execute(
                "INSERT INTO tenant_lifecycle_controls (user_id) VALUES (%s) ON CONFLICT DO NOTHING",
                (user_id,),
            )
            connection.execute(
                """INSERT INTO source_imports (
                     user_id, source_import_id, source_type, source_content_hash,
                     consent_record_id, consent_version, consent_scope_ids, consent_status,
                     status, observed_at, recorded_at, source_locator, parser_name,
                     parser_version, failure_code, failure_code_present, schema_version
                   ) VALUES (%s,%s,'synthetic_test',%s,%s,'test-v1','[]'::jsonb,'verified',
                             'completed','2026-01-01T00:00:00Z','2026-01-01T00:00:00Z',
                             'synthetic-local','synthetic-test','1',NULL,true,'1')""",
                (user_id, source_import_id, "sha256:raw-v1:" + "c" * 64, consent_record_id),
            )
            for canonical_sequence, record in enumerate(records):
                locator = record.source_locator
                canonical_message_id = _uuid7()
                connection.execute(
                    """INSERT INTO messages (
                         user_id, message_id, source_import_id, conversation_id,
                         source_message_id, source_record_index, locator_parser_version,
                         role, original_role, sequence, event_time, observed_at, recorded_at,
                         parser_version, content_digest, provenance, schema_version
                       ) VALUES (%s,%s,%s,%s,%s,%s,'synthetic-v1',%s,%s,%s,NULL,
                                 '2026-01-01T00:00:00Z','2026-01-01T00:00:00Z',
                                 'synthetic-v1',%s,'{}'::jsonb,'1')""",
                    (user_id, canonical_message_id, source_import_id,
                     locator.conversation_group_id, locator.message_id,
                     canonical_sequence, locator.role, locator.role, canonical_sequence,
                     "sha256:jcs-rfc8785-message-v1:" + hashlib.sha256(record.text.encode()).hexdigest()),
                )
                connection.execute(
                    """INSERT INTO message_content_parts
                       (user_id, message_id, content_part_id, ordinal, part_type, payload)
                       VALUES (%s,%s,%s,0,'text',%s::jsonb)""",
                    (user_id, canonical_message_id, locator.content_part_id, json.dumps({
                        "content_part_id": locator.content_part_id,
                        "type": "text", "text": record.text,
                    })),
                )
                if locator.source_time is not None:
                    connection.execute(
                        """INSERT INTO message_source_time_sidecars (
                             user_id, source_import_id, message_id, contract_version,
                             adapter_version, source_field_path, raw_timestamp, status,
                             timezone_present, fractional_precision, parsed_instant
                           ) VALUES (%s,%s,%s,'1','synthetic-test',ARRAY['timestamp'],%s,
                                     'present',true,0,NULL)""",
                        (user_id, source_import_id, canonical_message_id, locator.source_time),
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
        or name != EXPECTED_DATABASE_NAME
        or any(key.startswith("PG") for key in os.environ)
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
    def test_distinct_record_locators_use_explicit_import_scope(self) -> None:
        records, _ = _checked_in_records()
        second_locator = replace(
            records[0].source_locator,
            source_record_id="second-synthetic-source",
        )
        mixed_records = (records[0], replace(records[0], source_locator=second_locator))

        class RecordingStorage:
            def __init__(self):
                self.source_import_id = None

            def lookup_v06_synthetic_index_lexical(self, _user, _index, _records, query, *, source_import_id, **_filters):
                self.source_import_id = source_import_id
                return {
                    "lookup_status": "ABSTAIN",
                    "abstention_reason": "NO_ACTIVE_INDEX",
                    "query_sha256": hashlib.sha256(query.encode()).hexdigest(),
                    "matches": [],
                }

        storage = RecordingStorage()
        import_id = "0196f456-789a-7123-8123-456789abc001"

        response = retrieve_postgres_lexical_candidates(
            storage,
            "synthetic-test-tenant",
            "synthetic-index-ref",
            mixed_records,
            query="synthetic phrase",
            query_ref_id="fixed-m4-software-smoke-v1",
            source_import_id=import_id,
        )
        self.assertEqual(response["status"], "abstained")
        self.assertEqual(response["abstention_reason"], "NO_ACTIVE_INDEX")
        self.assertEqual(storage.source_import_id, import_id)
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
            source_import_id="0196f456-789a-7123-8123-456789abc001",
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
            current_user = connection.execute("SELECT current_user").fetchone()[0]
        expected_name = urlsplit(DATABASE_URL).path.rsplit("/", 1)[-1]
        if (
            (database_name, host, port) != (expected_name, "127.0.0.1", EXPECTED_PORT)
            or current_user != "eidos_test"
        ):
            raise RuntimeError("V06_M6_TEST_DATABASE_TARGET_MISMATCH")

    def setUp(self) -> None:
        self.user_id = f"v06-m6-lexical-{uuid4()}"
        self.index_ref_id = "v06-m6-postgres-lexical-smoke"
        self.storage = CanonicalStorage(DATABASE_URL)
        self.records, self.fixture = _checked_in_records()
        self.records = tuple(
            replace(
                record,
                corpus_record_id=f"bound-{_uuid7()}",
                source_locator=replace(
                    record.source_locator,
                    message_id=_uuid7(),
                    content_part_id=_uuid7(),
                ),
            )
            for record in self.records
        )
        self.source_import_id = _uuid7()
        _seed_canonical_import(DATABASE_URL, self.user_id, self.source_import_id, self.records)
        self.import_bindings = {
            record.corpus_record_id: self.source_import_id for record in self.records
        }
        self.storage.replace_v06_synthetic_index_snapshot(
            self.user_id,
            self.records,
            _lineage(self.records, self.index_ref_id),
            source_import_bindings=self.import_bindings,
        )

    def tearDown(self) -> None:
        with psycopg.connect(DATABASE_URL) as connection:
            with connection.transaction():
                connection.execute("SELECT set_config('eidos.tenant_id', %s, true)", (self.user_id,))
                connection.execute(
                    "DELETE FROM message_source_time_sidecars WHERE user_id = %s", (self.user_id,)
                )
                connection.execute(
                    "DELETE FROM message_content_parts WHERE user_id = %s", (self.user_id,)
                )
                connection.execute("DELETE FROM messages WHERE user_id = %s", (self.user_id,))
                connection.execute("DELETE FROM source_imports WHERE user_id = %s", (self.user_id,))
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
            source_import_id=self.source_import_id,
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
        self.assertEqual(candidate["message_id"], self.records[0].source_locator.message_id)
        self.assertEqual(candidate["content_part_id"], self.records[0].source_locator.content_part_id)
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
        with psycopg.connect(DATABASE_URL) as connection:
            connection.execute("SELECT set_config('eidos.tenant_id', %s, false)", (self.user_id,))
            canonical_message_id = connection.execute(
                """SELECT message_id FROM messages WHERE user_id=%s AND source_import_id=%s
                   AND source_message_id=%s""",
                (self.user_id, self.source_import_id, known_locator.message_id),
            ).fetchone()[0]
        with psycopg.connect(DATABASE_URL) as connection:
            with connection.transaction():
                connection.execute("SELECT set_config('eidos.tenant_id', %s, true)", (self.user_id,))
                connection.execute(
                    """INSERT INTO message_source_time_sidecars (
                         user_id, source_import_id, message_id, contract_version,
                         adapter_version, source_field_path, raw_timestamp, status,
                         timezone_present, fractional_precision, parsed_instant
                       ) VALUES (%s,%s,%s,'1','synthetic-test',ARRAY['timestamp'],%s,
                                 'present',true,0,NULL)""",
                    (self.user_id, self.source_import_id, canonical_message_id, known_time),
                )
        self.storage.replace_v06_synthetic_index_snapshot(
            self.user_id,
            known_records,
            _lineage(known_records, known_index_ref_id),
            source_import_bindings={known_record.corpus_record_id: self.source_import_id},
        )
        known_mismatch = retrieve_postgres_lexical_candidates(
            self.storage,
            self.user_id,
            known_index_ref_id,
            known_records,
            query="enjoy",
            query_ref_id="fixed-m4-software-smoke-v1",
            source_import_id=self.source_import_id,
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

    def test_storage_lookup_requires_explicit_source_import(self) -> None:
        with patch.object(self.storage, "_connect", side_effect=AssertionError("NO_DB_EXPECTED")):
            response = self.storage.lookup_v06_synthetic_index_lexical(
                self.user_id,
                self.index_ref_id,
                (self.records[0],),
                "enjoy",
            )
        self.assertEqual(response["lookup_status"], "ABSTAIN")
        self.assertEqual(response["abstention_reason"], "SOURCE_IMPORT_BINDING_REQUIRED")
        self.assertEqual(response["matches"], [])


if __name__ == "__main__":
    unittest.main()
