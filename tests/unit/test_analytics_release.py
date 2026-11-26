"""Focused checks for the pinned aggregate-safe analytics release loader."""

from __future__ import annotations

from dataclasses import asdict
import json
from pathlib import Path
import shutil
import tempfile
import unittest

from eidos.analytics.release import (
    MANIFEST_RELATIVE_PATH,
    PINNED_MANIFEST_SHA256,
    PINNED_SOURCE_SHA256,
    SOURCE_RELATIVE_PATH,
    AnalyticsReleaseError,
    load_analytics_release,
)


REPOSITORY_ROOT = Path(__file__).resolve().parents[2]


class AnalyticsReleaseTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary_directory = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary_directory.name)
        for relative_path in (MANIFEST_RELATIVE_PATH, SOURCE_RELATIVE_PATH):
            target = self.root / relative_path
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(REPOSITORY_ROOT / relative_path, target)
        self.manifest_path = self.root / MANIFEST_RELATIVE_PATH
        self.source_path = self.root / SOURCE_RELATIVE_PATH

    def tearDown(self) -> None:
        self.temporary_directory.cleanup()

    def _read_manifest(self) -> dict[str, object]:
        return json.loads(self.manifest_path.read_text(encoding="utf-8"))

    def _write_manifest(self, manifest: dict[str, object]) -> None:
        self.manifest_path.write_text(json.dumps(manifest), encoding="utf-8")

    def test_loads_pinned_fixture_as_allowlisted_release_metadata(self) -> None:
        release = load_analytics_release(MANIFEST_RELATIVE_PATH, self.root)

        self.assertEqual(release.release_id, "v04-m4-synthetic-release-v1")
        self.assertEqual(release.source_sha256, PINNED_SOURCE_SHA256)
        self.assertEqual(release.manifest_sha256, PINNED_MANIFEST_SHA256)
        self.assertEqual(release.record_count, 1)
        self.assertEqual(len(release.records), 1)
        self.assertEqual(release.records[0].role, "user")
        self.assertIsNone(release.records[0].locale)
        self.assertEqual(release.records[0].time_status, "unknown")

        serialized = json.dumps(asdict(release), sort_keys=True)
        for forbidden in (
            "message-synthetic-m4-001", "content-synthetic-m4-001",
            "I enjoy morning walks.", "message_id", "content_part_id", "text", "spans",
        ):
            self.assertNotIn(forbidden, serialized)

    def test_rejects_manifest_outside_repository_manifest_path(self) -> None:
        with tempfile.TemporaryDirectory() as outside_directory:
            outside = Path(outside_directory) / "v04-analytics-release-v1.json"
            shutil.copyfile(self.manifest_path, outside)

            with self.assertRaises(AnalyticsReleaseError) as raised:
                load_analytics_release(outside, self.root)

        self.assertEqual(raised.exception.code, "MANIFEST_PATH_NOT_ALLOWED")

    def test_rejects_manifest_checksum_mismatch(self) -> None:
        with self.manifest_path.open("ab") as manifest_file:
            manifest_file.write(b" ")

        with self.assertRaises(AnalyticsReleaseError) as raised:
            load_analytics_release(self.manifest_path, self.root)

        self.assertEqual(raised.exception.code, "MANIFEST_CHECKSUM_MISMATCH")

    def test_rejects_source_checksum_mismatch(self) -> None:
        self.source_path.write_bytes(self.source_path.read_bytes() + b" ")

        with self.assertRaises(AnalyticsReleaseError) as raised:
            load_analytics_release(self.manifest_path, self.root)

        self.assertEqual(raised.exception.code, "SOURCE_CHECKSUM_MISMATCH")

    def test_rejects_source_path_escape(self) -> None:
        manifest = self._read_manifest()
        manifest["source_path"] = "../../outside.json"
        self._write_manifest(manifest)

        with self.assertRaises(AnalyticsReleaseError) as raised:
            load_analytics_release(self.manifest_path, self.root)

        self.assertEqual(raised.exception.code, "SOURCE_PATH_NOT_ALLOWED")

    def test_rejects_symlinked_source_outside_repository(self) -> None:
        with tempfile.TemporaryDirectory() as outside_directory:
            outside = Path(outside_directory) / "source.json"
            shutil.copyfile(self.source_path, outside)
            self.source_path.unlink()
            self.source_path.symlink_to(outside)

            with self.assertRaises(AnalyticsReleaseError) as raised:
                load_analytics_release(self.manifest_path, self.root)

        self.assertEqual(raised.exception.code, "SOURCE_PATH_NOT_ALLOWED")

    def test_rejects_non_synthetic_release_kind(self) -> None:
        manifest = self._read_manifest()
        manifest["release_kind"] = "external"
        self._write_manifest(manifest)

        with self.assertRaises(AnalyticsReleaseError) as raised:
            load_analytics_release(self.manifest_path, self.root)

        self.assertEqual(raised.exception.code, "RELEASE_KIND_NOT_ALLOWED")

    def test_rejects_unapproved_rights_declaration(self) -> None:
        manifest = self._read_manifest()
        manifest["rights_declaration"] = "unknown"
        self._write_manifest(manifest)

        with self.assertRaises(AnalyticsReleaseError) as raised:
            load_analytics_release(self.manifest_path, self.root)

        self.assertEqual(raised.exception.code, "RIGHTS_DECLARATION_NOT_APPROVED")


if __name__ == "__main__":
    unittest.main()
