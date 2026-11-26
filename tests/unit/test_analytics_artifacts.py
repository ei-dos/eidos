"""Focused tests for atomic release-level analytics artifact publication."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
import tempfile
import unittest

import duckdb

from eidos.analytics.artifacts import (
    ArtifactConflictError,
    ArtifactValidationError,
    list_attempts,
    list_published_artifacts,
    load_latest_attempt,
    load_published_artifact,
    publish_artifact,
    reset_incomplete_staging,
    stage_attempt,
)


class AnalyticsArtifactTests(unittest.TestCase):
    release_id = "m4-v04-synthetic-v1"
    source_sha256 = "a" * 64
    source_manifest_sha256 = "b" * 64
    code_revision = "abcdef1234567890"
    transform_version = "aggregate-v1"
    schema_version = "v04-aggregate-v1"
    duckdb_version = duckdb.__version__
    transform_config_sha256 = "c" * 64

    def setUp(self) -> None:
        self.temporary_directory = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary_directory.name).resolve()

    def tearDown(self) -> None:
        self.temporary_directory.cleanup()

    def identity(self) -> list[str]:
        return [
            self.release_id,
            self.source_sha256,
            self.source_manifest_sha256,
            self.code_revision,
            self.transform_version,
            self.schema_version,
            self.duckdb_version,
            self.transform_config_sha256,
        ]

    def make_artifact(self, *, variant: str = "base") -> tuple[str, Path, dict[str, object]]:
        canonical_identity = json.dumps(
            self.identity(), sort_keys=True, separators=(",", ":"), ensure_ascii=False,
        ).encode("utf-8")
        run_key = hashlib.sha256(canonical_identity).hexdigest()
        buckets = (
            "assistant",
            "user" if variant == "base" else "locale=private" if variant == "private" else "tool",
        )
        parquet_path = self.root / f"{variant}.parquet"
        connection = duckdb.connect(database=":memory:")
        try:
            destination = str(parquet_path).replace("'", "''")
            query = f"""COPY (
                SELECT '{self.release_id}'::VARCHAR AS source_release_id,
                       '{self.source_sha256}'::VARCHAR AS source_sha256,
                       '{run_key}'::VARCHAR AS run_key,
                       '{self.transform_version}'::VARCHAR AS transform_version,
                       '{self.schema_version}'::VARCHAR AS schema_version,
                       'role'::VARCHAR AS dimension,
                       '{buckets[0]}'::VARCHAR AS bucket,
                       1::UBIGINT AS record_count,
                       2::UBIGINT AS denominator
                UNION ALL
                SELECT '{self.release_id}'::VARCHAR,
                       '{self.source_sha256}'::VARCHAR,
                       '{run_key}'::VARCHAR,
                       '{self.transform_version}'::VARCHAR,
                       '{self.schema_version}'::VARCHAR,
                       'role'::VARCHAR,
                       '{buckets[1]}'::VARCHAR,
                       1::UBIGINT,
                       2::UBIGINT
            ) TO '{destination}' (FORMAT PARQUET)"""
            connection.execute(query)
        finally:
            connection.close()
        parquet_sha256 = hashlib.sha256(parquet_path.read_bytes()).hexdigest()
        manifest: dict[str, object] = {
            "manifest_version": 1,
            "source_release_id": self.release_id,
            "source_sha256": self.source_sha256,
            "source_manifest_sha256": self.source_manifest_sha256,
            "run_key": run_key,
            "code_revision": self.code_revision,
            "transform_version": self.transform_version,
            "schema_version": self.schema_version,
            "duckdb_version": self.duckdb_version,
            "transform_config_sha256": self.transform_config_sha256,
            "parquet_sha256": parquet_sha256,
            "row_count": 2,
            "dimensions": ["role"],
        }
        return run_key, parquet_path, manifest

    def publish(self, run_key: str, attempt_id: str, parquet_path: Path, manifest: dict[str, object]):
        return publish_artifact(
            self.root,
            run_key=run_key,
            attempt_id=attempt_id,
            release_id=self.release_id,
            parquet_path=parquet_path,
            manifest=manifest,
        )

    def latest_pointer(self) -> dict[str, object]:
        path = self.root / "artifacts" / "v04" / "published" / self.release_id / "latest-success.json"
        return json.loads(path.read_text(encoding="utf-8"))

    def test_publish_validates_manifest_and_parquet_then_advances_pointer(self) -> None:
        run_key, parquet_path, manifest = self.make_artifact()

        published = self.publish(run_key, "attempt-1", parquet_path, manifest)

        self.assertEqual(published.parquet_sha256, manifest["parquet_sha256"])
        self.assertEqual(published.row_count, 2)
        self.assertEqual(published.dimensions, ("role",))
        stored_manifest = json.loads(published.manifest_path.read_text(encoding="utf-8"))
        self.assertEqual(stored_manifest["run_key"], run_key)
        self.assertEqual(stored_manifest["parquet_sha256"], published.parquet_sha256)
        self.assertIn("published_at", stored_manifest)
        pointer = self.latest_pointer()
        self.assertEqual(pointer["run_key"], run_key)
        self.assertTrue(published.artifact_path.is_file())
        self.assertTrue(published.manifest_path.is_file())

    def test_same_run_and_output_is_idempotent_across_attempts(self) -> None:
        run_key, parquet_path, manifest = self.make_artifact()
        first = self.publish(run_key, "attempt-1", parquet_path, manifest)
        pointer_before = self.latest_pointer()
        second = self.publish(run_key, "attempt-2", parquet_path, manifest)

        self.assertEqual(first.artifact_path, second.artifact_path)
        self.assertEqual(first.manifest_sha256, second.manifest_sha256)
        self.assertEqual(first.published_at, second.published_at)
        self.assertEqual(pointer_before, self.latest_pointer())

    def test_same_attempt_replay_preserves_attempt_timestamps(self) -> None:
        run_key, parquet_path, manifest = self.make_artifact()
        published = self.publish(run_key, "attempt-replay", parquet_path, manifest)
        attempt_path = (
            self.root / "artifacts" / "v04" / "staging" / run_key
            / "attempt-replay" / "attempt.json"
        )
        before = json.loads(attempt_path.read_text(encoding="utf-8"))
        self.publish(run_key, "attempt-replay", parquet_path, manifest)
        after = json.loads(attempt_path.read_text(encoding="utf-8"))

        self.assertEqual(before, after)
        self.assertIsNotNone(after["started_at"])
        self.assertIsNotNone(after["finished_at"])
        self.assertEqual(after["state"], "succeeded")
        self.assertTrue(published.artifact_path.is_file())

    def test_changed_output_for_same_run_key_conflicts(self) -> None:
        run_key, parquet_path, manifest = self.make_artifact()
        first = self.publish(run_key, "attempt-1", parquet_path, manifest)
        pointer_before = self.latest_pointer()
        _, changed_path, changed_manifest = self.make_artifact(variant="changed")

        with self.assertRaises(ArtifactConflictError):
            self.publish(run_key, "attempt-2", changed_path, changed_manifest)

        self.assertEqual(pointer_before, self.latest_pointer())
        self.assertTrue(first.artifact_path.is_file())

    def test_failed_checksum_or_lineage_does_not_replace_last_success(self) -> None:
        first_key, first_path, first_manifest = self.make_artifact()
        first = self.publish(first_key, "attempt-1", first_path, first_manifest)
        pointer_before = self.latest_pointer()
        failed_key, failed_path, failed_manifest = self.make_artifact(variant="bad")
        failed_manifest["parquet_sha256"] = "d" * 64

        with self.assertRaises(ArtifactValidationError):
            self.publish(failed_key, "attempt-failed", failed_path, failed_manifest)
        attempt = json.loads((
            self.root / "artifacts" / "v04" / "staging" / failed_key
            / "attempt-failed" / "attempt.json"
        ).read_text(encoding="utf-8"))
        self.assertEqual(attempt["state"], "failed")
        self.assertEqual(pointer_before, self.latest_pointer())
        self.assertTrue(first.artifact_path.is_file())

        with self.assertRaises(ArtifactValidationError):
            self.publish("0" * 64, "attempt-bad-key", first_path, first_manifest)
        self.assertEqual(pointer_before, self.latest_pointer())

    def test_cancelled_attempt_does_not_advance_latest_success(self) -> None:
        run_key, parquet_path, manifest = self.make_artifact()
        first = self.publish(run_key, "attempt-1", parquet_path, manifest)
        before = self.latest_pointer()

        cancelled_path = stage_attempt(
            self.root, run_key="e" * 64, attempt_id="attempt-cancelled",
            release_id=self.release_id, state="cancelled", safe_error_code="OPERATOR_CANCELLED",
        )

        self.assertEqual(json.loads(cancelled_path.read_text())["state"], "cancelled")
        self.assertEqual(before, self.latest_pointer())
        self.assertTrue(first.artifact_path.is_file())

    def test_attempt_running_to_terminal_preserves_start_time(self) -> None:
        run_key = "e" * 64
        running_path = stage_attempt(
            self.root, run_key=run_key, attempt_id="attempt-transition",
            release_id=self.release_id,
        )
        running = json.loads(running_path.read_text(encoding="utf-8"))
        self.assertIsNone(running["finished_at"])

        terminal_path = stage_attempt(
            self.root, run_key=run_key, attempt_id="attempt-transition",
            release_id=self.release_id, state="failed", safe_error_code="TEST_FAILURE",
        )
        terminal = json.loads(terminal_path.read_text(encoding="utf-8"))
        self.assertEqual(terminal["started_at"], running["started_at"])
        self.assertIsNotNone(terminal["finished_at"])
        self.assertEqual(terminal["state"], "failed")

    def test_root_with_symlinked_ancestor_is_rejected_before_writing(self) -> None:
        alias = self.root / "alias"
        alias.symlink_to(self.root, target_is_directory=True)
        alias_root = alias / "new-output-root"

        with self.assertRaises(ArtifactValidationError):
            stage_attempt(
                alias_root, run_key="f" * 64, attempt_id="attempt-1",
                release_id=self.release_id,
            )
        with self.assertRaises(ArtifactValidationError):
            list_attempts(alias_root)
        self.assertFalse((self.root / "new-output-root").exists())

    def test_tampered_latest_pointer_fails_closed(self) -> None:
        run_key, parquet_path, manifest = self.make_artifact()
        self.publish(run_key, "attempt-1", parquet_path, manifest)
        pointer_path = (
            self.root / "artifacts" / "v04" / "published" / self.release_id
            / "latest-success.json"
        )
        tampered = json.loads(pointer_path.read_text(encoding="utf-8"))
        tampered["published_at"] = "9999-12-31T23:59:59.000000Z"
        del tampered["manifest_sha256"]
        pointer_path.write_text(json.dumps(tampered), encoding="utf-8")

        with self.assertRaises(ArtifactConflictError):
            self.publish(run_key, "attempt-2", parquet_path, manifest)
        self.assertEqual(json.loads(pointer_path.read_text(encoding="utf-8")), tampered)

    def test_reset_removes_terminal_staging_and_preserves_publication(self) -> None:
        run_key, parquet_path, manifest = self.make_artifact()
        published = self.publish(run_key, "attempt-succeeded", parquet_path, manifest)
        failed_key = "e" * 64
        stage_attempt(
            self.root, run_key=failed_key, attempt_id="attempt-failed",
            release_id=self.release_id, state="failed", safe_error_code="TEST_FAILURE",
        )
        pointer_before = self.latest_pointer()

        removed_count = reset_incomplete_staging(self.root, release_id=self.release_id)

        self.assertEqual(removed_count, 1)
        self.assertEqual(pointer_before, self.latest_pointer())
        self.assertTrue(published.artifact_path.is_file())
        self.assertTrue(published.manifest_path.is_file())
        remaining_attempts = list_attempts(self.root, release_id=self.release_id)
        self.assertEqual(len(remaining_attempts), 1)
        self.assertEqual(remaining_attempts[0]["state"], "succeeded")

    def test_reset_refuses_running_attempts(self) -> None:
        running_path = stage_attempt(
            self.root, run_key="e" * 64, attempt_id="attempt-running",
            release_id=self.release_id,
        )

        with self.assertRaises(ArtifactConflictError):
            reset_incomplete_staging(self.root)
        self.assertTrue(running_path.is_file())

    def test_reset_refuses_symlinked_attempt_directory(self) -> None:
        staging_root = self.root / "artifacts" / "v04" / "staging"
        run_directory = staging_root / ("e" * 64)
        run_directory.mkdir(parents=True)
        outside = self.root / "outside-attempt"
        outside.mkdir()
        (run_directory / "attempt-linked").symlink_to(outside, target_is_directory=True)

        with self.assertRaises(ArtifactConflictError):
            reset_incomplete_staging(self.root)
        self.assertTrue(outside.is_dir())

    def test_parquet_rejects_unapproved_dimension_bucket_values(self) -> None:
        run_key, parquet_path, manifest = self.make_artifact(variant="private")

        with self.assertRaises(ArtifactValidationError):
            self.publish(run_key, "attempt-private-bucket", parquet_path, manifest)
        self.assertFalse((
            self.root / "artifacts" / "v04" / "published" / self.release_id / run_key
        ).exists())

    def test_read_helpers_validate_published_artifacts_and_attempt_records(self) -> None:
        run_key, parquet_path, manifest = self.make_artifact()
        published = self.publish(run_key, "attempt-succeeded", parquet_path, manifest)
        loaded = load_published_artifact(
            self.root, release_id=self.release_id, run_key=run_key,
        )
        artifacts = list_published_artifacts(self.root, release_id=self.release_id)
        self.assertEqual(loaded.manifest, published.manifest)
        self.assertEqual([item.run_key for item in artifacts], [run_key])
        self.assertEqual(artifacts[0].parquet_sha256, published.parquet_sha256)

        failed_key = "e" * 64
        stage_attempt(
            self.root, run_key=failed_key, attempt_id="attempt-failed",
            release_id=self.release_id, state="failed", safe_error_code="TEST_FAILURE",
        )
        attempts = list_attempts(self.root, release_id=self.release_id)
        latest = load_latest_attempt(self.root, release_id=self.release_id)
        self.assertEqual(len(attempts), 2)
        self.assertEqual(latest["state"], "failed")
        self.assertEqual(latest["run_key"], failed_key)

        published.artifact_path.write_bytes(b"corrupt")
        with self.assertRaises(ArtifactConflictError):
            load_published_artifact(self.root, release_id=self.release_id, run_key=run_key)


if __name__ == "__main__":
    unittest.main()
