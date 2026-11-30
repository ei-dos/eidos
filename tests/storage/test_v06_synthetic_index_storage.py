"""Disposable PostgreSQL checks for conditional synthetic index storage."""

from __future__ import annotations

from collections.abc import Mapping
import hashlib
import json
import os
import subprocess
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from io import BytesIO
from pathlib import Path
from urllib.parse import urlsplit
from uuid import uuid4
from zipfile import ZIP_DEFLATED, ZipFile

import psycopg
from eidos.dataset.contracts import SourceLocator
from eidos.dataset.sources import parse_synthetic_source_record
from eidos.ingestion.synthetic_export_adapter import (
    SYNTHETIC_EXPORT_FORMAT,
    SYNTHETIC_EXPORT_MEMBER,
    SyntheticZipExportAdapter,
)
from eidos.ingestion.synthetic_import_coordinator import _uuid7
from eidos.ingestion.upload_preflight import UploadPreflightLimits
from eidos.retrieval.v06_corpus import (
    CORPUS_RECORD_SCHEMA_VERSION,
    CorpusRecord,
    CorpusSourceSpan,
    map_synthetic_source_record,
)
from eidos.retrieval.v06_corpus_manifest import build_synthetic_corpus_manifest
from eidos.retrieval.v06_exact_term_response import adapt_exact_term_lookup
from eidos.retrieval.v06_index_lineage import IndexLineageSpec
from eidos.storage import CanonicalStorage, RecordConflict, RecordNotFound, StorageValidationError
from eidos.storage.migrations import apply_migrations


DATABASE_URL = os.environ.get("EIDOS_V06_M4_BINDING_SYNTHETIC_DATABASE_URL")
CLUSTER_PID = os.environ.get("EIDOS_V06_M4_BINDING_CLUSTER_PID")
EXPECTED_DATABASE_NAME = "eidos_v06_m4_binding_synthetic"
EXPECTED_PORT = 55449


def _require_disposable_database(database_url: str, expected_pid: int) -> None:
    parsed = urlsplit(database_url)
    database_name = parsed.path.rsplit("/", 1)[-1]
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
        or any(key.startswith("PG") for key in os.environ)
        or database_name != EXPECTED_DATABASE_NAME
        or expected_pid < 2
    ):
        raise RuntimeError("V06_M4_BINDING_TEST_DATABASE_TARGET_NOT_ALLOWED")
    try:
        result = subprocess.run(
            ["lsof", "-nP", f"-iTCP:{EXPECTED_PORT}", "-sTCP:LISTEN", "-t"],
            check=True, capture_output=True, text=True, timeout=3,
        )
    except (OSError, subprocess.SubprocessError):
        raise RuntimeError("V06_M4_BINDING_TEST_CLUSTER_OWNER_UNVERIFIED") from None
    pids = {line.strip() for line in result.stdout.splitlines() if line.strip().isdigit()}
    if pids != {str(expected_pid)}:
        raise RuntimeError("V06_M4_BINDING_TEST_CLUSTER_OWNER_MISMATCH")


