"""Focused tests for v0.5 release identity and source-rights lifecycle."""

from __future__ import annotations

from dataclasses import FrozenInstanceError
import hashlib
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from eidos.dataset.contracts import ANNOTATION_SCHEMA_VERSION
from eidos.dataset.releases import (
    CONFIG_RELATIVE_PATH,
    GUIDELINE_RELATIVE_PATH,
    MANIFEST_RELATIVE_PATH,
    REVOCATION_DIRECTORY,
    REGISTRY_RELATIVE_PATH,
    DatasetReleaseError,
    load_dataset_release,
)
from eidos.dataset.rights import (
    SYNTHETIC_ATTRIBUTION,
    SYNTHETIC_OUTPUT_SCOPE,
    SYNTHETIC_PURPOSE,
    SYNTHETIC_RETENTION,
    SYNTHETIC_SOURCE_ID,
    SYNTHETIC_SOURCE_PATH,
    SourceRightsError,
    validate_source_rights,
)


class DatasetReleaseTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary_directory = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary_directory.name).resolve()
        fixture_directory = self.root / Path(SYNTHETIC_SOURCE_PATH).parent
        fixture_directory.mkdir(parents=True)
        self.source_bytes = b'{"fixture_status":"synthetic_only","message":{"role":"user"}}'
        self.source_path = fixture_directory / Path(SYNTHETIC_SOURCE_PATH).name
        self.source_path.write_bytes(self.source_bytes)
        self.config_path = self.root / CONFIG_RELATIVE_PATH
        self.config_path.parent.mkdir(parents=True, exist_ok=True)
        self.config_bytes = b'{"dataset_config_version":"v05-dataset-config-v1"}'
        self.config_path.write_bytes(self.config_bytes)
        repository_root = Path(__file__).resolve().parents[2]
        self.registry_path = self.root / REGISTRY_RELATIVE_PATH
        self.registry_path.parent.mkdir(parents=True, exist_ok=True)
        self.registry_bytes = (repository_root / REGISTRY_RELATIVE_PATH).read_bytes()
        self.registry_path.write_bytes(self.registry_bytes)
        self.guideline_path = self.root / GUIDELINE_RELATIVE_PATH
        self.guideline_path.parent.mkdir(parents=True, exist_ok=True)
        self.guideline_bytes = (repository_root / GUIDELINE_RELATIVE_PATH).read_bytes()
        self.guideline_path.write_bytes(self.guideline_bytes)
        self.manifest_path = self.root / MANIFEST_RELATIVE_PATH

    def tearDown(self) -> None:
        self.temporary_directory.cleanup()

    def manifest(self) -> dict[str, object]:
        return {
            "manifest_version": 1,
            "source_id": SYNTHETIC_SOURCE_ID,
            "release_id": "v05-m4-synthetic-dataset-v1",
            "release_kind": "synthetic",
            "source_path": SYNTHETIC_SOURCE_PATH,
            "source_sha256": hashlib.sha256(self.source_bytes).hexdigest(),
            "record_schema": "eidos.v05.source-record.v1",
            "rights_declaration": SYNTHETIC_ATTRIBUTION,
            "attribution": SYNTHETIC_ATTRIBUTION,
            "permitted_purpose": SYNTHETIC_PURPOSE,
            "retention": SYNTHETIC_RETENTION,
            "output_scope": SYNTHETIC_OUTPUT_SCOPE,
            "code_revision": "abcdef0123456789",
            "parser_version": "m1-source-v1",
            "transform_version": "m4-evidence-v1",
            "schema_version": "v05-dataset-v1",
            "annotation_schema_version": ANNOTATION_SCHEMA_VERSION,
            "config_path": CONFIG_RELATIVE_PATH.as_posix(),
            "config_sha256": hashlib.sha256(self.config_bytes).hexdigest(),
            "registry_path": REGISTRY_RELATIVE_PATH.as_posix(),
            "registry_sha256": hashlib.sha256(self.registry_bytes).hexdigest(),
            "guideline_path": GUIDELINE_RELATIVE_PATH.as_posix(),
            "guideline_sha256": hashlib.sha256(self.guideline_bytes).hexdigest(),
            "guideline_version": "pending-m2-v1",
            "split_version": "pending-m6-v1",
            "evaluator_version": "pending-m6-v1",
        }

    def write_manifest(self, manifest: dict[str, object]) -> None:
        self.manifest_path.write_text(
            json.dumps(manifest, sort_keys=True, separators=(",", ":"), ensure_ascii=False),
            encoding="utf-8",
        )

    def load(self):
        return load_dataset_release(
            MANIFEST_RELATIVE_PATH, self.root,
            requested_purpose=SYNTHETIC_PURPOSE,
        )

    def test_synthetic_release_has_deterministic_immutable_identity(self) -> None:
        self.write_manifest(self.manifest())
        first = self.load()
        second = self.load()

        self.assertEqual(first.release_key, second.release_key)
        self.assertEqual(first.source_sha256, hashlib.sha256(self.source_bytes).hexdigest())
        self.assertEqual(first.record_schema, "eidos.v05.source-record.v1")
        self.assertEqual(first.config_path, self.config_path)
        self.assertEqual(first.config_sha256, hashlib.sha256(self.config_bytes).hexdigest())
        self.assertEqual(first.registry_path, self.registry_path)
        self.assertEqual(first.registry_sha256, hashlib.sha256(self.registry_bytes).hexdigest())
        self.assertEqual(first.guideline_path, self.guideline_path)
        self.assertEqual(first.guideline_sha256, hashlib.sha256(self.guideline_bytes).hexdigest())
        self.assertEqual(first.manifest_sha256, hashlib.sha256(self.manifest_path.read_bytes()).hexdigest())
        self.assertEqual(first.rights.retention, SYNTHETIC_RETENTION)
        self.assertFalse(hasattr(first, "records"))
        with self.assertRaises(FrozenInstanceError):
            first.release_id = "mutated"

        changed_manifest = self.manifest()
        changed_manifest["parser_version"] = "m1-source-v2"
        self.write_manifest(changed_manifest)
        changed = self.load()
        self.assertNotEqual(first.release_key, changed.release_key)

    def test_source_checksum_mismatch_fails_closed(self) -> None:
        manifest = self.manifest()
        manifest["source_sha256"] = "d" * 64
        self.write_manifest(manifest)

        with self.assertRaises(DatasetReleaseError) as error:
            self.load()
        self.assertEqual(error.exception.code, "SOURCE_CHECKSUM_MISMATCH")

    def test_matching_revocation_tombstone_blocks_before_source_read(self) -> None:
        self.write_manifest(self.manifest())
        manifest_sha256 = hashlib.sha256(self.manifest_path.read_bytes()).hexdigest()
        release_id = str(self.manifest()["release_id"])
        revocation_path = self.root / REVOCATION_DIRECTORY / (
            f"{release_id}-{manifest_sha256}.json"
        )
        revocation_path.parent.mkdir(parents=True)
        revocation_path.write_text(json.dumps({
            "tombstone_version": 1,
            "release_id": self.manifest()["release_id"],
            "manifest_sha256": manifest_sha256,
            "revoked_at": "2026-11-27T00:00:00Z",
            "reason_code": "rights_withdrawn",
        }), encoding="utf-8")

        original_read_bytes = Path.read_bytes
        bytes_read: list[Path] = []

        def track_read(path: Path) -> bytes:
            bytes_read.append(path)
            return original_read_bytes(path)

        with patch.object(Path, "read_bytes", track_read):
            with self.assertRaises(DatasetReleaseError) as error:
                self.load()
        self.assertEqual(error.exception.code, "RELEASE_REVOKED")
        self.assertNotIn(self.source_path, bytes_read)
        self.assertNotIn(self.config_path, bytes_read)
        self.assertNotIn(self.registry_path, bytes_read)
        self.assertNotIn(self.guideline_path, bytes_read)

    def test_invalid_matching_revocation_tombstone_fails_closed(self) -> None:
        self.write_manifest(self.manifest())
        manifest_sha256 = hashlib.sha256(self.manifest_path.read_bytes()).hexdigest()
        release_id = str(self.manifest()["release_id"])
        revocation_path = self.root / REVOCATION_DIRECTORY / (
            f"{release_id}-{manifest_sha256}.json"
        )
        revocation_path.parent.mkdir(parents=True)
        revocation_path.write_text("{}", encoding="utf-8")

        with self.assertRaises(DatasetReleaseError) as error:
            self.load()
        self.assertEqual(error.exception.code, "REVOCATION_TOMBSTONE_INVALID")

    def test_symlinked_revocation_directory_fails_closed(self) -> None:
        self.write_manifest(self.manifest())
        outside = self.root / "outside-revocations"
        outside.mkdir()
        revocation_path = self.root / REVOCATION_DIRECTORY
        revocation_path.parent.mkdir(parents=True, exist_ok=True)
        revocation_path.symlink_to(outside, target_is_directory=True)

        with self.assertRaises(DatasetReleaseError) as error:
            self.load()
        self.assertEqual(error.exception.code, "REVOCATION_PATH_UNSAFE")

    def test_rejects_legacy_m4_source_path_or_schema(self) -> None:
        manifest = self.manifest()
        manifest["source_path"] = "evals/fixtures/m4-synthetic-journey-v1.json"
        with self.assertRaises(SourceRightsError) as rights_error:
            validate_source_rights(manifest, requested_purpose=SYNTHETIC_PURPOSE)
        self.assertEqual(rights_error.exception.code, "SOURCE_PATH_NOT_ALLOWLISTED")

        manifest = self.manifest()
        manifest["record_schema"] = "m4-synthetic-journey-v1"
        self.write_manifest(manifest)
        with self.assertRaises(DatasetReleaseError) as release_error:
            self.load()
        self.assertEqual(release_error.exception.code, "RECORD_SCHEMA_NOT_SUPPORTED")

    def test_annotation_schema_version_must_match_frozen_m2_contract(self) -> None:
        manifest = self.manifest()
        manifest["annotation_schema_version"] = "v05-annotation-unknown"
        self.write_manifest(manifest)

        with self.assertRaises(DatasetReleaseError) as error:
            self.load()
        self.assertEqual(error.exception.code, "ANNOTATION_SCHEMA_VERSION_NOT_SUPPORTED")

    def test_config_checksum_and_path_are_verified_after_rights(self) -> None:
        manifest = self.manifest()
        manifest["config_sha256"] = "d" * 64
        self.write_manifest(manifest)
        with self.assertRaises(DatasetReleaseError) as checksum_error:
            self.load()
        self.assertEqual(checksum_error.exception.code, "CONFIG_CHECKSUM_MISMATCH")

        manifest = self.manifest()
        manifest["config_path"] = "configs/v04/aggregate-v1.json"
        self.write_manifest(manifest)
        with self.assertRaises(DatasetReleaseError) as path_error:
            self.load()
        self.assertEqual(path_error.exception.code, "CONFIG_PATH_NOT_ALLOWLISTED")

    def test_config_symlink_is_rejected(self) -> None:
        outside = self.root / "outside-config.json"
        outside.write_bytes(self.config_bytes)
        self.config_path.unlink()
        self.config_path.symlink_to(outside)
        self.write_manifest(self.manifest())

        with self.assertRaises(DatasetReleaseError) as error:
            self.load()
        self.assertEqual(error.exception.code, "CONFIG_PATH_UNSAFE")

    def test_registry_and_guideline_paths_and_checksums_are_verified(self) -> None:
        for field, wrong_path, expected_code in (
            ("registry_path", "evals/fixtures/other-registry.json", "REGISTRY_PATH_NOT_ALLOWLISTED"),
            ("guideline_path", "evals/fixtures/v05/guidelines/other.json", "GUIDELINE_PATH_NOT_ALLOWLISTED"),
        ):
            with self.subTest(field=field):
                manifest = self.manifest()
                manifest[field] = wrong_path
                self.write_manifest(manifest)
                with self.assertRaises(DatasetReleaseError) as error:
                    self.load()
                self.assertEqual(error.exception.code, expected_code)

        for field, expected_code in (
            ("registry_sha256", "REGISTRY_CHECKSUM_MISMATCH"),
            ("guideline_sha256", "GUIDELINE_CHECKSUM_MISMATCH"),
        ):
            with self.subTest(field=field):
                manifest = self.manifest()
                manifest[field] = "d" * 64
                self.write_manifest(manifest)
                with self.assertRaises(DatasetReleaseError) as error:
                    self.load()
                self.assertEqual(error.exception.code, expected_code)

    def test_registry_and_guideline_symlinks_are_rejected(self) -> None:
        registry_outside = self.root / "outside-registry.json"
        guideline_outside = self.root / "outside-guideline.json"
        registry_outside.write_bytes(self.registry_bytes)
        guideline_outside.write_bytes(self.guideline_bytes)
        self.registry_path.unlink()
        self.guideline_path.unlink()
        self.registry_path.symlink_to(registry_outside)
        self.guideline_path.symlink_to(guideline_outside)
        self.write_manifest(self.manifest())

        with self.assertRaises(DatasetReleaseError) as registry_error:
            self.load()
        self.assertEqual(registry_error.exception.code, "REGISTRY_PATH_UNSAFE")

        self.registry_path.unlink()
        self.registry_path.write_bytes(self.registry_bytes)
        with self.assertRaises(DatasetReleaseError) as guideline_error:
            self.load()
        self.assertEqual(guideline_error.exception.code, "GUIDELINE_PATH_UNSAFE")

    def test_source_symlink_is_rejected(self) -> None:
        outside = self.root / "outside-source.json"
        outside.write_bytes(self.source_bytes)
        self.source_path.unlink()
        self.source_path.symlink_to(outside)
        self.write_manifest(self.manifest())

        with self.assertRaises(DatasetReleaseError) as error:
            self.load()
        self.assertEqual(error.exception.code, "SOURCE_PATH_UNSAFE")

    def test_missing_rights_metadata_fails_before_source_read(self) -> None:
        manifest = self.manifest()
        del manifest["retention"]
        self.write_manifest(manifest)
        self.source_path.unlink()

        with self.assertRaises(SourceRightsError) as error:
            self.load()
        self.assertEqual(error.exception.source_id, SYNTHETIC_SOURCE_ID)
        self.assertEqual(error.exception.code, "RIGHTS_METADATA_INCOMPLETE")

    def test_each_required_rights_field_is_mandatory(self) -> None:
        required_fields = (
            "release_id", "source_sha256", "attribution",
            "permitted_purpose", "retention",
        )
        for field in required_fields:
            with self.subTest(field=field):
                manifest = self.manifest()
                del manifest[field]
                with self.assertRaises(SourceRightsError) as error:
                    validate_source_rights(manifest, requested_purpose=SYNTHETIC_PURPOSE)
                self.assertEqual(error.exception.code, "RIGHTS_METADATA_INCOMPLETE")

    def test_unapproved_synthetic_rights_fail_closed(self) -> None:
        for field, value, expected_code in (
            ("release_id", "", "RIGHTS_METADATA_INVALID"),
            ("attribution", "", "RIGHTS_METADATA_INVALID"),
            ("permitted_purpose", "other-purpose", "PERMITTED_PURPOSE_MISMATCH"),
            ("retention", "", "RIGHTS_METADATA_INVALID"),
        ):
            with self.subTest(field=field):
                manifest = self.manifest()
                manifest[field] = value
                with self.assertRaises(SourceRightsError) as error:
                    validate_source_rights(manifest, requested_purpose=SYNTHETIC_PURPOSE)
                self.assertEqual(error.exception.code, expected_code)

    def test_external_rights_failure_is_source_scoped_and_precedes_file_access(self) -> None:
        manifest = self.manifest()
        manifest.update({
            "source_id": "external-candidate-a",
            "release_kind": "licensed",
            "source_path": "https://example.invalid/corpus.json",
        })
        self.write_manifest(manifest)
        self.source_path.unlink()
        outside_config = self.root / "outside-config.json"
        outside_config.write_bytes(self.config_bytes)
        self.config_path.unlink()
        self.config_path.symlink_to(outside_config)
        outside_registry = self.root / "outside-registry.json"
        outside_guideline = self.root / "outside-guideline.json"
        outside_registry.write_bytes(self.registry_bytes)
        outside_guideline.write_bytes(self.guideline_bytes)
        self.registry_path.unlink()
        self.guideline_path.unlink()
        self.registry_path.symlink_to(outside_registry)
        self.guideline_path.symlink_to(outside_guideline)

        with self.assertRaises(SourceRightsError) as error:
            self.load()
        self.assertEqual(error.exception.source_id, "external-candidate-a")
        self.assertEqual(error.exception.code, "SOURCE_KIND_NOT_ENABLED")

        self.write_manifest(self.manifest())
        self.source_path.write_bytes(self.source_bytes)
        self.config_path.unlink()
        self.config_path.write_bytes(self.config_bytes)
        self.registry_path.unlink()
        self.guideline_path.unlink()
        self.registry_path.write_bytes(self.registry_bytes)
        self.guideline_path.write_bytes(self.guideline_bytes)
        self.assertEqual(self.load().source_id, SYNTHETIC_SOURCE_ID)

    def test_manifest_checksum_tracks_exact_bytes_and_symlink_is_rejected(self) -> None:
        self.manifest_path.write_text(json.dumps(self.manifest(), indent=2), encoding="utf-8")
        formatted = self.load()
        self.write_manifest(self.manifest())
        compact = self.load()
        self.assertNotEqual(formatted.manifest_sha256, compact.manifest_sha256)
        self.assertNotEqual(formatted.release_key, compact.release_key)

        self.manifest_path.unlink()
        outside = self.root / "outside.json"
        outside.write_bytes(b"{}")
        self.manifest_path.symlink_to(outside)
        with self.assertRaises(DatasetReleaseError) as error:
            self.load()
        self.assertEqual(error.exception.code, "MANIFEST_PATH_UNSAFE")


if __name__ == "__main__":
    unittest.main()
