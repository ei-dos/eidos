"""Filesystem-safety checks for the v0.3 reset utility."""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch


RESET_PATH = Path(__file__).resolve().parents[2] / "scripts" / "v03" / "reset_incomplete.py"
SPEC = importlib.util.spec_from_file_location("v03_reset_incomplete", RESET_PATH)
reset_module = importlib.util.module_from_spec(SPEC)
assert SPEC and SPEC.loader
SPEC.loader.exec_module(reset_module)


class ResetIncompleteTests(unittest.TestCase):
    def _prepare(self, root: Path) -> tuple[Path, Path, Path]:
        artifact_root = root / "artifacts" / "v03"
        staging = artifact_root / "staging" / ("a" * 64)
        status = artifact_root / "operator-status"
        staging.mkdir(parents=True)
        status.mkdir(parents=True)
        (staging / "successful-attempt").mkdir()
        (staging / "successful-attempt" / "attempt.json").write_text('{"state":"succeeded"}', encoding="utf-8")
        (staging / "failed-attempt").mkdir()
        (staging / "failed-attempt" / "attempt.json").write_text('{"state":"failed"}', encoding="utf-8")
        latest = status / "latest-attempt.json"
        latest.write_text(json.dumps({
            "latest_attempt": {"state": "failed"},
            "last_successful_artifact": {"release_id": "synthetic-release"},
        }), encoding="utf-8")
        return artifact_root, staging, status

    def test_reset_keeps_successful_staging_and_published_target_with_tmp_symlink(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            artifact_root, staging, status = self._prepare(root)
            published = artifact_root / "published-target.json"
            published.write_text("published", encoding="utf-8")
            (status / "latest-attempt.tmp").symlink_to(published)
            with patch.object(reset_module, "ALLOWED_ROOTS", {root.resolve()}):
                reset_module.reset_incomplete(root)

            self.assertEqual(published.read_text(encoding="utf-8"), "published")
            self.assertTrue((status / "latest-attempt.tmp").is_symlink())
            self.assertTrue((staging / "successful-attempt").is_dir())
            self.assertFalse((staging / "failed-attempt").exists())
            result = json.loads((status / "latest-attempt.json").read_text(encoding="utf-8"))
            self.assertEqual(result["latest_attempt"]["state"], "not_run")
            self.assertEqual(result["last_successful_artifact"]["release_id"], "synthetic-release")

    def test_reset_rejects_symlinked_status_directory(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            artifact_root = root / "artifacts" / "v03"
            (artifact_root / "staging").mkdir(parents=True)
            outside = root / "outside"
            outside.mkdir()
            (outside / "latest-attempt.json").write_text("unchanged", encoding="utf-8")
            (artifact_root / "operator-status").symlink_to(outside, target_is_directory=True)
            with patch.object(reset_module, "ALLOWED_ROOTS", {root.resolve()}):
                with self.assertRaisesRegex(RuntimeError, "V03_STATUS_PATH_INVALID"):
                    reset_module.reset_incomplete(root)
            self.assertEqual((outside / "latest-attempt.json").read_text(encoding="utf-8"), "unchanged")


if __name__ == "__main__":
    unittest.main()
