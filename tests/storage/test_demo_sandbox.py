from __future__ import annotations

import os
import unittest
from urllib.parse import quote

import psycopg

from eidos.storage.demo_sandbox import reset_demo_database


class DemoSandboxUrlTests(unittest.TestCase):
    def test_rejects_non_postgresql_remote_and_non_demo_targets(self):
        for url in (
            "sqlite:///eidos_demo_local",
            "postgresql://localhost/production",
            "postgresql://db.example.com/eidos_demo_remote",
            "postgresql:///eidos_demo_remote?host=db.example.com",
            "postgresql:///eidos_demo_remote?service=remote-demo",
            "postgresql:///eidos_demo_remote?hostaddr=203.0.113.8",
            "postgresql:///eidos_demo_safe?dbname=production",
        ):
            with self.subTest(url=url), self.assertRaises(ValueError):
                reset_demo_database(url)


@unittest.skipUnless(os.environ.get("EIDOS_DEMO_SANDBOX_TEST_DATABASE_URL"),
                     "dedicated disposable eidos_demo_* database not configured")
class DemoSandboxResetTests(unittest.TestCase):
    def test_reset_reapplies_migrations_and_leaves_no_application_rows(self):
        database_url = os.environ["EIDOS_DEMO_SANDBOX_TEST_DATABASE_URL"]
        reset_demo_database(database_url)
        with psycopg.connect(database_url) as connection:
            connection.execute(
                "INSERT INTO tenant_lifecycle_controls (user_id) VALUES (%s)",
                ("synthetic-demo-reset-tenant",),
            )
        result = reset_demo_database(database_url)
        self.assertEqual(result["state"], "reset")
        with psycopg.connect(database_url) as connection:
            migration_versions = [row[0] for row in connection.execute(
                "SELECT version FROM eidos_schema_migrations ORDER BY version"
            ).fetchall()]
            self.assertEqual(migration_versions, result["applied_versions"])
            self.assertEqual(connection.execute(
                "SELECT count(*) FROM tenant_lifecycle_controls WHERE user_id=%s",
                ("synthetic-demo-reset-tenant",),
            ).fetchone()[0], 0)
            tables = connection.execute(
                """SELECT tablename FROM pg_tables
                   WHERE schemaname='public' AND tablename <> 'eidos_schema_migrations'"""
            ).fetchall()
            for (table,) in tables:
                count = connection.execute(
                    psycopg.sql.SQL("SELECT count(*) FROM {}").format(
                        psycopg.sql.Identifier("public", table)
                    )
                ).fetchone()[0]
                self.assertEqual(count, 0, table)
