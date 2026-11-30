"""Focused checks for deterministic conditional synthetic corpus manifests."""

from __future__ import annotations

from dataclasses import replace
import hashlib
from pathlib import Path
import unittest

from eidos.dataset.sources import parse_synthetic_source_record
from eidos.retrieval.v06_corpus import map_synthetic_source_record
from eidos.retrieval.v06_corpus_manifest import (
    CORPUS_MANIFEST_SCHEMA_VERSION,
    build_synthetic_corpus_manifest,
    rebuild_synthetic_corpus_manifest,
)


REPOSITORY_ROOT = Path(__file__).resolve().parents[2]
SOURCE_FIXTURE = REPOSITORY_ROOT / "evals/fixtures/v05/sources/m1-source-record-v1.json"


class V06CorpusManifestTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        source_bytes = SOURCE_FIXTURE.read_bytes()
        source_record = parse_synthetic_source_record(
            source_bytes,
            expected_sha256=hashlib.sha256(source_bytes).hexdigest(),
        )
        cls.source_record = source_record
        cls.records = map_synthetic_source_record(source_record)

    def test_manifest_is_canonical_and_preserves_lineage_and_unknown_time(self) -> None:
        manifest = build_synthetic_corpus_manifest(self.records)

        self.assertEqual(manifest.schema_version, CORPUS_MANIFEST_SCHEMA_VERSION)
        self.assertEqual(manifest.status, "synthetic_conditional")
        self.assertEqual(manifest.sha256, hashlib.sha256(manifest.canonical_bytes).hexdigest())
        self.assertEqual(len(manifest.entries), 2)
        unknown = manifest.entries[1]
        self.assertEqual(unknown.source_record_id, "source-record-v05-walk-001")
        self.assertEqual(unknown.conversation_group_id, "conversation-group-v05-walk-001")
        self.assertEqual(unknown.message_id, "message-v05-walk-002")
        self.assertEqual(unknown.source_time, None)
        self.assertEqual(unknown.source_time_status, "unknown")
        self.assertEqual(unknown.candidate_status, "synthetic_conditional")
        self.assertNotIn(b"Here is a short synthetic acknowledgement.", manifest.canonical_bytes)

    def test_same_input_rebuild_is_stable(self) -> None:
        first = build_synthetic_corpus_manifest(self.records)
        second = build_synthetic_corpus_manifest(self.records)
        rebuild = rebuild_synthetic_corpus_manifest(first, self.records)

        self.assertEqual(first.canonical_bytes, second.canonical_bytes)
        self.assertEqual(first.sha256, second.sha256)
        self.assertFalse(rebuild.changed)
        self.assertEqual(rebuild.manifest.sha256, first.sha256)

    def test_changed_text_input_is_detected(self) -> None:
        changed_message = replace(
            self.source_record.messages[0],
            text=self.source_record.messages[0].text + " ",
        )
        changed_source = replace(
            self.source_record,
            messages=(changed_message, *self.source_record.messages[1:]),
        )
        changed_records = map_synthetic_source_record(changed_source)
        previous = build_synthetic_corpus_manifest(self.records)

        rebuild = rebuild_synthetic_corpus_manifest(previous, changed_records)

        self.assertTrue(rebuild.changed)
        self.assertNotEqual(rebuild.manifest.sha256, previous.sha256)
        self.assertNotEqual(
            rebuild.manifest.entries[0].source_text_sha256,
            previous.entries[0].source_text_sha256,
        )


if __name__ == "__main__":
    unittest.main()
