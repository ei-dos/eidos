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
    CorpusManifestError,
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
        self.assertEqual(
            manifest.sha256,
            "286cf2767b21fdf48e24a371bf1b1b22e825ba3487020825255ba58340b00ef5",
        )
        self.assertEqual(
            [entry.corpus_record_id for entry in manifest.entries],
            [
                "v06c_561cfac7b81a70dbec59b8951fb80bd17ce30666aa430d58662142c31cd6e31a",
                "v06c_ae6c983d2666dcc8f61cf5dc3ac3e32125455d5e9bbf65c9bbd1226fb0d90834",
            ],
        )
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

    def test_malformed_record_shapes_fail_with_content_free_errors(self) -> None:
        record = self.records[0]
        malformed_records = (
            replace(record, corpus_record_id=None),
            replace(record, source_locator=None),
            replace(record, source_span=None),
            replace(record, text=None),
            replace(record, source_time_status=[]),
        )
        for malformed in malformed_records:
            with self.subTest(record_type=type(malformed).__name__):
                with self.assertRaises(CorpusManifestError) as raised:
                    build_synthetic_corpus_manifest((malformed,))
                self.assertNotIn(record.text, str(raised.exception))
                self.assertTrue(raised.exception.code.startswith("CORPUS_"))

    def test_malformed_locator_fields_fail_closed(self) -> None:
        record = self.records[0]
        malformed_locator = object.__new__(type(record.source_locator))
        for name in (
            "source_record_id",
            "conversation_group_id",
            "message_id",
            "content_part_id",
            "message_ordinal",
            "role",
            "source_time",
        ):
            object.__setattr__(malformed_locator, name, getattr(record.source_locator, name))
        for name, value in (("message_ordinal", True), ("role", "")):
            with self.subTest(field=name):
                object.__setattr__(malformed_locator, name, value)
                malformed = replace(record, source_locator=malformed_locator)
                with self.assertRaisesRegex(CorpusManifestError, "CORPUS_LOCATOR_INVALID"):
                    build_synthetic_corpus_manifest((malformed,))
                object.__setattr__(malformed_locator, name, getattr(record.source_locator, name))

    def test_malformed_span_shapes_fail_closed(self) -> None:
        record = self.records[0]
        malformed_spans = (
            (False, record.source_span.end_offset, record.source_span.text_sha256),
            (0, len(record.text) + 1, record.source_span.text_sha256),
            (0, record.source_span.end_offset, "0" * 64),
        )
        for start, end, digest in malformed_spans:
            malformed_span = object.__new__(type(record.source_span))
            object.__setattr__(malformed_span, "start_offset", start)
            object.__setattr__(malformed_span, "end_offset", end)
            object.__setattr__(malformed_span, "text_sha256", digest)
            malformed = replace(record, source_span=malformed_span)
            with self.subTest(start=start, end=end), self.assertRaisesRegex(
                CorpusManifestError, "CORPUS_SOURCE_SPAN_INVALID"
            ):
                build_synthetic_corpus_manifest((malformed,))

    def test_source_time_status_must_match_nullable_locator_time(self) -> None:
        malformed = replace(self.records[0], source_time_status="unknown")

        with self.assertRaisesRegex(
            CorpusManifestError, "CORPUS_RECORD_NOT_CONDITIONAL_SYNTHETIC"
        ):
            build_synthetic_corpus_manifest((malformed,))

    def test_invalid_utf8_metadata_fails_before_json_serialization(self) -> None:
        record = self.records[0]
        malformed = replace(record, corpus_record_id="invalid\ud800id")

        with self.assertRaisesRegex(CorpusManifestError, "CORPUS_RECORD_ID_INVALID"):
            build_synthetic_corpus_manifest((malformed,))


if __name__ == "__main__":
    unittest.main()
