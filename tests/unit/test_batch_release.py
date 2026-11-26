"""Focused checks for the pinned synthetic batch release loader."""

from __future__ import annotations

import json
from pathlib import Path
import shutil
import tempfile
import unittest

from eidos.batch.release import (
    MANIFEST_RELATIVE_PATH,
    PINNED_SOURCE_SHA256,
    SOURCE_RELATIVE_PATH,
    ReleaseValidationError,
    load_synthetic_release,
)


REPOSITORY_ROOT = Path(__file__).resolve().parents[2]


class SyntheticReleaseTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary_directory = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary_directory.name)
        for relative_path in (MANIFEST_RELATIVE_PATH, SOURCE_RELATIVE_PATH):
            target = self.root / relative_path
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(REPOSITORY_ROOT / relative_path, target)
        self.manifest_path = self.root / MANIFEST_RELATIVE_PATH

    def tearDown(self) -> None:
        self.temporary_directory.cleanup()

    def _manifest(self) -> dict[str, object]:
        return json.loads(self.manifest_path.read_text(encoding="utf-8"))

    def _write_manifest(self, value: dict[str, object]) -> None:
        self.manifest_path.write_text(json.dumps(value), encoding="utf-8")

    def test_loads_pinned_synthetic_record_as_immutable_release(self) -> None:
        release = load_synthetic_release(self.manifest_path, self.root)

        self.assertEqual(release.release_id, "v03-m4-synthetic-release-v1")
        self.assertEqual(release.source_sha256, PINNED_SOURCE_SHA256)
        self.assertEqual(release.transform_version, "m4-synthetic-journey-v1")
        self.assertEqual(len(release.records), 1)
        record = release.records[0]
        self.assertEqual(record.message_id, "message-synthetic-m4-001")
        self.assertEqual(record.role, "user")
        self.assertEqual(record.text, "I enjoy morning walks.")
        self.assertIsNone(record.locale)
        self.assertIsNone(record.event_time)
        with self.assertRaises(AttributeError):
            release.release_id = "changed"  # type: ignore[misc]

    def test_resolves_approved_relative_manifest_from_repository_root(self) -> None:
        release = load_synthetic_release(MANIFEST_RELATIVE_PATH, self.root)

        self.assertEqual(release.source_sha256, PINNED_SOURCE_SHA256)

    def test_rejects_manifest_outside_approved_relative_path(self) -> None:
        alternate = self.root / "other.json"
        shutil.copyfile(self.manifest_path, alternate)

        with self.assertRaises(ReleaseValidationError) as raised:
            load_synthetic_release(alternate, self.root)

        self.assertEqual(raised.exception.code, "MANIFEST_PATH_NOT_ALLOWED")

    def test_rejects_source_path_escape(self) -> None:
        manifest = self._manifest()
        manifest["source_path"] = "../../outside.json"
        self._write_manifest(manifest)

        with self.assertRaises(ReleaseValidationError) as raised:
            load_synthetic_release(self.manifest_path, self.root)

        self.assertEqual(raised.exception.code, "SOURCE_PATH_NOT_ALLOWED")

    def test_rejects_manifest_schema_mismatch(self) -> None:
        manifest = self._manifest()
        manifest["record_schema"] = "unapproved.schema.v9"
        self._write_manifest(manifest)

        with self.assertRaises(ReleaseValidationError) as raised:
            load_synthetic_release(self.manifest_path, self.root)

        self.assertEqual(raised.exception.code, "RECORD_SCHEMA_NOT_SUPPORTED")

    def test_rejects_changed_source_bytes(self) -> None:
        source_path = self.root / SOURCE_RELATIVE_PATH
        source_path.write_text(source_path.read_text(encoding="utf-8") + "\n", encoding="utf-8")

        with self.assertRaises(ReleaseValidationError) as raised:
            load_synthetic_release(self.manifest_path, self.root)

        self.assertEqual(raised.exception.code, "SOURCE_CHECKSUM_MISMATCH")

    def test_rejects_unapproved_declared_checksum(self) -> None:
        manifest = self._manifest()
        manifest["source_sha256"] = "0" * 64
        self._write_manifest(manifest)

        with self.assertRaises(ReleaseValidationError) as raised:
            load_synthetic_release(self.manifest_path, self.root)

        self.assertEqual(raised.exception.code, "SOURCE_CHECKSUM_NOT_APPROVED")


if __name__ == "__main__":
    unittest.main()
