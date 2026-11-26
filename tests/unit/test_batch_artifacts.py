"""Focused checks for content-free local batch artifact publication."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
import tempfile
import unittest

from eidos.batch.artifacts import (
    ArtifactConflictError,
    ArtifactValidationError,
    publish_artifact,
    stage_attempt,
)


class BatchArtifactTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary_directory = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary_directory.name)

    def tearDown(self) -> None:
        self.temporary_directory.cleanup()

    def artifact(self, *, source: str = "a" * 64, release: str = "m4-synthetic-v1") -> dict[str, object]:
        return {
            "artifact_schema_version": "1",
            "release_id": release,
            "source_sha256": source,
            "record_count": 2,
            "messages_by_role": {"user": 1, "assistant": 1},
            "messages_by_locale": {"en": 2},
            "messages_by_time_status": {"known": 1, "unknown": 1},
        }

    def provenance(self, artifact: dict[str, object]) -> dict[str, str]:
        return {
            "artifact_schema_version": str(artifact["artifact_schema_version"]),
            "code_revision": "abcdef1234567890",
            "config_sha256": "b" * 64,
            "source_sha256": str(artifact["source_sha256"]),
            "transform_version": "m4-transform-v1",
            "release_kind": "synthetic",
        }

    def publish(self, run: str, attempt: str, artifact: dict[str, object] | None = None):
        safe_artifact = artifact or self.artifact()
        return publish_artifact(
            self.root,
            run_key=run,
            attempt_id=attempt,
            release_id=str(safe_artifact["release_id"]),
            artifact=safe_artifact,
            provenance=self.provenance(safe_artifact),
        )

    def pointer(self, release: str = "m4-synthetic-v1") -> dict[str, object]:
        path = self.root / "artifacts" / "v03" / "published" / release / "latest-success.json"
        return json.loads(path.read_text(encoding="utf-8"))

    def test_publish_writes_content_free_manifest_and_checksum_verified_pointer(self) -> None:
        run_key = hashlib.sha256(b"run-a").hexdigest()
        published = self.publish(run_key, "attempt-1")

        artifact_bytes = published.artifact_path.read_bytes()
        self.assertEqual(hashlib.sha256(artifact_bytes).hexdigest(), published.artifact_sha256)
        manifest = json.loads(published.manifest_path.read_text(encoding="utf-8"))
        self.assertEqual(manifest["artifact_sha256"], published.artifact_sha256)
        self.assertEqual(manifest["run_key"], run_key)
        self.assertEqual(set(json.loads(artifact_bytes)), {
            "artifact_schema_version", "release_id", "source_sha256", "record_count",
            "messages_by_role", "messages_by_locale", "messages_by_time_status",
        })
        self.assertNotIn("text", artifact_bytes.decode("utf-8"))
        pointer = self.pointer()
        self.assertEqual(pointer["run_key"], run_key)
        self.assertEqual(pointer["artifact_sha256"], published.artifact_sha256)
        self.assertTrue(published.latest_success_path.is_file())

    def test_same_run_key_and_output_is_idempotent_across_attempts(self) -> None:
        run_key = hashlib.sha256(b"stable-run").hexdigest()
        first = self.publish(run_key, "attempt-1")
        first_pointer = self.pointer()
        second = self.publish(run_key, "attempt-2")

        self.assertEqual(first.artifact_path, second.artifact_path)
        self.assertEqual(first.manifest_sha256, second.manifest_sha256)
        self.assertEqual(self.pointer(), first_pointer)
        self.assertEqual(list(first.artifact_path.parent.parent.glob(run_key)), [first.artifact_path.parent])

    def test_same_attempt_replay_is_idempotent(self) -> None:
        run_key = hashlib.sha256(b"same-attempt").hexdigest()
        first = self.publish(run_key, "attempt-1")
        replay = self.publish(run_key, "attempt-1")

        self.assertEqual(first, replay)

    def test_conflicting_run_key_does_not_replace_last_success(self) -> None:
        first_key = hashlib.sha256(b"first").hexdigest()
        first = self.publish(first_key, "attempt-1")
        before = self.pointer()
        different = self.artifact(source="c" * 64)

        with self.assertRaises(ArtifactConflictError):
            self.publish(first_key, "attempt-2", different)
        self.assertEqual(self.pointer(), before)
        self.assertTrue(first.artifact_path.is_file())

    def test_invalid_schema_and_payload_mismatch_are_rejected_without_pointer(self) -> None:
        run_key = hashlib.sha256(b"invalid").hexdigest()
        invalid = self.artifact()
        invalid["message_ids"] = ["must-not-be-stored"]
        with self.assertRaises(ArtifactValidationError):
            self.publish(run_key, "invalid-attempt", invalid)
        self.assertFalse((self.root / "artifacts" / "v03" / "published").exists())
        state = json.loads((
            self.root / "artifacts" / "v03" / "staging" / run_key
            / "invalid-attempt" / "attempt.json"
        ).read_text(encoding="utf-8"))
        self.assertEqual(state["state"], "failed")
        self.assertEqual(state["safe_error_category"], "artifact_validation")

    def test_failed_and_cancelled_attempts_preserve_last_success(self) -> None:
        successful_key = hashlib.sha256(b"success").hexdigest()
        published = self.publish(successful_key, "success-attempt")
        before = self.pointer()
        for run_key, attempt_id, state, category in (
            (hashlib.sha256(b"failure").hexdigest(), "failed-attempt", "failed", "storage_error"),
            (hashlib.sha256(b"cancel").hexdigest(), "cancelled-attempt", "cancelled", "attempt_cancelled"),
        ):
            stage_attempt(
                self.root, run_key=run_key, attempt_id=attempt_id,
                release_id="m4-synthetic-v1",
            )
            attempt_path = stage_attempt(
                self.root, run_key=run_key, attempt_id=attempt_id,
                release_id="m4-synthetic-v1", state=state, safe_error_category=category,
            )
            record = json.loads(attempt_path.read_text(encoding="utf-8"))
            self.assertEqual(record["state"], state)
        self.assertEqual(self.pointer(), before)
        self.assertTrue(published.artifact_path.is_file())

    def test_later_success_advances_pointer_only_to_complete_publication(self) -> None:
        first_key = hashlib.sha256(b"first-success").hexdigest()
        second_key = hashlib.sha256(b"second-success").hexdigest()
        self.publish(first_key, "attempt-1")
        second = self.publish(second_key, "attempt-2")

        pointer = self.pointer()
        self.assertEqual(pointer["run_key"], second_key)
        self.assertTrue(second.artifact_path.is_file())
        self.assertTrue(second.manifest_path.is_file())
        self.assertEqual(pointer["manifest_sha256"], second.manifest_sha256)

    def test_unsafe_path_components_are_rejected(self) -> None:
        valid_artifact = self.artifact()
        with self.assertRaises(ArtifactValidationError):
            publish_artifact(
                self.root, run_key="../escape", attempt_id="attempt",
                release_id="m4-synthetic-v1", artifact=valid_artifact,
                provenance=self.provenance(valid_artifact),
            )
        with self.assertRaises(ArtifactValidationError):
            stage_attempt(
                self.root, run_key=hashlib.sha256(b"safe").hexdigest(),
                attempt_id="../escape", release_id="m4-synthetic-v1",
            )


if __name__ == "__main__":
    unittest.main()
