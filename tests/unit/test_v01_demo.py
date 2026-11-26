from __future__ import annotations

from contextlib import redirect_stdout
from io import StringIO
import json
import os
import unittest
from unittest.mock import patch

from scripts import v01_demo


class V01DemoTests(unittest.TestCase):
    def test_status_outputs_only_content_free_fields(self):
        status = {
            "status": "completed_with_errors",
            "counts": {"accepted": 2, "rejected": 1, "unsupported": 0, "quarantined": 0},
            "job_state_counts": {"succeeded": 1, "failed": 0},
            "safe_error_categories": ["input_validation"],
            "source_text": "SYNTHETIC_PRIVATE_SENTINEL",
            "exception": "TRACEBACK_SENTINEL",
        }
        with (
            patch.dict(os.environ, {"EIDOS_DEMO_DATABASE_URL": "postgresql://localhost/eidos_demo_test"}),
            patch.object(v01_demo, "_load_fixture", return_value=({"import_context": {"user_id": "u", "source_import_id": "i"}}, b"")),
            patch.object(v01_demo, "CanonicalStorage") as storage_type,
        ):
            storage_type.return_value.get_import_status.return_value = status
            output = StringIO()
            with redirect_stdout(output):
                result = v01_demo.main(["status"])
        self.assertEqual(result, 0)
        rendered = output.getvalue()
        self.assertNotIn("SYNTHETIC_PRIVATE_SENTINEL", rendered)
        self.assertNotIn("TRACEBACK_SENTINEL", rendered)
        self.assertEqual(json.loads(rendered), {
            "status": "completed_with_errors",
            "counts": status["counts"],
            "job_state_counts": status["job_state_counts"],
            "safe_error_categories": ["input_validation"],
        })

    def test_reset_delegates_to_guarded_storage_helper(self):
        with (
            patch.dict(os.environ, {"EIDOS_DEMO_DATABASE_URL": "postgresql://localhost/eidos_demo_test"}),
            patch.object(v01_demo, "reset_demo_database", return_value={"state": "reset", "applied_versions": [1]}) as reset,
        ):
            output = StringIO()
            with redirect_stdout(output):
                result = v01_demo.main(["reset"])
        self.assertEqual(result, 0)
        reset.assert_called_once_with("postgresql://localhost/eidos_demo_test")
        self.assertEqual(json.loads(output.getvalue()), {"state": "reset", "applied_versions": [1]})

    def test_inject_applies_migrations_before_processing(self):
        with (
            patch.dict(os.environ, {"EIDOS_DEMO_DATABASE_URL": "postgresql://localhost/eidos_demo_test"}),
            patch.object(v01_demo, "_load_fixture", return_value=({"import_context": {"user_id": "u", "source_import_id": "i"}}, b"synthetic")),
            patch.object(v01_demo, "apply_migrations") as migrations,
            patch.object(v01_demo, "CanonicalStorage") as storage_type,
            patch.object(v01_demo, "process_and_persist_synthetic_fixture", return_value={"source_import": {"status": "completed"}}) as process,
        ):
            storage_type.return_value.get_import_status.return_value = {
                "status": "completed", "counts": {}, "job_state_counts": {}, "safe_error_categories": []
            }
            output = StringIO()
            with redirect_stdout(output):
                result = v01_demo.main(["inject"])
        self.assertEqual(result, 0)
        migrations.assert_called_once_with("postgresql://localhost/eidos_demo_test")
        process.assert_called_once()
        self.assertEqual(json.loads(output.getvalue())["status"], "completed")

    def test_failure_output_does_not_include_exception_text(self):
        with (
            patch.dict(os.environ, {"EIDOS_DEMO_DATABASE_URL": "postgresql://localhost/eidos_demo_test"}),
            patch.object(v01_demo, "reset_demo_database", side_effect=RuntimeError("RAW_SECRET_SENTINEL")),
        ):
            output = StringIO()
            with redirect_stdout(output):
                result = v01_demo.main(["reset"])
        self.assertEqual(result, 1)
        self.assertEqual(json.loads(output.getvalue()), {"status": "error", "error": "demo_operation_failed"})
        self.assertNotIn("RAW_SECRET_SENTINEL", output.getvalue())

    def test_database_url_is_required(self):
        with patch.dict(os.environ, {}, clear=True):
            output = StringIO()
            with redirect_stdout(output):
                result = v01_demo.main(["status"])
        self.assertEqual(result, 1)
        self.assertEqual(json.loads(output.getvalue()), {"status": "error", "error": "demo_operation_failed"})

    def test_every_command_uses_the_demo_database_guard(self):
        with (
            patch.dict(os.environ, {"EIDOS_DEMO_DATABASE_URL": "postgresql://remote/eidos_demo_test"}),
            patch.object(v01_demo, "_validate_demo_database_url", side_effect=ValueError("unsafe URL")) as guard,
        ):
            for command in ("inject", "status", "reset"):
                output = StringIO()
                with redirect_stdout(output):
                    result = v01_demo.main([command])
                self.assertEqual(result, 1)
                self.assertEqual(json.loads(output.getvalue()), {"status": "error", "error": "demo_operation_failed"})
        self.assertEqual(guard.call_count, 3)


if __name__ == "__main__":
    unittest.main()