def _record(source_record_id: str, term: str, *, source_time: str | None = None) -> CorpusRecord:
    text = f"synthetic {term} example"
    start = len("synthetic ")
    end = start + len(term)
    message_id = _uuid7()
    content_part_id = _uuid7()
    return CorpusRecord(
        corpus_record_id=f"corpus-{source_record_id}-{message_id}",
        schema_version=CORPUS_RECORD_SCHEMA_VERSION,
        candidate_status="synthetic_conditional",
        source_locator=SourceLocator(
            source_record_id=source_record_id,
            conversation_group_id=f"group-{source_record_id}",
            message_id=message_id,
            content_part_id=content_part_id,
            message_ordinal=max(0, ord(source_record_id[-1].lower()) - ord("a")),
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


@unittest.skipUnless(
    DATABASE_URL and CLUSTER_PID,
    "dedicated v0.6 M4 binding synthetic PostgreSQL target is not configured",
)
class V06SyntheticIndexPostgresTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        _require_disposable_database(DATABASE_URL, int(CLUSTER_PID))
        apply_migrations(DATABASE_URL)
        with psycopg.connect(DATABASE_URL) as connection:
            database_name, address, port = connection.execute(
                "SELECT current_database(), inet_server_addr(), inet_server_port()"
            ).fetchone()
            if (
                database_name != EXPECTED_DATABASE_NAME
                or str(address) != "127.0.0.1"
                or port != EXPECTED_PORT
                or connection.execute("SELECT current_user").fetchone()[0] != "eidos_test"
            ):
                raise RuntimeError("V06_INDEX_TEST_DATABASE_TARGET_MISMATCH")

    def setUp(self) -> None:
        self.user_id = f"v06-index-test-{uuid4()}"
        self.extra_tenants: list[str] = []
        self.storage = CanonicalStorage(DATABASE_URL)

    def tearDown(self) -> None:
        with psycopg.connect(DATABASE_URL) as connection:
            with connection.transaction():
                connection.execute(
                    "SELECT set_config('eidos.tenant_id', %s, true)",
                    (self.user_id,),
                )
                for tenant_id in (self.user_id, *self.extra_tenants):
                    connection.execute(
                        "SELECT set_config('eidos.tenant_id', %s, true)", (tenant_id,)
                    )
                    connection.execute(
                        "DELETE FROM message_source_time_sidecars WHERE user_id = %s", (tenant_id,)
                    )
                    connection.execute(
                        "DELETE FROM message_content_parts WHERE user_id = %s", (tenant_id,)
                    )
                    connection.execute("DELETE FROM messages WHERE user_id = %s", (tenant_id,))
                    connection.execute("DELETE FROM source_imports WHERE user_id = %s", (tenant_id,))
                    connection.execute(
                        "DELETE FROM tenant_lifecycle_controls WHERE user_id = %s", (tenant_id,)
                    )

    def _run_tenant_lock_race(self, first_call, second_call):
        with ThreadPoolExecutor(max_workers=2) as executor:
            with psycopg.connect(DATABASE_URL) as gate_connection:
                with gate_connection.transaction():
                    gate_connection.execute(
                        "SELECT set_config('eidos.tenant_id', %s, true)", (self.user_id,)
                    )
                    gate_connection.execute(
                        "SELECT user_id FROM tenant_lifecycle_controls WHERE user_id=%s FOR UPDATE",
                        (self.user_id,),
                    )
                    first = executor.submit(first_call)
                    self._wait_for_tenant_lock_waiters(1)
                    second = executor.submit(second_call)
                    self._wait_for_tenant_lock_waiters(2)
            return first.result(timeout=10), second.result(timeout=10)

    def _wait_for_tenant_lock_waiters(self, count: int) -> None:
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            with psycopg.connect(DATABASE_URL) as connection:
                waiting = connection.execute(
                    """SELECT count(*) FROM pg_stat_activity
                       WHERE datname=current_database() AND pid <> pg_backend_pid()
                         AND wait_event_type='Lock'
                         AND query LIKE '%tenant_lifecycle_controls%'"""
                ).fetchone()[0]
            if waiting >= count:
                return
            time.sleep(0.01)
        self.fail(f"expected {count} tenant-lock waiters")

    def _seed_expired_import_id(self) -> str:
        source_import_id = _uuid7()
        with psycopg.connect(DATABASE_URL) as connection:
            with connection.transaction():
                connection.execute("SELECT set_config('eidos.tenant_id', %s, true)", (self.user_id,))
                connection.execute(
                    "INSERT INTO tenant_lifecycle_controls (user_id) VALUES (%s) ON CONFLICT DO NOTHING",
                    (self.user_id,),
                )
                connection.execute(
                    """INSERT INTO source_imports (
                         user_id, source_import_id, source_type, source_content_hash,
                         consent_record_id, consent_version, consent_scope_ids, consent_status,
                         status, observed_at, recorded_at, source_locator, parser_name,
                         parser_version, failure_code, failure_code_present, schema_version, accepted_at
                       ) VALUES (%s,%s,'synthetic_test',%s,%s,'test-v1','[]'::jsonb,'verified',
                                 'completed','2024-01-01T00:00:00Z','2024-01-01T00:00:00Z',
                                 'synthetic-local','synthetic-test','1',NULL,true,'1',
                                 clock_timestamp() - interval '2 years')""",
                    (self.user_id, source_import_id, "sha256:raw-v1:" + "e" * 64, _uuid7()),
                )
        return source_import_id

    def _seed_import_bindings(
        self,
        records: tuple[CorpusRecord, ...],
        *,
        user_id: str | None = None,
        source_import_id: str | None = None,
        adapted_records: tuple[Mapping[str, Any], ...] | None = None,
    ) -> dict[str, str]:
        user_id = user_id or self.user_id
        source_import_id = source_import_id or _uuid7()
        consent_record_id = _uuid7()
        with psycopg.connect(DATABASE_URL) as connection:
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
                    (user_id, source_import_id, "sha256:raw-v1:" + "a" * 64, consent_record_id),
                )
                adapted_by_source_identity = {
                    (item.get("conversation_id"), item.get("source_message_id")): item
                    for item in (adapted_records or ())
                }
                for global_sequence, record in enumerate(records):
                    locator = record.source_locator
                    adapted = adapted_by_source_identity.get(
                        (locator.conversation_group_id, locator.message_id)
                    )
                    if adapted_records is not None and adapted is None:
                        raise ValueError("adapted import record missing corpus source message")
                    source_locator = (
                        adapted.get("source_record_locator", {}) if adapted is not None else {}
                    )
                    canonical_sequence = (
                        adapted["sequence"] if adapted is not None else global_sequence
                    )
                    canonical_record_index = (
                        source_locator["record_index"]
                        if adapted is not None
                        else locator.message_ordinal
                    )
                    parser_version = (
                        source_locator["parser_version"]
                        if adapted is not None
                        else "synthetic-v1"
                    )
                    canonical_message_id = _uuid7()
                    canonical_content_part_id = _uuid7()
                    connection.execute(
                        """INSERT INTO messages (
                             user_id, message_id, source_import_id, conversation_id,
                             source_message_id, source_record_index, locator_parser_version,
                             role, original_role, sequence, event_time, observed_at, recorded_at,
                             parser_version, content_digest, provenance, schema_version
                           ) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,NULL,
                                     '2026-01-01T00:00:00Z','2026-01-01T00:00:00Z',
                                     'synthetic-v1',%s,'{}'::jsonb,'1')""",
                        (user_id, canonical_message_id, source_import_id,
                         locator.conversation_group_id, locator.message_id,
                         canonical_record_index, parser_version, locator.role, locator.role,
                         canonical_sequence,
                         "sha256:jcs-rfc8785-message-v1:" + hashlib.sha256(record.text.encode()).hexdigest()),
                    )
                    connection.execute(
                        """INSERT INTO message_content_parts
                           (user_id, message_id, content_part_id, ordinal, part_type, payload)
                           VALUES (%s,%s,%s,0,'text',%s::jsonb)""",
                        (user_id, canonical_message_id, canonical_content_part_id,
                         json.dumps({
                             "content_part_id": canonical_content_part_id,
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
        return {record.corpus_record_id: source_import_id for record in records}

    def _active(self, source_import_id: str) -> dict:
        return self.storage.get_v06_synthetic_index_snapshot(
            self.user_id,
            "synthetic-index-ref",
            source_import_id=source_import_id,
        )

    def test_create_replay_and_exact_source_lineage_are_deterministic(self) -> None:
        record = _record("source-a", "cooking")
        bindings = self._seed_import_bindings((record,))
        source_import_id = bindings[record.corpus_record_id]
        first = self.storage.replace_v06_synthetic_index_snapshot(
            self.user_id,
            (record,),
            _spec(),
            source_import_bindings=bindings,
        )
        replay = self.storage.replace_v06_synthetic_index_snapshot(
            self.user_id,
            (record,),
            _spec(),
            source_import_bindings=bindings,
        )
        snapshot = self._active(source_import_id)

        self.assertTrue(first["changed"])
        self.assertFalse(replay["changed"])
        self.assertEqual(first["active_index_identity_id"], replay["active_index_identity_id"])
        self.assertEqual(first["entry_count"], 1)
        self.assertEqual(snapshot["preparation_status"], "PREPARATION_ONLY")
        self.assertFalse(snapshot["runnable"])
        entry = snapshot["entries"][0]
        self.assertEqual(entry["source_record_id"], "source-a")
        self.assertEqual(entry["message_id"], record.source_locator.message_id)
        self.assertEqual(entry["content_part_id"], record.source_locator.content_part_id)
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

    def test_binding_uses_source_identity_not_local_ordinal_as_global_sequence(self) -> None:
        def corpus_record(source_record_id: str, text: str) -> CorpusRecord:
            source_payload = {
                "record_schema": "eidos.v05.source-record.v1",
                "synthetic_only": True,
                "source_record_id": source_record_id,
                "conversation_group_id": f"group-{source_record_id}",
                "messages": [{
                    "message_id": f"message-{source_record_id}",
                    "content_part_id": f"content-part-{source_record_id}",
                    "message_ordinal": 0,
                    "role": "user",
                    "locale": "en",
                    "source_time": None,
                    "text": text,
                }],
            }
            source_bytes = json.dumps(source_payload).encode("utf-8")
            source = parse_synthetic_source_record(
                source_bytes,
                expected_sha256=hashlib.sha256(source_bytes).hexdigest(),
            )
            return map_synthetic_source_record(source)[0]

        record_a = corpus_record("source-a", "synthetic cooking example")
        record_b = corpus_record("source-b", "synthetic baking example")
        records = (record_a, record_b)
        self.assertEqual(
            [record.source_locator.message_ordinal for record in records],
            [0, 0],
        )

        payload = {
            "format": SYNTHETIC_EXPORT_FORMAT,
            "conversations": [
                {
                    "conversation_id": record.source_locator.conversation_group_id,
                    "messages": [{
                        "role": record.source_locator.role,
                        "source_message_id": record.source_locator.message_id,
                        "content_parts": [{"type": "text", "text": record.text}],
                    }],
                }
                for record in records
            ],
        }
        archive_bytes = BytesIO()
        with ZipFile(archive_bytes, "w", ZIP_DEFLATED) as archive:
            archive.writestr(
                SYNTHETIC_EXPORT_MEMBER,
                json.dumps(payload, ensure_ascii=False).encode("utf-8"),
            )
        adapted = SyntheticZipExportAdapter(
            UploadPreflightLimits(20_000, 8, 8_000, 12_000, 100)
        ).adapt(archive_bytes.getvalue())
        self.assertEqual([item["sequence"] for item in adapted.accepted_records], [0, 1])
        self.assertEqual(
            [item["source_record_locator"]["record_index"] for item in adapted.accepted_records],
            [0, 0],
        )
        for item, record in zip(adapted.accepted_records, records):
            self.assertEqual(item["conversation_id"], record.source_locator.conversation_group_id)
            self.assertEqual(item["source_message_id"], record.source_locator.message_id)
            self.assertEqual(item["role"], record.source_locator.role)
            self.assertEqual(item["content_parts"], [{"type": "text", "text": record.text}])

        bindings = self._seed_import_bindings(records, adapted_records=adapted.accepted_records)
        source_import_id = bindings[record_a.corpus_record_id]
        stored = self.storage.replace_v06_synthetic_index_snapshot(
            self.user_id,
            records,
            _spec(),
            source_import_bindings=bindings,
        )
        self.assertEqual(stored["state"], "stored")

        with psycopg.connect(DATABASE_URL) as connection:
            connection.execute("SELECT set_config('eidos.tenant_id', %s, true)", (self.user_id,))
            actual_ordering = connection.execute(
                """SELECT sequence, source_record_index
                   FROM messages
                   WHERE user_id=%s AND source_import_id=%s
                   ORDER BY sequence""",
                (self.user_id, source_import_id),
            ).fetchall()
        self.assertEqual(actual_ordering, [(0, 0), (1, 0)])

        for record in records:
            result = self.storage.lookup_v06_synthetic_index_exact_term(
                self.user_id,
                "synthetic-index-ref",
                record.text,
                source_import_id=source_import_id,
            )
            self.assertEqual(result["lookup_status"], "EXACT_HIT")
            self.assertEqual(result["matches"][0]["message_id"], record.source_locator.message_id)
            self.assertIsNone(result["matches"][0]["source_time"])

    def test_corpus_record_cannot_be_rebound_to_another_import(self) -> None:
        record = _record("stable-source-locator", "cooking")
        bindings_a = self._seed_import_bindings((record,))
        bindings_b = self._seed_import_bindings((record,))
        self.storage.replace_v06_synthetic_index_snapshot(
            self.user_id, (record,), _spec(), source_import_bindings=bindings_a
        )

        with self.assertRaisesRegex(RecordConflict, "SYNTHETIC_INDEX_IMPORT_BINDING_CONFLICT"):
            self.storage.replace_v06_synthetic_index_snapshot(
                self.user_id, (record,), _spec(), source_import_bindings=bindings_b
            )

        self.assertEqual(len(self._active(bindings_a[record.corpus_record_id])["entries"]), 1)
        self.assertEqual(self._active(bindings_b[record.corpus_record_id])["entries"], [])

    def test_conversation_locator_must_match_canonical_message_on_write_and_read(self) -> None:
        record = _record("source-a", "cooking")
        bindings = self._seed_import_bindings((record,))
        import_id = bindings[record.corpus_record_id]
        mismatched = replace(
            record,
            source_locator=replace(record.source_locator, conversation_group_id="other-conversation"),
        )
        with self.assertRaisesRegex(RecordConflict, "SYNTHETIC_INDEX_CANONICAL_MESSAGE_BINDING_MISMATCH"):
            self.storage.replace_v06_synthetic_index_snapshot(
                self.user_id, (mismatched,), _spec(), source_import_bindings=bindings
            )

        self.storage.replace_v06_synthetic_index_snapshot(
            self.user_id, (record,), _spec(), source_import_bindings=bindings
        )
        with psycopg.connect(DATABASE_URL) as connection:
            with connection.transaction():
                connection.execute("SELECT set_config('eidos.tenant_id', %s, true)", (self.user_id,))
                connection.execute(
                    """UPDATE messages SET conversation_id = 'changed-conversation'
                       WHERE user_id = %s AND source_import_id = %s AND source_message_id = %s""",
                    (self.user_id, import_id, record.source_locator.message_id),
                )

        result = self.storage.lookup_v06_synthetic_index_exact_term(
            self.user_id, "synthetic-index-ref", "cooking", source_import_id=import_id
        )
        self.assertEqual(result["lookup_status"], "ABSTAIN")
        self.assertEqual(result["abstention_reason"], "NO_EXACT_HIT")
        self.assertEqual(self._active(import_id)["entries"], [])

    def test_changed_input_or_config_replaces_active_generation(self) -> None:
        original = _record("source-a", "cooking")
        original_bindings = self._seed_import_bindings((original,))
        first = self.storage.replace_v06_synthetic_index_snapshot(
            self.user_id,
            (original,),
            _spec(),
            source_import_bindings=original_bindings,
        )
        changed_input = _record("source-a", "baking")
        changed_bindings = self._seed_import_bindings((changed_input,))
        second = self.storage.replace_v06_synthetic_index_snapshot(
            self.user_id,
            (changed_input,),
            _spec(),
            source_import_bindings=changed_bindings,
        )
        third = self.storage.replace_v06_synthetic_index_snapshot(
            self.user_id,
            (changed_input,),
            _spec("c" * 64),
            source_import_bindings=changed_bindings,
        )
        snapshot = self._active(changed_bindings[changed_input.corpus_record_id])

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
        bindings = self._seed_import_bindings(records)
        source_import_id = bindings[records[0].corpus_record_id]
        self.storage.replace_v06_synthetic_index_snapshot(
            self.user_id, records, _spec(), source_import_bindings=bindings
        )
        deleted = self.storage.replace_v06_synthetic_index_snapshot(
            self.user_id,
            records,
            _spec(),
            source_import_bindings=bindings,
            delete_source_record_ids=("source-a",),
        )
        replay = self.storage.replace_v06_synthetic_index_snapshot(
            self.user_id,
            records,
            _spec(),
            source_import_bindings=bindings,
        )
        snapshot = self._active(source_import_id)

        self.assertEqual(deleted["deleted_entry_count"], 1)
        self.assertFalse(replay["changed"])
        self.assertEqual(len(snapshot["entries"]), 1)
        entry = snapshot["entries"][0]
        self.assertEqual(entry["source_record_id"], "source-b")
        self.assertEqual(entry["source_time"], "2026-11-30T01:02:03Z")
        self.assertEqual(entry["source_time_status"], "provided")
        self.assertEqual(
            self.storage.lookup_v06_synthetic_index_exact_term(
                self.user_id, "synthetic-index-ref", "cooking", source_import_id=source_import_id
            )["abstention_reason"],
            "NO_EXACT_HIT",
        )
        surviving_lookup = self.storage.lookup_v06_synthetic_index_exact_term(
            self.user_id, "synthetic-index-ref", "baking", source_import_id=source_import_id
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
        bindings = self._seed_import_bindings(records)
        source_import_id = bindings[records[0].corpus_record_id]
        self.storage.replace_v06_synthetic_index_snapshot(
            self.user_id, records, _spec(), source_import_bindings=bindings
        )

        exact = self.storage.lookup_v06_synthetic_index_exact_term(
            self.user_id,
            "synthetic-index-ref",
            "cooking",
            source_import_id=source_import_id,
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
            (records[1].source_locator.message_id, records[1].source_locator.content_part_id),
        )
        self.assertNotIn("cooking", repr(exact))

        case_exact = self.storage.lookup_v06_synthetic_index_exact_term(
            self.user_id,
            "synthetic-index-ref",
            "Cooking",
            source_import_id=source_import_id,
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
                    source_import_id=source_import_id,
                )
                self.assertEqual(abstained["lookup_status"], "ABSTAIN")
                self.assertEqual(abstained["abstention_reason"], "NO_EXACT_HIT")
                self.assertEqual(abstained["matches"], [])

    def test_lookup_without_active_snapshot_abstains(self) -> None:
        record = _record("source-a", "cooking")
        bindings = self._seed_import_bindings((record,))
        result = self.storage.lookup_v06_synthetic_index_exact_term(
            self.user_id,
            "missing-index-ref",
            "cooking",
            source_import_id=bindings[record.corpus_record_id],
        )

        self.assertEqual(result["lookup_status"], "ABSTAIN")
        self.assertEqual(result["abstention_reason"], "NO_ACTIVE_INDEX")
        self.assertEqual(result["matches"], [])

    def test_missing_binding_fails_closed_and_unbound_rows_are_invisible(self) -> None:
        record = _record("source-a", "cooking")
        bindings = self._seed_import_bindings((record,))
        with self.assertRaisesRegex(StorageValidationError, "SYNTHETIC_INDEX_IMPORT_BINDINGS_REQUIRED"):
            self.storage.replace_v06_synthetic_index_snapshot(self.user_id, (record,), _spec())
        stored = self.storage.replace_v06_synthetic_index_snapshot(
            self.user_id, (record,), _spec(), source_import_bindings=bindings
        )
        source_import_id = bindings[record.corpus_record_id]
        with psycopg.connect(DATABASE_URL) as connection:
            with connection.transaction():
                connection.execute("SELECT set_config('eidos.tenant_id', %s, true)", (self.user_id,))
                connection.execute(
                    """DELETE FROM v06_synthetic_index_import_bindings
                       WHERE user_id=%s AND source_import_id=%s AND index_identity_id=%s
                         AND corpus_record_id=%s""",
                    (self.user_id, source_import_id, stored["active_index_identity_id"], record.corpus_record_id),
                )
        result = self.storage.lookup_v06_synthetic_index_exact_term(
            self.user_id, "synthetic-index-ref", "cooking", source_import_id=source_import_id
        )
        self.assertEqual(result["lookup_status"], "ABSTAIN")
        self.assertEqual(result["abstention_reason"], "NO_EXACT_HIT")

    def test_expired_import_cannot_receive_a_new_index_binding(self) -> None:
        record = _record("source-expired", "cooking")
        source_import_id = self._seed_expired_import_id()
        with self.assertRaises(RecordNotFound):
            self.storage.replace_v06_synthetic_index_snapshot(
                self.user_id,
                (record,),
                _spec(),
                source_import_bindings={record.corpus_record_id: source_import_id},
            )
        result = self.storage.lookup_v06_synthetic_index_exact_term(
            self.user_id, "synthetic-index-ref", "cooking", source_import_id=source_import_id
        )
        self.assertEqual(result["lookup_status"], "ABSTAIN")
        self.assertEqual(result["abstention_reason"], "NO_ACTIVE_INDEX")

    def test_same_locator_reimport_is_distinct_and_deletion_fences_only_one_import(self) -> None:
        record_a = _record("stable-source-locator", "cooking")
        record_a = replace(
            record_a,
            source_locator=replace(
                record_a.source_locator,
                content_part_id="content-v05-walk-source-part-a",
            ),
        )
        record_b = replace(
            record_a,
            corpus_record_id=f"{record_a.corpus_record_id}-reimport",
            source_locator=replace(
                record_a.source_locator,
                message_id=_uuid7(),
                content_part_id="content-v05-walk-source-part-b",
            ),
        )
        bindings_a = self._seed_import_bindings((record_a,))
        bindings_b = self._seed_import_bindings((record_b,))
        import_a = bindings_a[record_a.corpus_record_id]
        import_b = bindings_b[record_b.corpus_record_id]
        bindings = bindings_a | bindings_b
        records = (record_a, record_b)
        stored = self.storage.replace_v06_synthetic_index_snapshot(
            self.user_id, records, _spec(), source_import_bindings=bindings
        )
        replay = self.storage.replace_v06_synthetic_index_snapshot(
            self.user_id, records, _spec(), source_import_bindings=bindings
        )
        self.assertTrue(stored["changed"])
        self.assertFalse(replay["changed"])

        with psycopg.connect(DATABASE_URL) as connection:
            with connection.transaction():
                connection.execute("SELECT set_config('eidos.tenant_id', %s, true)", (self.user_id,))
                bridge_rows = connection.execute(
                    """SELECT b.source_content_part_id, b.canonical_message_id,
                              b.canonical_content_part_id, m.source_message_id,
                              m.conversation_id, m.role, p.payload ->> 'text'
                       FROM v06_synthetic_index_import_bindings b
                       JOIN messages m ON m.user_id=b.user_id
                         AND m.message_id=b.canonical_message_id
                         AND m.source_import_id=b.source_import_id
                       JOIN message_content_parts p ON p.user_id=b.user_id
                         AND p.message_id=b.canonical_message_id
                         AND p.content_part_id=b.canonical_content_part_id
                       WHERE b.user_id=%s AND b.index_identity_id=%s
                         AND b.corpus_record_id IN (%s,%s)
                       ORDER BY b.corpus_record_id""",
                    (self.user_id, stored["active_index_identity_id"],
                     record_a.corpus_record_id, record_b.corpus_record_id),
                ).fetchall()
        self.assertEqual(len(bridge_rows), 2)
        self.assertEqual(bridge_rows[0][0], record_a.source_locator.content_part_id)
        self.assertEqual(bridge_rows[1][0], record_b.source_locator.content_part_id)
        for bridge, record in zip(bridge_rows, records):
            self.assertNotEqual(bridge[0], str(bridge[2]))
            self.assertEqual(bridge[3], record.source_locator.message_id)
            self.assertEqual(bridge[4], record.source_locator.conversation_group_id)
            self.assertEqual(bridge[5], record.source_locator.role)
            self.assertEqual(bridge[6], record.text)

        result_a = self.storage.lookup_v06_synthetic_index_exact_term(
            self.user_id, "synthetic-index-ref", "cooking", source_import_id=import_a
        )
        result_b = self.storage.lookup_v06_synthetic_index_exact_term(
            self.user_id, "synthetic-index-ref", "cooking", source_import_id=import_b
        )
        self.assertEqual(result_a["lookup_status"], "EXACT_HIT")
        self.assertEqual(result_b["lookup_status"], "EXACT_HIT")
        self.assertEqual(result_a["matches"][0]["source_record_id"], "stable-source-locator")
        self.assertEqual(result_b["matches"][0]["source_record_id"], "stable-source-locator")
        self.assertEqual(
            result_a["matches"][0]["content_part_id"], record_a.source_locator.content_part_id
        )
        self.assertEqual(
            result_b["matches"][0]["content_part_id"], record_b.source_locator.content_part_id
        )
        self.assertNotEqual(
            result_a["matches"][0]["message_id"], result_b["matches"][0]["message_id"]
        )

        self.storage.request_source_import_deletion(self.user_id, import_a)
        blocked_a = self.storage.lookup_v06_synthetic_index_exact_term(
            self.user_id, "synthetic-index-ref", "cooking", source_import_id=import_a
        )
        remains_b = self.storage.lookup_v06_synthetic_index_exact_term(
            self.user_id, "synthetic-index-ref", "cooking", source_import_id=import_b
        )
        self.assertEqual(blocked_a["lookup_status"], "ABSTAIN")
        self.assertEqual(remains_b["lookup_status"], "EXACT_HIT")
        with self.assertRaises(RecordNotFound):
            self.storage.replace_v06_synthetic_index_snapshot(
                self.user_id, records, _spec(), source_import_bindings=bindings
            )

    def test_same_import_uuid_is_tenant_scoped_across_deletion(self) -> None:
        record = _record("stable-source-locator", "cooking")
        bindings_a = self._seed_import_bindings((record,))
        source_import_id = bindings_a[record.corpus_record_id]
        other_user_id = f"v06-index-other-{uuid4()}"
        self.extra_tenants.append(other_user_id)
        self._seed_import_bindings(
            (record,), user_id=other_user_id, source_import_id=source_import_id
        )
        other_storage = CanonicalStorage(DATABASE_URL)
        other_bindings = {record.corpus_record_id: source_import_id}
        other_storage.replace_v06_synthetic_index_snapshot(
            other_user_id, (record,), _spec(), source_import_bindings=other_bindings
        )
        self.storage.replace_v06_synthetic_index_snapshot(
            self.user_id, (record,), _spec(), source_import_bindings=bindings_a
        )

        self.storage.request_source_import_deletion(self.user_id, source_import_id)
        tenant_a = self.storage.lookup_v06_synthetic_index_exact_term(
            self.user_id, "synthetic-index-ref", "cooking", source_import_id=source_import_id
        )
        tenant_b = other_storage.lookup_v06_synthetic_index_exact_term(
            other_user_id, "synthetic-index-ref", "cooking", source_import_id=source_import_id
        )
        self.assertEqual(tenant_a["abstention_reason"], "NO_EXACT_HIT")
        self.assertEqual(tenant_b["lookup_status"], "EXACT_HIT")

    def test_query_linearizes_before_concurrent_delete_then_is_fenced(self) -> None:
        record = _record("source-race", "cooking")
        bindings = self._seed_import_bindings((record,))
        source_import_id = bindings[record.corpus_record_id]
        self.storage.replace_v06_synthetic_index_snapshot(
            self.user_id, (record,), _spec(), source_import_bindings=bindings
        )
        raced, deletion = self._run_tenant_lock_race(
            lambda: self.storage.lookup_v06_synthetic_index_exact_term(
                self.user_id, "synthetic-index-ref", "cooking", source_import_id=source_import_id
            ),
            lambda: self.storage.request_source_import_deletion(self.user_id, source_import_id),
        )
        self.assertEqual(raced["lookup_status"], "EXACT_HIT")
        self.assertEqual(deletion["status"], "pending")
        replay = self.storage.lookup_v06_synthetic_index_exact_term(
            self.user_id, "synthetic-index-ref", "cooking", source_import_id=source_import_id
        )
        self.assertEqual(replay["lookup_status"], "ABSTAIN")
        self.assertEqual(replay["abstention_reason"], "NO_EXACT_HIT")

    def test_delete_linearizes_before_concurrent_query_and_rebuild(self) -> None:
        record = _record("source-replay-race", "cooking")
        bindings = self._seed_import_bindings((record,))
        source_import_id = bindings[record.corpus_record_id]
        self.storage.replace_v06_synthetic_index_snapshot(
            self.user_id, (record,), _spec(), source_import_bindings=bindings
        )

        def query_then_rebuild():
            query = self.storage.lookup_v06_synthetic_index_exact_term(
                self.user_id, "synthetic-index-ref", "cooking", source_import_id=source_import_id
            )
            try:
                self.storage.replace_v06_synthetic_index_snapshot(
                    self.user_id, (record,), _spec(), source_import_bindings=bindings
                )
            except RecordNotFound:
                return query, "REJECTED"
            return query, "STORED"

        deletion, (query, rebuild_state) = self._run_tenant_lock_race(
            lambda: self.storage.request_source_import_deletion(self.user_id, source_import_id),
            query_then_rebuild,
        )
        self.assertEqual(deletion["status"], "pending")
        self.assertEqual((query["lookup_status"], query["abstention_reason"]), ("ABSTAIN", "NO_EXACT_HIT"))
        self.assertEqual(rebuild_state, "REJECTED")
        replay = self.storage.lookup_v06_synthetic_index_exact_term(
            self.user_id, "synthetic-index-ref", "cooking", source_import_id=source_import_id
        )
        self.assertEqual((replay["lookup_status"], replay["abstention_reason"]), ("ABSTAIN", "NO_EXACT_HIT"))
        with self.assertRaises(RecordNotFound):
            self.storage.replace_v06_synthetic_index_snapshot(
                self.user_id, (record,), _spec(), source_import_bindings=bindings
            )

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
        corpus_records = tuple(
            replace(
                record,
                corpus_record_id=f"test-bound-{_uuid7()}",
                source_locator=replace(
                    record.source_locator,
                    message_id=_uuid7(),
                    content_part_id=_uuid7(),
                ),
            )
            for record in corpus_records
        )
        user_record = next(record for record in corpus_records if record.source_locator.role == "user")
        bindings = self._seed_import_bindings(corpus_records)
        source_import_id = next(iter(bindings.values()))
        corpus_manifest = build_synthetic_corpus_manifest(corpus_records)
        self.storage.replace_v06_synthetic_index_snapshot(
            self.user_id,
            corpus_records,
            _spec(corpus_manifest_sha256=corpus_manifest.sha256),
            source_import_bindings=bindings,
        )

        lookup_result = self.storage.lookup_v06_synthetic_index_exact_term(
            self.user_id,
            "synthetic-index-ref",
            user_record.text,
            source_import_id=source_import_id,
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
        bindings = self._seed_import_bindings((record,))
        self.storage.replace_v06_synthetic_index_snapshot(
            self.user_id, (record,), _spec(), source_import_bindings=bindings
        )
        result = self.storage.replace_v06_synthetic_index_snapshot(
            self.user_id,
            (record,),
            _spec(),
            source_import_bindings=bindings,
            delete_source_record_ids=("source-a",),
        )

        self.assertEqual(result["state"], "empty")
        self.assertIsNone(self._active(bindings[record.corpus_record_id]))


if __name__ == "__main__":
    unittest.main()
