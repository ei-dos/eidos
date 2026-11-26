"""Focused callback regression for cancellation status mapping."""

from __future__ import annotations

import importlib
from pathlib import Path
import sys
from types import SimpleNamespace
import tempfile
import unittest
from unittest.mock import patch


DAG_DIRECTORY = Path(__file__).resolve().parents[1] / "dags"
sys.path.insert(0, str(DAG_DIRECTORY))
batch_dag = importlib.import_module("eidos_synthetic_release_batch")


class FailureStatusTests(unittest.TestCase):
    def test_status_writer_rejects_symlinked_artifact_root_ancestor(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            target = base / "target"
            target.mkdir()
            alias = base / "alias"
            alias.symlink_to(target, target_is_directory=True)
            artifact_root = alias / "airflow"
            status_path = artifact_root / "artifacts" / "v03" / "operator-status" / "latest-attempt.json"
            with patch.object(batch_dag, "_status_path", return_value=status_path), patch.object(
                batch_dag, "ARTIFACT_ROOT", artifact_root,
            ):
                with self.assertRaisesRegex(RuntimeError, "OPERATOR_STATUS_PATH_INVALID"):
                    batch_dag._write_status({"schema_version": 1})

            self.assertFalse((target / "airflow").exists())

    def test_status_writer_does_not_follow_predictable_temp_symlink(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            artifact_root = Path(directory)
            status_directory = artifact_root / "artifacts" / "v03" / "operator-status"
            status_directory.mkdir(parents=True)
            status_path = status_directory / "latest-attempt.json"
            published = Path(directory) / "published.json"
            published.write_text("published", encoding="utf-8")
            (status_directory / "latest-attempt.tmp").symlink_to(published)
            with patch.object(batch_dag, "_status_path", return_value=status_path), patch.object(
                batch_dag, "ARTIFACT_ROOT", artifact_root,
            ):
                batch_dag._write_status({"schema_version": 1})

            self.assertEqual(published.read_text(encoding="utf-8"), "published")
            self.assertTrue((status_directory / "latest-attempt.tmp").is_symlink())
            self.assertEqual(status_path.read_text(encoding="utf-8"), '{"schema_version":1}\n')

    def test_cancel_signal_does_not_hide_failure_before_cancel_point(self) -> None:
        run_id = "manual__v03-test"
        initial = {
            "schema_version": 1,
            "latest_attempt": {
                "attempt_id": run_id,
                "run_key": "a" * 64,
                "release_id": "v03-m4-synthetic-release-v1",
                "state": "running",
                "attempt_number": 1,
                "started_at": "2026-11-26T00:00:00Z",
                "finished_at": None,
                "stage_states": {
                    "validate_release": "succeeded",
                    "aggregate": "running",
                    "validate_artifact": "not_run",
                    "publish": "not_run",
                },
                "safe_error_category": None,
            },
        }
        writes: list[dict[str, object]] = []
        context = {
            "dag_run": SimpleNamespace(run_id=run_id, conf={"demo_cancel_after_aggregate": True}),
            "task_instance": SimpleNamespace(
                task_id="aggregate",
                try_number=2,
                max_tries=1,
                xcom_pull=lambda **kwargs: None,
            ),
            "exception": ValueError("SAFE_TEST_FAILURE"),
        }
        with patch.object(batch_dag, "_read_status", return_value=initial), patch.object(
            batch_dag, "_write_status", side_effect=writes.append,
        ):
            batch_dag._on_failure(context)

        self.assertEqual(len(writes), 1)
        attempt = writes[0]["latest_attempt"]
        self.assertEqual(attempt["state"], "failed")
        self.assertEqual(attempt["safe_error_category"], "permanent_processing")
        self.assertEqual(attempt["stage_states"]["aggregate"], "failed")

    def test_failure_callback_preserves_explicit_cancel_marker(self) -> None:
        run_id = "manual__v03-test"
        initial = {
            "latest_attempt": {
                "attempt_id": run_id,
                "state": "cancelled",
                "stage_states": {"validate_artifact": "cancelled"},
            },
        }
        context = {
            "dag_run": SimpleNamespace(run_id=run_id, conf={"demo_cancel_after_aggregate": True}),
            "task_instance": SimpleNamespace(task_id="validate_artifact", try_number=1, max_tries=1),
            "exception": RuntimeError("SAFE_TEST_CANCELLATION"),
        }
        with patch.object(batch_dag, "_read_status", return_value=initial), patch.object(
            batch_dag, "_write_status",
        ) as write_status:
            batch_dag._on_failure(context)

        write_status.assert_not_called()


if __name__ == "__main__":
    unittest.main()
