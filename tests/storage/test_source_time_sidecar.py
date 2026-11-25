from __future__ import annotations

import copy
import json
import os
from urllib.parse import urlsplit, urlunsplit
import unittest
from pathlib import Path
from time import sleep
from uuid import uuid4

import psycopg
from psycopg.errors import CheckViolation, InsufficientPrivilege

from eidos.storage import CanonicalStorage, RecordConflict, StorageValidationError
from eidos.storage.migrations import apply_migrations


ROOT = Path(__file__).resolve().parents[2]
FIXTURE_PATH = ROOT / "evals/fixtures/vertical-slice-synthetic-v1.json"
DATABASE_URL = os.environ.get("DATABASE_URL")


def synthetic_records(user_id: str) -> dict:
    fixture = json.loads(FIXTURE_PATH.read_text(encoding="utf-8"))
    records = copy.deepcopy(fixture["expected_records"])
    records["source_import"]["user_id"] = user_id
    for message in records["messages"]:
        message["user_id"] = user_id
    return records


@unittest.skipUnless(DATABASE_URL, "DATABASE_URL is not configured")
class SourceTimeSidecarStorageTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        apply_migrations(DATABASE_URL)

    def setUp(self):
        self.user_id = f"source-time-sidecar-test-{uuid4()}"
        self.records = synthetic_records(self.user_id)
        self.storage = CanonicalStorage(DATABASE_URL)
        source_import = self.records["source_import"]
        self.storage.create_source_import(self.user_id, source_import)
        self.messages = [
            self.storage.create_message(self.user_id, message)
            for message in self.records["messages"]
        ]

    def tearDown(self):
        with psycopg.connect(DATABASE_URL) as connection:
            with connection.transaction():
                connection.execute(
                    "SELECT set_config('eidos.tenant_id', %s, true)",
                    (self.user_id,),
                )
                connection.execute(
                    "DELETE FROM message_source_time_sidecars WHERE user_id = %s",
                    (self.user_id,),
                )
                connection.execute(
                    "DELETE FROM message_content_parts WHERE user_id = %s",
                    (self.user_id,),
                )
                connection.execute(
                    "DELETE FROM messages WHERE user_id = %s", (self.user_id,)
                )
                connection.execute(
                    "DELETE FROM source_imports WHERE user_id = %s", (self.user_id,)
                )

    def _sidecar_record(
        self, message: dict, adapter_version: str = "synthetic-adapter-v1"
    ) -> dict:
        return {
            "contract_version": "1",
            "user_id": self.user_id,
            "source_import_id": message["source_import_id"],
            "message_id": message["message_id"],
            "adapter_version": adapter_version,
            "source_field_path": ["metadata", "timestamp"],
            "raw_timestamp": "2030-06-01T12:34:56.1200+09:00",
            "status": "present",
            "timezone_present": True,
            "fractional_precision": 4,
            "parsed_instant": None,
            "semantics_evidence_ref": None,
        }

    def _insert_present_sidecar(
        self, message: dict, adapter_version: str = "synthetic-adapter-v1"
    ):
        return self.storage.create_source_time_sidecar(
            self.user_id, self._sidecar_record(message, adapter_version)
        )

    def _insert_directly(
        self,
        message: dict,
        *,
        tenant_id: str,
        adapter_version: str,
        raw_timestamp: str,
        parsed_instant: str | None = None,
        semantics_evidence_ref: str | None = None,
    ):
        with psycopg.connect(DATABASE_URL) as connection:
            with connection.transaction():
                connection.execute(
                    "SELECT set_config('eidos.tenant_id', %s, true)",
                    (tenant_id,),
                )
                connection.execute(
                    """INSERT INTO message_source_time_sidecars (
                           user_id, source_import_id, message_id, contract_version,
                           adapter_version, source_field_path, raw_timestamp, status,
                           timezone_present, fractional_precision, parsed_instant,
                           semantics_evidence_ref
                       ) VALUES (
                           %s, %s, %s, '1', %s, %s, %s, 'present', true, 4, %s, %s
                       )""",
                    (
                        self.user_id,
                        message["source_import_id"],
                        message["message_id"],
                        adapter_version,
                        ["metadata", "timestamp"],
                        raw_timestamp,
                        parsed_instant,
                        semantics_evidence_ref,
                    ),
                )

    def _active_sidecar_count(self, message_id: str, tenant_id: str | None = None) -> int:
        with psycopg.connect(DATABASE_URL) as connection:
            with connection.transaction():
                connection.execute(
                    "SELECT set_config('eidos.tenant_id', %s, true)",
                    (tenant_id or self.user_id,),
                )
                return connection.execute(
                    """SELECT count(*) FROM active_message_source_time_sidecars
                       WHERE user_id = %s AND message_id = %s""",
                    (self.user_id, message_id),
                ).fetchone()[0]

    def test_repository_round_trips_source_time_statuses_by_adapter_version(self):
        message = self.messages[0]
        premature_parse = self._sidecar_record(message, "synthetic-premature-parse-v1")
        premature_parse["parsed_instant"] = "2030-06-01T03:34:56.1200Z"
        premature_parse["semantics_evidence_ref"] = "synthetic-doc-ref-only"
        with self.assertRaisesRegex(
            StorageValidationError, "SOURCE_TIME_INSTANT_NOT_APPROVED"
        ):
            self.storage.create_source_time_sidecar(self.user_id, premature_parse)

        records = []
        for status, adapter_version, raw_timestamp in (
            ("present", "synthetic-present-v1", "2030-06-01T12:34:56.1200+09:00"),
            ("missing", "synthetic-missing-v1", None),
            ("unknown", "synthetic-unknown-v1", None),
            ("unparsed", "synthetic-unparsed-v1", "synthetic malformed timestamp"),
        ):
            record = self._sidecar_record(message, adapter_version)
            record["status"] = status
            record["raw_timestamp"] = raw_timestamp
            if status in {"missing", "unknown", "unparsed"}:
                record["timezone_present"] = None
                record["fractional_precision"] = None
            self.storage.create_source_time_sidecar(self.user_id, record)
            records.append(record)

        stored = self.storage.list_source_time_sidecars(
            self.user_id,
            message["source_import_id"],
            message["message_id"],
        )
        self.assertEqual(
            {record["status"]: record for record in stored},
            {record["status"]: record for record in records},
        )
        self.assertTrue(all(record["parsed_instant"] is None for record in stored))

    def test_active_view_write_fence_and_message_purge_cascade(self):
        first, second = self.messages
        first_record = self._insert_present_sidecar(first)
        self.assertEqual(first_record, self._sidecar_record(first))
        self.assertEqual(
            self._insert_present_sidecar(first),
            first_record,
            "replaying an identical adapter version should be idempotent",
        )
        conflicting = self._sidecar_record(first)
        conflicting["raw_timestamp"] = "2030-06-01T12:34:56.1201+09:00"
        with self.assertRaises(RecordConflict):
            self.storage.create_source_time_sidecar(self.user_id, conflicting)
        self._insert_present_sidecar(second)
        self.assertEqual(self._active_sidecar_count(first["message_id"]), 1)
        self.assertEqual(self._active_sidecar_count(second["message_id"]), 1)
        self.assertEqual(
            self.storage.list_source_time_sidecars(
                self.user_id,
                first["source_import_id"],
                first["message_id"],
            ),
            [first_record],
        )
        with psycopg.connect(DATABASE_URL) as connection:
            with connection.transaction():
                bypasses_rls = connection.execute(
                    """SELECT rolsuper OR rolbypassrls FROM pg_roles
                       WHERE rolname = current_user"""
                ).fetchone()[0]
                connection.execute(
                    "SELECT set_config('eidos.tenant_id', %s, true)",
                    (self.user_id,),
                )
                if bypasses_rls:
                    with self.assertRaises(CheckViolation):
                        with connection.transaction():
                            connection.execute(
                                """UPDATE message_source_time_sidecars
                                   SET raw_timestamp = 'modified synthetic timestamp'
                                   WHERE user_id = %s AND source_import_id = %s AND message_id = %s""",
                                (self.user_id, first["source_import_id"], first["message_id"]),
                            )
                else:
                    updated = connection.execute(
                        """UPDATE message_source_time_sidecars
                           SET raw_timestamp = 'modified synthetic timestamp'
                           WHERE user_id = %s AND source_import_id = %s AND message_id = %s""",
                        (self.user_id, first["source_import_id"], first["message_id"]),
                    ).rowcount
                    self.assertEqual(updated, 0, "application role UPDATE should be filtered by RLS")
                stored_raw_timestamp = connection.execute(
                    """SELECT raw_timestamp FROM active_message_source_time_sidecars
                       WHERE user_id = %s AND source_import_id = %s AND message_id = %s""",
                    (self.user_id, first["source_import_id"], first["message_id"]),
                ).fetchone()[0]
        self.assertEqual(stored_raw_timestamp, first_record["raw_timestamp"])
        database_url_parts = urlsplit(DATABASE_URL)
        owner_database_url = urlunsplit((
            database_url_parts.scheme,
            "eidos_sidecar_admin@" + database_url_parts.netloc.rsplit("@", 1)[-1],
            database_url_parts.path,
            database_url_parts.query,
            database_url_parts.fragment,
        ))
        with psycopg.connect(owner_database_url) as connection:
            with connection.transaction():
                with self.assertRaises(CheckViolation):
                    with connection.transaction():
                        connection.execute(
                            """UPDATE message_source_time_sidecars
                               SET raw_timestamp = 'modified by owner'
                               WHERE user_id = %s AND source_import_id = %s AND message_id = %s""",
                            (self.user_id, first["source_import_id"], first["message_id"]),
                        )
        with self.assertRaises(CheckViolation):
            self._insert_directly(
                first,
                tenant_id=self.user_id,
                adapter_version="premature-parsed-instant-v1",
                raw_timestamp="2030-06-01T12:34:56.1200+09:00",
                parsed_instant="2030-06-01T03:34:56.1200Z",
                semantics_evidence_ref="source-doc://synthetic-reference-only",
            )
        self.assertEqual(
            self.storage.list_source_time_sidecars(
                "another-synthetic-tenant",
                second["source_import_id"],
                second["message_id"],
            ),
            [],
        )
        if not bypasses_rls:
            with self.assertRaises(InsufficientPrivilege):
                self._insert_directly(
                    second,
                    tenant_id="another-synthetic-tenant",
                    adapter_version="wrong-tenant-adapter",
                    raw_timestamp="2030-06-01T12:34:56.1200+09:00",
                )
        with self.assertRaises(CheckViolation):
            self._insert_directly(
                second,
                tenant_id=self.user_id,
                adapter_version="overlong-timestamp-adapter",
                raw_timestamp="x" * 513,
            )

        with psycopg.connect(DATABASE_URL) as connection:
            with connection.transaction():
                connection.execute(
                    "SELECT set_config('eidos.tenant_id', %s, true)",
                    (self.user_id,),
                )
                connection.execute(
                    "DELETE FROM message_content_parts WHERE user_id = %s AND message_id = %s",
                    (self.user_id, first["message_id"]),
                )
                connection.execute(
                    "DELETE FROM messages WHERE user_id = %s AND message_id = %s",
                    (self.user_id, first["message_id"]),
                )
        self.assertEqual(self._active_sidecar_count(first["message_id"]), 0)

        self.storage.request_import_deletion(
            self.user_id, self.records["source_import"]["source_import_id"]
        )
        self.assertEqual(self._active_sidecar_count(second["message_id"]), 0)
        with self.assertRaises(CheckViolation):
            self._insert_present_sidecar(second, adapter_version="synthetic-adapter-v2")

    def test_expired_import_fences_sidecar_reads_and_writes(self):
        message = self.messages[0]
        self._insert_present_sidecar(message)
        with psycopg.connect(DATABASE_URL) as connection:
            with connection.transaction():
                connection.execute(
                    "ALTER TABLE source_imports DISABLE TRIGGER source_import_lifecycle_guard"
                )
                connection.execute(
                    """UPDATE source_imports
                       SET accepted_at = transaction_timestamp() - interval '2 years'
                       WHERE user_id = %s AND source_import_id = %s""",
                    (self.user_id, self.records["source_import"]["source_import_id"]),
                )
                connection.execute(
                    "ALTER TABLE source_imports ENABLE TRIGGER source_import_lifecycle_guard"
                )
        self.assertEqual(self._active_sidecar_count(message["message_id"]), 0)
        with self.assertRaises(CheckViolation):
            self._insert_present_sidecar(message, adapter_version="synthetic-adapter-v2")

    def test_long_transaction_observes_expiry_at_statement_time(self):
        message = self.messages[0]
        with psycopg.connect(DATABASE_URL) as connection:
            with connection.transaction():
                connection.execute(
                    "SELECT set_config('eidos.tenant_id', %s, true)",
                    (self.user_id,),
                )
                connection.execute(
                    "ALTER TABLE source_imports DISABLE TRIGGER source_import_lifecycle_guard"
                )
                connection.execute(
                    """UPDATE source_imports
                       SET accepted_at = statement_timestamp() - interval '1 year'
                                         + interval '2 seconds'
                       WHERE user_id = %s AND source_import_id = %s""",
                    (self.user_id, self.records["source_import"]["source_import_id"]),
                )
                connection.execute(
                    "ALTER TABLE source_imports ENABLE TRIGGER source_import_lifecycle_guard"
                )
                connection.execute(
                    """INSERT INTO message_source_time_sidecars (
                           user_id, source_import_id, message_id, contract_version,
                           adapter_version, source_field_path, raw_timestamp, status,
                           timezone_present, fractional_precision, parsed_instant,
                           semantics_evidence_ref
                       ) VALUES (
                           %s, %s, %s, '1', 'before-expiry-v1', %s,
                           '2030-06-01T12:34:56Z', 'present', true, 0, NULL, NULL
                       )""",
                    (
                        self.user_id,
                        message["source_import_id"],
                        message["message_id"],
                        ["metadata", "timestamp"],
                    ),
                )
                self.assertEqual(
                    connection.execute(
                        """SELECT count(*) FROM active_message_source_time_sidecars
                           WHERE user_id = %s AND message_id = %s""",
                        (self.user_id, message["message_id"]),
                    ).fetchone()[0],
                    1,
                )
                sleep(2.1)
                self.assertEqual(
                    connection.execute(
                        """SELECT count(*) FROM active_message_source_time_sidecars
                           WHERE user_id = %s AND message_id = %s""",
                        (self.user_id, message["message_id"]),
                    ).fetchone()[0],
                    0,
                )
                with self.assertRaises(CheckViolation):
                    with connection.transaction():
                        connection.execute(
                            """INSERT INTO message_source_time_sidecars (
                                   user_id, source_import_id, message_id, contract_version,
                                   adapter_version, source_field_path, raw_timestamp, status,
                                   timezone_present, fractional_precision, parsed_instant,
                                   semantics_evidence_ref
                               ) VALUES (
                                   %s, %s, %s, '1', 'after-expiry-v1', %s,
                                   '2030-06-01T12:34:56Z', 'present', true, 0, NULL, NULL
                               )""",
                            (
                                self.user_id,
                                message["source_import_id"],
                                message["message_id"],
                                ["metadata", "timestamp"],
                            ),
                        )


if __name__ == "__main__":
    unittest.main()
