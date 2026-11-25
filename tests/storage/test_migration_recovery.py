"""Focused migration recovery checks; the upgrade fixture requires an empty test DB."""
from pathlib import Path
import os
import shutil
import tempfile
import unittest
from unittest.mock import patch

import psycopg

from eidos.storage import CanonicalStorage
from eidos.storage import migrations
from tests.storage.test_postgres_storage import load_records


class MigrationPreflightTests(unittest.TestCase):
    def test_duplicate_versions_fail_before_database_connection(self):
        with tempfile.TemporaryDirectory() as directory:
            for name in ("001_first.sql", "001_collision.sql"):
                Path(directory, name).write_text("SELECT 1;")
            with patch.object(migrations, "MIGRATION_DIRECTORY", Path(directory)), patch.object(
                migrations.psycopg, "connect", side_effect=AssertionError("must not connect")
            ):
                with self.assertRaisesRegex(migrations.MigrationError, "DUPLICATE_MIGRATION_VERSION"):
                    migrations.apply_migrations("unused")


@unittest.skipUnless(os.environ.get("MIGRATION_TEST_DATABASE_URL"), "dedicated empty upgrade DB required")
class MigrationUpgradeTests(unittest.TestCase):
    def test_populated_m3_upgrade_replay_and_unknown_history_rejection(self):
        url = os.environ["MIGRATION_TEST_DATABASE_URL"]
        with psycopg.connect(url) as connection:
            self.assertTrue(connection.execute("SELECT current_database()").fetchone()[0].startswith("eidos_repair_"))
            self.assertIsNone(connection.execute("SELECT to_regclass('public.source_imports')").fetchone()[0])
        original_directory = migrations.MIGRATION_DIRECTORY
        records = load_records("synthetic-m3-upgrade")
        with tempfile.TemporaryDirectory() as directory:
            for source in original_directory.glob("*.sql"):
                if int(source.name[:3]) <= 2:
                    shutil.copyfile(source, Path(directory, source.name))
            with patch.object(migrations, "MIGRATION_DIRECTORY", Path(directory)):
                self.assertEqual(migrations.apply_migrations(url), ["001", "002"])
        # Do not manufacture accepted_at for populated pre-lifecycle databases.
        record = records["source_import"]
        columns = list(record)
        values = [psycopg.types.json.Jsonb(v) if isinstance(v, (dict, list)) else v for v in record.values()]
        with psycopg.connect(url) as connection:
            connection.execute(psycopg.sql.SQL("INSERT INTO source_imports ({}) VALUES ({})").format(
                psycopg.sql.SQL(",").join(map(psycopg.sql.Identifier, columns)),
                psycopg.sql.SQL(",").join(psycopg.sql.Placeholder() for _ in values)), values)
        with self.assertRaisesRegex(migrations.MigrationError, "ACCEPTANCE_BACKFILL_REQUIRED"):
            migrations.apply_migrations(url)
        with psycopg.connect(url) as connection:
            connection.execute("DELETE FROM source_imports")
        with tempfile.TemporaryDirectory() as directory:
            for source in original_directory.glob("*.sql"):
                if int(source.name[:3]) <= 13:
                    shutil.copyfile(source, Path(directory, source.name))
            with patch.object(migrations, "MIGRATION_DIRECTORY", Path(directory)):
                self.assertEqual(len(migrations.apply_migrations(url)), 11)
        storage = CanonicalStorage(url)
        records = load_records("synthetic-m3-upgrade")
        storage.create_source_import("synthetic-m3-upgrade", records["source_import"])
        for message in records["messages"]:
            storage.create_message("synthetic-m3-upgrade", message)
        lifecycle = storage.get_import_lifecycle("synthetic-m3-upgrade", records["source_import"]["source_import_id"])
        self.assertEqual(migrations.apply_migrations(url), ["014", "015", "016"])
        self.assertEqual(migrations.apply_migrations(url), [])
        self.assertEqual(storage.list_messages("synthetic-m3-upgrade", records["source_import"]["source_import_id"]), records["messages"])
        self.assertEqual(storage.get_import_lifecycle("synthetic-m3-upgrade", records["source_import"]["source_import_id"]), lifecycle)
        # Both an unknown ID and a changed historical checksum must fail closed.
        for sql in ("INSERT INTO eidos_schema_migrations(version,checksum) VALUES ('999','unknown')",
                    "UPDATE eidos_schema_migrations SET checksum='unknown' WHERE version='003'"):
            with psycopg.connect(url) as connection:
                original_rows = connection.execute("SELECT version,checksum FROM eidos_schema_migrations ORDER BY version").fetchall()
                connection.execute(sql)
            try:
                with self.assertRaisesRegex(migrations.MigrationError, "UNSUPPORTED_MIGRATION_HISTORY"):
                    migrations.apply_migrations(url)
            finally:
                with psycopg.connect(url) as connection:
                    connection.execute("DELETE FROM eidos_schema_migrations")
                    for row in original_rows:
                        connection.execute("INSERT INTO eidos_schema_migrations(version,checksum) VALUES (%s,%s)", row)


if __name__ == "__main__":
    unittest.main()
