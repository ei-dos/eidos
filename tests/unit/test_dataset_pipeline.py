"""Focused checks for rights-gated, checksum-matched source loading."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from eidos.dataset import pipeline
from eidos.dataset.releases import (
    LEGACY_CONFIG_RELATIVE_PATH,
    GUIDELINE_RELATIVE_PATH,
    LEGACY_MANIFEST_RELATIVE_PATH,
    REGISTRY_RELATIVE_PATH,
)
from eidos.dataset.rights import (
    SYNTHETIC_ATTRIBUTION,
    SYNTHETIC_OUTPUT_SCOPE,
    SYNTHETIC_PURPOSE,
    SYNTHETIC_RETENTION,
    SYNTHETIC_SOURCE_ID,
    SYNTHETIC_SOURCE_PATH,
)
from eidos.dataset.sources import SourceValidationError
from eidos.dataset.contracts import ANNOTATION_SCHEMA_VERSION


REPOSITORY_ROOT = Path(__file__).resolve().parents[2]


class DatasetPipelineTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary_directory = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary_directory.name).resolve()
        self.source_path = self.root / SYNTHETIC_SOURCE_PATH
        self.source_path.parent.mkdir(parents=True)
        self.manifest_path = self.root / LEGACY_MANIFEST_RELATIVE_PATH
        self.manifest_path.parent.mkdir(parents=True, exist_ok=True)
        self.config_path = self.root / LEGACY_CONFIG_RELATIVE_PATH
        self.config_path.parent.mkdir(parents=True, exist_ok=True)
        self.config_bytes = b'{"dataset_config_version":"v05-dataset-config-v1"}'
        self.config_path.write_bytes(self.config_bytes)
        self.registry_path = self.root / REGISTRY_RELATIVE_PATH
        self.registry_path.parent.mkdir(parents=True, exist_ok=True)
        self.registry_bytes = (REPOSITORY_ROOT / REGISTRY_RELATIVE_PATH).read_bytes()
        self.registry_path.write_bytes(self.registry_bytes)
        self.guideline_path = self.root / GUIDELINE_RELATIVE_PATH
        self.guideline_path.parent.mkdir(parents=True, exist_ok=True)
        self.guideline_bytes = (REPOSITORY_ROOT / GUIDELINE_RELATIVE_PATH).read_bytes()
        self.guideline_path.write_bytes(self.guideline_bytes)
        self.source_bytes = self._source_bytes()
        self.source_path.write_bytes(self.source_bytes)
        self.manifest_path.write_text(
            json.dumps(self._manifest(), sort_keys=True, separators=(",", ":")),
            encoding="utf-8",
        )

    def tearDown(self) -> None:
        self.temporary_directory.cleanup()

    @staticmethod
    def _source_bytes() -> bytes:
        source = {
            "record_schema": "eidos.v05.source-record.v1",
            "synthetic_only": True,
            "source_record_id": "temp-source-record-001",
            "conversation_group_id": "temp-conversation-group-001",
            "messages": [{
                "message_id": "temp-message-001",
                "content_part_id": "temp-content-001",
                "message_ordinal": 0,
                "role": "user",
                "locale": "en",
                "source_time": None,
                "text": "A generated synthetic source sentence.",
            }],
        }
        return json.dumps(source, sort_keys=True, separators=(",", ":")).encode("utf-8")

    def _manifest(self) -> dict[str, object]:
        return {
            "manifest_version": 1,
            "source_id": SYNTHETIC_SOURCE_ID,
            "release_id": "temp-synthetic-release-v1",
            "release_kind": "synthetic",
            "source_path": SYNTHETIC_SOURCE_PATH,
            "source_sha256": hashlib.sha256(self.source_bytes).hexdigest(),
            "record_schema": "eidos.v05.source-record.v1",
            "rights_declaration": SYNTHETIC_ATTRIBUTION,
            "attribution": SYNTHETIC_ATTRIBUTION,
            "permitted_purpose": SYNTHETIC_PURPOSE,
            "retention": SYNTHETIC_RETENTION,
            "output_scope": SYNTHETIC_OUTPUT_SCOPE,
            "code_revision": "abcdef1234567",
            "parser_version": "m1-source-v1",
            "transform_version": "m4-evidence-v1",
            "schema_version": "v05-dataset-v1",
            "annotation_schema_version": ANNOTATION_SCHEMA_VERSION,
            "config_path": LEGACY_CONFIG_RELATIVE_PATH.as_posix(),
            "config_sha256": hashlib.sha256(self.config_bytes).hexdigest(),
            "registry_path": REGISTRY_RELATIVE_PATH.as_posix(),
            "registry_sha256": hashlib.sha256(self.registry_bytes).hexdigest(),
            "guideline_path": GUIDELINE_RELATIVE_PATH.as_posix(),
            "guideline_sha256": hashlib.sha256(self.guideline_bytes).hexdigest(),
            "guideline_version": "pending-m2-v1",
            "split_version": "pending-m6-v1",
            "evaluator_version": "pending-m6-v1",
        }

    def test_loads_source_only_after_release_validation(self) -> None:
        loaded = pipeline.load_released_source_record(
            self.manifest_path,
            self.root,
            requested_purpose=SYNTHETIC_PURPOSE,
        )

        self.assertEqual(loaded.release.source_sha256, hashlib.sha256(self.source_bytes).hexdigest())
        self.assertEqual(loaded.source_record.source_record_id, "temp-source-record-001")
        self.assertEqual(loaded.source_record.messages[0].message_id, "temp-message-001")
        self.assertEqual(loaded.source_record.messages[0].text, "A generated synthetic source sentence.")

    def test_changed_bytes_fail_before_source_json_decoding(self) -> None:
        validated_load = pipeline.load_dataset_release

        def validate_then_change_bytes(*args, **kwargs):
            release = validated_load(*args, **kwargs)
            self.source_path.write_bytes(b"changed bytes that are not the released fixture")
            return release

        with patch.object(
            pipeline, "load_dataset_release", side_effect=validate_then_change_bytes,
        ), patch("eidos.dataset.sources._decode_fixture") as decode_fixture:
            with self.assertRaises(SourceValidationError) as raised:
                pipeline.load_released_source_record(
                    self.manifest_path,
                    self.root,
                    requested_purpose=SYNTHETIC_PURPOSE,
                )

        self.assertEqual(raised.exception.code, "SOURCE_CHECKSUM_MISMATCH")
        decode_fixture.assert_not_called()


if __name__ == "__main__":
    unittest.main()
