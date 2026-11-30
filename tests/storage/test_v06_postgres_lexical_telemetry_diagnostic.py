"""Guarded synthetic PostgreSQL checks for lexical M7 telemetry wiring."""

from __future__ import annotations

import json
import os
import subprocess
import unittest
from urllib.parse import urlsplit
from unittest.mock import patch

import psycopg

from eidos.retrieval.v06_candidate_telemetry import validate_postgres_lexical_candidate_telemetry_event
from eidos.storage.migrations import apply_migrations
from scripts.v06.run_postgres_lexical_telemetry_diagnostic import (
    DiagnosticError,
    run_diagnostic,
    validate_diagnostic_report,
    validate_disposable_database_url,
)


DATABASE_URL = os.environ.get("V02_SYNTHETIC_DATABASE_URL")
CLUSTER_PID = os.environ.get("EIDOS_V06_M7_CLUSTER_PID")
EXPECTED_PORT = 55449
DATABASE_PREFIX = "eidos_v06_m7_lexical_"


def _validate_target(database_url: str, expected_pid: int) -> None:
    host, port, name = validate_disposable_database_url(database_url)
    if host != "127.0.0.1" or port != EXPECTED_PORT or not name.startswith(DATABASE_PREFIX):
        raise RuntimeError("V06_M7_TEST_TARGET_INVALID")
    result = subprocess.run(
        ["lsof", "-nP", f"-iTCP:{port}", "-sTCP:LISTEN", "-t"],
        check=True,
        capture_output=True,
        text=True,
        timeout=3,
    )
    pids = {line.strip() for line in result.stdout.splitlines() if line.strip().isdigit()}
    if pids != {str(expected_pid)}:
        raise RuntimeError("V06_M7_TEST_CLUSTER_OWNER_MISMATCH")


class V06M7DiagnosticGuardTests(unittest.TestCase):
    def test_query_and_fragment_overrides_fail_before_migration_or_connect(self) -> None:
        base = "postgresql://eidos_test@127.0.0.1:55449/eidos_v06_m7_lexical_run_synthetic"
        overrides = (
            "?hostaddr=127.0.0.2", "?host=other", "?port=55450", "?service=other",
            "?sslmode=disable", "?options=-csearch_path=public", "?application_name=x",
            "?", "#fragment",
        )
        with (
            patch("scripts.v06.run_postgres_lexical_telemetry_diagnostic.apply_migrations") as migrate,
            patch("scripts.v06.run_postgres_lexical_telemetry_diagnostic.psycopg.connect") as connect,
        ):
            for override in overrides:
                with self.subTest(override=override):
                    with self.assertRaises(DiagnosticError):
                        run_diagnostic(base + override, cluster_postmaster_pid=35600)
            migrate.assert_not_called()
            connect.assert_not_called()

    def test_wrong_listener_pid_fails_before_migration_or_connect(self) -> None:
        database_url = "postgresql://eidos_test@127.0.0.1:55449/eidos_v06_m7_lexical_run_synthetic"
        mismatch = subprocess.CompletedProcess(["lsof"], 0, stdout="99999\n", stderr="")
        with (
            patch("scripts.v06.run_postgres_lexical_telemetry_diagnostic.subprocess.run", return_value=mismatch),
            patch("scripts.v06.run_postgres_lexical_telemetry_diagnostic.apply_migrations") as migrate,
            patch("scripts.v06.run_postgres_lexical_telemetry_diagnostic.psycopg.connect") as connect,
        ):
            with self.assertRaisesRegex(DiagnosticError, "DISPOSABLE_CLUSTER_OWNER_MISMATCH"):
                run_diagnostic(database_url, cluster_postmaster_pid=35600)
            migrate.assert_not_called()
            connect.assert_not_called()


@unittest.skipUnless(
    DATABASE_URL and CLUSTER_PID,
    "owned disposable lexical telemetry PostgreSQL target is not configured",
)
class V06M7LexicalTelemetryDiagnosticTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        _validate_target(DATABASE_URL, int(CLUSTER_PID))

    def test_fixed_hit_and_no_hit_are_measured_and_content_free(self) -> None:
        report = run_diagnostic(DATABASE_URL, int(CLUSTER_PID))
        validate_diagnostic_report(report)
        self.assertEqual(report["formal_status"], "PREPARATION_ONLY")
        self.assertEqual(report["evaluation_status"], "NOT_EVALUATED")
        self.assertEqual(report["m6_pinned_measurement_dependency"], "UNVERIFIED")
        self.assertEqual(report["m7_status"], "PLAN")
        self.assertEqual(report["outcome_counts"], {"lookup_calls": 2, "hits": 1, "abstentions": 1})
        self.assertEqual(report["environment"]["server_address"], "127.0.0.1")
        self.assertEqual(report["environment"]["server_port"], EXPECTED_PORT)
        self.assertEqual(report["environment"]["cluster_postmaster_pid"], int(CLUSTER_PID))
        self.assertEqual(report["lookups"][0]["retrieval_outcome"], "HIT")
        self.assertEqual(report["lookups"][1]["retrieval_outcome"], "ABSTENTION")
        self.assertEqual(report["lookups"][1]["abstention_reason"], "NO_LEXICAL_HIT")
        for lookup in report["lookups"]:
            self.assertGreaterEqual(lookup["measured_lookup_elapsed_ns"], 0)
            self.assertEqual(
                lookup["duration_origin"],
                "MEASURED_AROUND_CANONICAL_STORAGE_LEXICAL_LOOKUP_CALL",
            )
            self.assertEqual(
                lookup["telemetry_duration_ms"],
                lookup["measured_lookup_elapsed_ns"] // 1_000_000,
            )
            self.assertEqual(
                lookup["telemetry_duration_status"],
                "CALLER_SUPPLIED_NOT_INDEPENDENTLY_VERIFIED",
            )
            validate_postgres_lexical_candidate_telemetry_event(lookup["telemetry_event"])
        serialized = json.dumps(report, sort_keys=True)
        for forbidden in (
            "I enjoy morning walks.", "enjoy", "synthetic phrase with no posting",
            "message-synthetic-m4-001", "content-synthetic-m4-001", "source_record_id",
            "tenant_id", "database_url", DATABASE_URL,
        ):
            self.assertNotIn(forbidden, serialized)
        self.assertNotIn("p50", serialized.lower())
        self.assertNotIn("p95", serialized.lower())


if __name__ == "__main__":
    unittest.main()
