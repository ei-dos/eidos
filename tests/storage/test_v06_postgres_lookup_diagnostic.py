"""Guarded disposable-PostgreSQL diagnostic integration checks."""

from __future__ import annotations

import json
import os
import subprocess
import unittest
from unittest.mock import patch

from scripts.v06.run_postgres_exact_lookup_diagnostic import (
    DiagnosticError,
    run_diagnostic,
    validate_diagnostic_report,
    validate_disposable_database_url,
)


DATABASE_URL = os.environ.get("V02_SYNTHETIC_DATABASE_URL")
CLUSTER_PID = os.environ.get("EIDOS_V06_DIAGNOSTIC_CLUSTER_PID")


class V06PostgresLookupDiagnosticGuardTests(unittest.TestCase):
    def test_only_the_named_fresh_loopback_synthetic_target_is_allowed(self) -> None:
        for database_url in (
            "postgresql://eidos_test@127.0.0.1:51666/eidos_v06_index_old_synthetic",
            "postgresql://eidos_test@127.0.0.1:55439/eidos_v06_index_old_synthetic",
            "postgresql://eidos_test@localhost:55447/eidos_v06_index_run_synthetic",
            "postgresql://eidos_test@127.0.0.1:5432/eidos_v06_index_run_synthetic",
            "postgresql://eidos_test:secret@127.0.0.1:55447/eidos_v06_index_run_synthetic",
            "postgresql://eidos_test@127.0.0.1:55447/production",
        ):
            with self.subTest(database_url=database_url):
                with self.assertRaises(DiagnosticError):
                    validate_disposable_database_url(database_url)

    def test_libpq_query_and_fragment_overrides_fail_before_migration_or_connect(self) -> None:
        base = "postgresql://eidos_test@127.0.0.1:55447/eidos_v06_index_run_synthetic"
        overrides = (
            "?hostaddr=127.0.0.2",
            "?host=other.example",
            "?port=55448",
            "?service=other",
            "?sslmode=disable",
            "?sslrootcert=/tmp/cert",
            "?options=-csearch_path=public",
            "?application_name=override",
            "?",
            "#fragment",
        )
        with (
            patch("scripts.v06.run_postgres_exact_lookup_diagnostic.apply_migrations") as migrate,
            patch("scripts.v06.run_postgres_exact_lookup_diagnostic.psycopg.connect") as connect,
        ):
            for override in overrides:
                with self.subTest(override=override):
                    with self.assertRaises(DiagnosticError):
                        run_diagnostic(base + override, cluster_postmaster_pid=33924)
            migrate.assert_not_called()
            connect.assert_not_called()

    def test_wrong_listener_pid_fails_before_migration_or_connect(self) -> None:
        database_url = "postgresql://eidos_test@127.0.0.1:55447/eidos_v06_index_run_synthetic"
        lsof_result = subprocess.CompletedProcess(
            args=["lsof"], returncode=0, stdout="99999\n", stderr=""
        )
        with (
            patch("scripts.v06.run_postgres_exact_lookup_diagnostic.subprocess.run", return_value=lsof_result),
            patch("scripts.v06.run_postgres_exact_lookup_diagnostic.apply_migrations") as migrate,
            patch("scripts.v06.run_postgres_exact_lookup_diagnostic.psycopg.connect") as connect,
        ):
            with self.assertRaisesRegex(DiagnosticError, "DISPOSABLE_CLUSTER_OWNER_MISMATCH"):
                run_diagnostic(database_url, cluster_postmaster_pid=34284)
            migrate.assert_not_called()
            connect.assert_not_called()

    def test_allowed_disposable_database_target_shape_is_accepted(self) -> None:
        database_url = "postgresql://eidos_test@127.0.0.1:55447/eidos_v06_index_run_synthetic"
        host, port, database_name = validate_disposable_database_url(database_url)
        self.assertEqual(host, "127.0.0.1")
        self.assertEqual(port, 55447)
        self.assertTrue(database_name.startswith("eidos_v06_index_"))
        self.assertTrue(database_name.endswith("_synthetic"))


@unittest.skipUnless(DATABASE_URL and CLUSTER_PID, "owned disposable PostgreSQL diagnostic target is not configured")
class V06PostgresLookupDiagnosticIntegrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.report = run_diagnostic(DATABASE_URL, int(CLUSTER_PID))

    def test_database_lookup_feeds_content_free_hit_and_abstention_telemetry(self) -> None:
        report = self.report
        validate_diagnostic_report(report)
        serialized = json.dumps(report, sort_keys=True)

        self.assertEqual(report["formal_status"], "PREPARATION_ONLY")
        self.assertEqual(report["evaluation_status"], "NOT_EVALUATED")
        self.assertEqual(report["m6_pinned_measurement_dependency"], "UNVERIFIED")
        self.assertEqual(report["outcome_counts"], {"lookup_calls": 2, "hits": 1, "abstentions": 1})
        self.assertEqual(report["environment"]["database_name"], DATABASE_URL.rsplit("/", 1)[-1])
        self.assertEqual(report["environment"]["server_address"], "127.0.0.1")
        self.assertEqual(report["environment"]["server_port"], 55447)
        self.assertEqual(report["environment"]["cluster_postmaster_pid"], int(CLUSTER_PID))
        self.assertEqual(report["lookups"][0]["retrieval_outcome"], "HIT")
        self.assertEqual(report["lookups"][1]["retrieval_outcome"], "ABSTENTION")
        self.assertEqual(report["lookups"][1]["abstention_reason"], "NO_EXACT_HIT")
        self.assertTrue(all(
            lookup["duration_origin"] == "MEASURED_AROUND_CANONICAL_STORAGE_LOOKUP_CALL"
            for lookup in report["lookups"]
        ))
        for forbidden in (
            "I enjoy morning walks.",
            "synthetic phrase with no posting",
            "message-synthetic-m4-001",
            "content-synthetic-m4-001",
            "source_record_id",
            "tenant_id",
            "database_url",
        ):
            self.assertNotIn(forbidden, serialized)
        self.assertNotIn("p50", serialized.lower())
        self.assertNotIn("p95", serialized.lower())

    def test_diagnostic_output_allowlist_rejects_content_fields(self) -> None:
        report = self.report
        changed = dict(report)
        changed["query_text"] = "forbidden synthetic test content"
        with self.assertRaisesRegex(DiagnosticError, "DIAGNOSTIC_REPORT_FIELDS_INVALID"):
            validate_diagnostic_report(changed)


if __name__ == "__main__":
    unittest.main()
