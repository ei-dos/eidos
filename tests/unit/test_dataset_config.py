"""Focused checks for the pinned synthetic dataset configuration."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path
import tempfile
import unittest

from eidos.dataset.config import load_dataset_config
from eidos.dataset.releases import (
    LEGACY_MANIFEST_RELATIVE_PATH,
    MANIFEST_RELATIVE_PATH,
    browser_release_descriptor,
    load_dataset_release,
)
from eidos.dataset.rights import SYNTHETIC_PURPOSE


REPOSITORY_ROOT = Path(__file__).resolve().parents[2]


class DatasetConfigTests(unittest.TestCase):
    def setUp(self) -> None:
        self.release = load_dataset_release(
            MANIFEST_RELATIVE_PATH,
            REPOSITORY_ROOT,
            requested_purpose=SYNTHETIC_PURPOSE,
        )

    def test_loads_checksum_bound_config_and_safe_ui_descriptor(self) -> None:
        config = load_dataset_config(self.release)

        self.assertEqual(config.version, "v05-dataset-config-v2")
        self.assertEqual(config.mapper_version, "synthetic-registry-mapper-v2")
        self.assertEqual(config.max_chunk_tokens, 4096)
        self.assertEqual(config.split_version, self.release.split_version)
        self.assertEqual(config.held_out_fraction, 0.2)
        self.assertEqual(config.evaluator_version, self.release.evaluator_version)
        descriptor = browser_release_descriptor(self.release)
        self.assertEqual(set(descriptor), {
            "release_id", "manifest_sha256", "release_key", "source_id", "source_sha256",
            "registry_path", "registry_sha256", "guideline_version", "guideline_path",
            "guideline_sha256", "config_path", "config_sha256", "annotation_schema_version",
        })
        self.assertNotIn("I enjoy 산책🙂.", repr(descriptor))
        self.assertEqual(descriptor["config_path"], "configs/v05/dataset-config-v2.json")

    def test_legacy_release_keeps_its_original_pinned_config(self) -> None:
        release = load_dataset_release(
            LEGACY_MANIFEST_RELATIVE_PATH,
            REPOSITORY_ROOT,
            requested_purpose=SYNTHETIC_PURPOSE,
        )
        config = load_dataset_config(release)

        self.assertEqual(config.version, "v05-dataset-config-v1")
        self.assertEqual(config.mapper_version, "synthetic-registry-mapper-v1")
        self.assertEqual(
            browser_release_descriptor(release)["config_path"],
            "configs/v05/dataset-config-v1.json",
        )

    def test_rejects_config_bytes_changed_after_release_validation(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            changed = Path(directory) / "changed-config.json"
            changed.write_bytes(self.release.config_path.read_bytes() + b" ")
            with self.assertRaisesRegex(ValueError, "^CONFIG_CHECKSUM_MISMATCH$"):
                load_dataset_config(replace(self.release, config_path=changed))

    def test_rejects_manifest_guideline_version_drift(self) -> None:
        with self.assertRaisesRegex(ValueError, "^CONFIG_RELEASE_VERSION_MISMATCH$"):
            load_dataset_config(replace(self.release, guideline_version="other-guideline-v1"))


if __name__ == "__main__":
    unittest.main()
