from __future__ import annotations

import json
from pathlib import Path
import shutil
import tempfile
from threading import Thread
import unittest
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from http.server import ThreadingHTTPServer

from eidos.analytics.runner import AnalyticsRunError, PINNED_DUCKDB_VERSION, run_local_analytics
from eidos.analytics.service import build_analytics_payload, make_handler
from eidos.analytics.artifacts import list_published_artifacts, reset_incomplete_staging


REPOSITORY_ROOT = Path(__file__).resolve().parents[2]
_FIXTURE_FILES = (
    "evals/fixtures/m4-synthetic-journey-v1.json",
    "evals/fixtures/v04-analytics-release-v1.json",
    "configs/v04/aggregate-v1.json",
    "prototypes/v04/index.html",
    "prototypes/v04/app.js",
    "prototypes/v04/styles.css",
)


class LocalAnalyticsAcceptanceTests(unittest.TestCase):
    def test_run_publish_replay_and_read_api_are_content_free(self) -> None:
        try:
            import duckdb
        except ImportError:
            self.skipTest("Optional v0.4 analytics extra is not installed")
        if duckdb.__version__ != PINNED_DUCKDB_VERSION:
            self.skipTest("The pinned v0.4 DuckDB runtime is not installed")

        with tempfile.TemporaryDirectory(prefix="eidos-v04-acceptance-") as temporary:
            root = Path(temporary) / "repository"
            for relative in _FIXTURE_FILES:
                destination = root / relative
                destination.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(REPOSITORY_ROOT / relative, destination)

            first = run_local_analytics(
                root, attempt_id="acceptance-first", code_revision="a" * 40,
            )
            replay = run_local_analytics(
                root, attempt_id="acceptance-replay", code_revision="a" * 40,
            )

            self.assertEqual(first.run_key, replay.run_key)
            self.assertEqual(first.parquet_sha256, replay.parquet_sha256)
            self.assertEqual(first.published_at, replay.published_at)
            self.assertEqual(first.row_count, 3)
            self.assertEqual(set(first.dimensions), {"role", "locale", "time_status"})

            payload = build_analytics_payload(root, first.run_key)
            self.assertEqual(payload["schema_version"], 1)
            self.assertEqual(payload["latest_attempt"]["state"], "succeeded")
            self.assertEqual(payload["latest_attempt"]["attempt_id"], "acceptance-replay")
            self.assertIsNotNone(payload["latest_attempt"]["started_at"])
            self.assertIsNotNone(payload["latest_attempt"]["finished_at"])
            selected = payload["selected_artifact"]
            self.assertIsInstance(selected, dict)
            self.assertEqual(selected["denominator"], 1)
            self.assertEqual(selected["manifest_version"], 1)
            self.assertIsNone(selected["analysis_period"])
            serialized = json.dumps(payload, sort_keys=True)
            self.assertNotIn("I enjoy morning walks.", serialized)
            self.assertNotIn("message-synthetic-m4-001", serialized)
            self.assertNotIn("content-synthetic-m4-001", serialized)

            with patch("eidos.analytics.runner.duckdb.connect", side_effect=RuntimeError("private failure detail")):
                with self.assertRaisesRegex(AnalyticsRunError, "PARQUET_WRITE_FAILED"):
                    run_local_analytics(
                        root, attempt_id="acceptance-failure", code_revision="a" * 40,
                    )
            failed_payload = build_analytics_payload(root, first.run_key)
            self.assertEqual(failed_payload["latest_attempt"]["state"], "failed")
            self.assertEqual(len(failed_payload["available_artifacts"]), 1)
            canonical_root = root.resolve(strict=True)
            self.assertEqual(reset_incomplete_staging(canonical_root, release_id=first.release_id), 1)
            self.assertEqual(len(list_published_artifacts(canonical_root, release_id=first.release_id)), 1)

            static_root = root / "prototypes/v04"
            server = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(root, static_root))
            thread = Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                base_url = f"http://127.0.0.1:{server.server_port}"
                with urlopen(f"{base_url}/", timeout=5) as response:
                    self.assertEqual(response.status, 200)
                    self.assertIn(b"Local analytics explorer", response.read())
                with urlopen(f"{base_url}/api/v04/analytics?run_key={first.run_key}", timeout=5) as response:
                    body = response.read()
                    self.assertEqual(response.status, 200)
                    self.assertNotIn(b"I enjoy morning walks.", body)
                with self.assertRaises(HTTPError) as error:
                    urlopen(Request(f"{base_url}/api/v04/analytics", method="POST"), timeout=5)
                self.assertEqual(error.exception.code, 405)
                error.exception.close()
            finally:
                server.shutdown()
                server.server_close()
                thread.join(timeout=5)


if __name__ == "__main__":
    unittest.main()
