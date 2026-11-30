from __future__ import annotations

import copy
import unittest

from scripts.v06.prepare_retrieval_harness import (
    build_synthetic_metadata,
    prepare_harness,
)


class RetrievalHarnessPreparationTests(unittest.TestCase):
    def setUp(self) -> None:
        self.manifest, self.config = build_synthetic_metadata()

    def test_valid_metadata_is_explicitly_preparation_only(self) -> None:
        receipt = prepare_harness(self.manifest, self.config)

        self.assertEqual(receipt["preparation_status"], "PREPARATION_ONLY")
        self.assertEqual(receipt["evaluation_status"], "NOT_EVALUATION")
        self.assertEqual(receipt["validation"], "metadata_valid")
        self.assertEqual(len(receipt["manifest_sha256"]), 64)
        self.assertEqual(len(receipt["config_sha256"]), 64)
        self.assertIn("M6 remains unmet.", receipt["limitations"])
        self.assertFalse(any("m6" in key.lower() for key in receipt))

    def test_retrieval_or_evaluation_cannot_be_enabled(self) -> None:
        changed_config = copy.deepcopy(self.config)
        changed_config["evaluation_enabled"] = True

        with self.assertRaisesRegex(ValueError, "PREPARATION_SCOPE_UNSUPPORTED"):
            prepare_harness(self.manifest, changed_config)

    def test_manifest_config_checksum_mismatch_fails_closed(self) -> None:
        changed_manifest = {**self.manifest, "config_sha256": "0" * 64}

        with self.assertRaisesRegex(ValueError, "PREPARATION_CONFIG_CHECKSUM_MISMATCH"):
            prepare_harness(changed_manifest, self.config)

    def test_unknown_manifest_or_config_fields_fail_closed(self) -> None:
        changed_manifest = {**self.manifest, "extra_field": "not-allowed"}
        changed_config = {**self.config, "extra_field": "not-allowed"}

        with self.assertRaisesRegex(ValueError, "PREPARATION_MANIFEST_SCHEMA_INVALID"):
            prepare_harness(changed_manifest, self.config)
        with self.assertRaisesRegex(ValueError, "PREPARATION_CONFIG_SCHEMA_INVALID"):
            prepare_harness(self.manifest, changed_config)

    def test_config_change_without_manifest_rebinding_fails(self) -> None:
        changed_config = copy.deepcopy(self.config)
        changed_config["preparation_id"] = "other-preparation"

        with self.assertRaisesRegex(ValueError, "PREPARATION_METADATA_VERSION_MISMATCH"):
            prepare_harness(self.manifest, changed_config)


if __name__ == "__main__":
    unittest.main()
