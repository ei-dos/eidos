"""Synthetic-only tests for v0.6 preparation manifest file storage."""

from __future__ import annotations

from dataclasses import replace
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from eidos.retrieval.v06_preparation_manifest_store import (
    V06PreparationManifestStoreError,
    read_preparation_manifest_artifact,
    write_preparation_manifest_artifact,
)
from eidos.retrieval.v06_run_manifest import RunManifestSpec, build_run_manifest


class V06PreparationManifestStoreTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary_directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary_directory.cleanup)
        self.artifact_path = Path(self.temporary_directory.name) / "manifest.json"
        self.manifest = build_run_manifest(
            RunManifestSpec(
                config_sha256="a" * 64,
                source_release_ref="synthetic-release-ref-001",
                index_version_ref="synthetic-index-ref-001",
                model_version_ref="synthetic-model-ref-001",
                config_version_ref="synthetic-config-ref-001",
                evaluator_version_ref="synthetic-evaluator-ref-001",
                source_refs=("synthetic-source-ref-001",),
                source_time_refs=("synthetic-time-ref-001",),
            )
        )

    def test_replay_is_byte_identical_and_reads_back_manifest(self) -> None:
        write_preparation_manifest_artifact(self.artifact_path, self.manifest)
        first_bytes = self.artifact_path.read_bytes()
        write_preparation_manifest_artifact(self.artifact_path, self.manifest)
        second_bytes = self.artifact_path.read_bytes()

        self.assertEqual(first_bytes, second_bytes)
        self.assertEqual(first_bytes, self.manifest.canonical_bytes)
        self.assertEqual(read_preparation_manifest_artifact(self.artifact_path), self.manifest)
        self.assertEqual(list(self.artifact_path.parent.glob(".v06-preparation-manifest-*.tmp")), [])

    def test_failed_create_cleans_temporary_file(self) -> None:
        with patch(
            "eidos.retrieval.v06_preparation_manifest_store.os.link",
            side_effect=OSError("synthetic link failure"),
        ):
            with self.assertRaises(V06PreparationManifestStoreError) as raised:
                write_preparation_manifest_artifact(self.artifact_path, self.manifest)

        self.assertEqual(raised.exception.code, "PREPARATION_MANIFEST_WRITE_FAILED")
        self.assertFalse(self.artifact_path.exists())
        self.assertEqual(list(self.artifact_path.parent.glob(".v06-preparation-manifest-*.tmp")), [])

    def test_changed_config_conflicts_at_same_path_without_overwrite(self) -> None:
        write_preparation_manifest_artifact(self.artifact_path, self.manifest)
        original_bytes = self.artifact_path.read_bytes()
        changed_manifest = build_run_manifest(
            RunManifestSpec(
                config_sha256="b" * 64,
                source_release_ref="synthetic-release-ref-001",
                index_version_ref="synthetic-index-ref-001",
                model_version_ref="synthetic-model-ref-001",
                config_version_ref="synthetic-config-ref-001",
                evaluator_version_ref="synthetic-evaluator-ref-001",
                source_refs=("synthetic-source-ref-001",),
                source_time_refs=("synthetic-time-ref-001",),
            )
        )

        with self.assertRaises(V06PreparationManifestStoreError) as raised:
            write_preparation_manifest_artifact(self.artifact_path, changed_manifest)

        self.assertEqual(raised.exception.code, "PREPARATION_MANIFEST_CONFLICT")
        self.assertEqual(self.artifact_path.read_bytes(), original_bytes)
        self.assertEqual(list(self.artifact_path.parent.glob(".v06-preparation-manifest-*.tmp")), [])

    def test_changed_config_can_be_stored_at_a_different_path(self) -> None:
        write_preparation_manifest_artifact(self.artifact_path, self.manifest)
        changed_path = self.artifact_path.with_name("manifest-config-b.json")
        changed_manifest = build_run_manifest(
            RunManifestSpec(
                config_sha256="b" * 64,
                source_release_ref="synthetic-release-ref-001",
                index_version_ref="synthetic-index-ref-001",
                model_version_ref="synthetic-model-ref-001",
                config_version_ref="synthetic-config-ref-001",
                evaluator_version_ref="synthetic-evaluator-ref-001",
                source_refs=("synthetic-source-ref-001",),
                source_time_refs=("synthetic-time-ref-001",),
            )
        )

        write_preparation_manifest_artifact(changed_path, changed_manifest)

        self.assertEqual(read_preparation_manifest_artifact(self.artifact_path), self.manifest)
        self.assertEqual(read_preparation_manifest_artifact(changed_path), changed_manifest)

    def test_corrupt_or_noncanonical_existing_target_is_not_repaired(self) -> None:
        invalid_payloads = (
            ("corrupt.json", b"{not-canonical-json"),
            ("noncanonical.json", self.manifest.canonical_bytes + b"\n"),
        )
        for file_name, invalid_bytes in invalid_payloads:
            with self.subTest(file_name=file_name):
                target = self.artifact_path.with_name(file_name)
                target.write_bytes(invalid_bytes)

                with self.assertRaises(V06PreparationManifestStoreError) as raised:
                    write_preparation_manifest_artifact(target, self.manifest)

                self.assertEqual(raised.exception.code, "PREPARATION_MANIFEST_CONFLICT")
                self.assertEqual(target.read_bytes(), invalid_bytes)
                self.assertEqual(list(target.parent.glob(".v06-preparation-manifest-*.tmp")), [])

    def test_non_runnable_manifest_cannot_be_written(self) -> None:
        runnable_manifest = replace(self.manifest, runnable=True)

        with self.assertRaises(V06PreparationManifestStoreError) as raised:
            write_preparation_manifest_artifact(self.artifact_path, runnable_manifest)

        self.assertEqual(raised.exception.code, "PREPARATION_MANIFEST_INVALID")
        self.assertFalse(self.artifact_path.exists())

    def test_tampered_manifest_bytes_are_rejected(self) -> None:
        payload = json.loads(self.manifest.canonical_bytes)
        payload["run_identity_sha256"] = "b" * 64
        self.artifact_path.write_text(
            json.dumps(payload, sort_keys=True, separators=(",", ":")),
            encoding="utf-8",
        )

        with self.assertRaises(V06PreparationManifestStoreError) as raised:
            read_preparation_manifest_artifact(self.artifact_path)

        self.assertEqual(raised.exception.code, "PREPARATION_MANIFEST_INVALID")

    def test_runnable_manifest_bytes_are_rejected(self) -> None:
        payload = json.loads(self.manifest.canonical_bytes)
        payload["runnable"] = True
        self.artifact_path.write_text(
            json.dumps(payload, sort_keys=True, separators=(",", ":")),
            encoding="utf-8",
        )

        with self.assertRaises(V06PreparationManifestStoreError) as raised:
            read_preparation_manifest_artifact(self.artifact_path)

        self.assertEqual(raised.exception.code, "PREPARATION_MANIFEST_INVALID")

    def test_noncanonical_manifest_bytes_are_rejected(self) -> None:
        self.artifact_path.write_bytes(self.manifest.canonical_bytes + b"\n")

        with self.assertRaises(V06PreparationManifestStoreError) as raised:
            read_preparation_manifest_artifact(self.artifact_path)

        self.assertEqual(raised.exception.code, "PREPARATION_MANIFEST_INVALID")

    def test_symlinked_artifact_is_rejected(self) -> None:
        target = Path(self.temporary_directory.name) / "target.json"
        target.write_bytes(self.manifest.canonical_bytes)
        self.artifact_path.symlink_to(target)

        with self.assertRaises(V06PreparationManifestStoreError) as raised:
            read_preparation_manifest_artifact(self.artifact_path)

        self.assertEqual(raised.exception.code, "PREPARATION_MANIFEST_READ_FAILED")


if __name__ == "__main__":
    unittest.main()
