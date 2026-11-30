"""Focused checks for metadata-only synthetic index lineage manifests."""

from __future__ import annotations

import hashlib
import unittest

from eidos.dataset.contracts import SourceLocator
from eidos.retrieval.v06_corpus import (
    CORPUS_RECORD_SCHEMA_VERSION,
    CorpusRecord,
    CorpusSourceSpan,
)
from eidos.retrieval.v06_corpus_manifest import build_synthetic_corpus_manifest
from eidos.retrieval.v06_index_lineage import (
    build_index_lineage_manifest,
    IndexLineageError,
    IndexLineageSpec,
)


def _synthetic_record() -> CorpusRecord:
    text = "local synthetic span"
    text_digest = hashlib.sha256(text.encode("utf-8")).hexdigest()
    return CorpusRecord(
        corpus_record_id="record-ref-a",
        schema_version=CORPUS_RECORD_SCHEMA_VERSION,
        candidate_status="synthetic_conditional",
        source_locator=SourceLocator(
            source_record_id="source-ref-a",
            conversation_group_id="group-ref-a",
            message_id="message-ref-a",
            content_part_id="part-ref-a",
            message_ordinal=4,
            role="user",
            source_time=None,
        ),
        source_time_status="unknown",
        text=text,
        source_span=CorpusSourceSpan(
            start_offset=6,
            end_offset=len(text),
            text_sha256=text_digest,
        ),
    )


def _spec(
    record: CorpusRecord,
    *,
    locale_filter: str | None = None,
    corpus_manifest_sha256: str | None = None,
) -> IndexLineageSpec:
    return IndexLineageSpec(
        source_release_ref_id="release-ref-a",
        corpus_manifest_sha256=(
            corpus_manifest_sha256
            or build_synthetic_corpus_manifest((record,)).sha256
        ),
        index_ref_id="index-ref-a",
        index_config_ref_id="index-config-ref-a",
        index_config_sha256="b" * 64,
        locale_filter=locale_filter,
        filter_ref_ids=("filter-ref-a",),
    )


class V06IndexLineageTests(unittest.TestCase):
    def test_manifest_preserves_exact_subspan_lineage_and_unknown_time(self) -> None:
        record = _synthetic_record()
        manifest = build_index_lineage_manifest((record,), _spec(record))

        self.assertEqual(manifest.preparation_status, "PREPARATION_ONLY")
        self.assertFalse(manifest.runnable)
        self.assertEqual(manifest.candidate_status, "synthetic_conditional")
        self.assertEqual(manifest.source_release_ref_id, "release-ref-a")
        self.assertEqual(manifest.corpus_manifest_sha256, _spec(record).corpus_manifest_sha256)
        self.assertEqual(manifest.index_ref_id, "index-ref-a")
        self.assertEqual(manifest.index_config_ref_id, "index-config-ref-a")
        entry = manifest.entries[0]
        self.assertEqual(entry.source_record_id, "source-ref-a")
        self.assertEqual(entry.message_id, "message-ref-a")
        self.assertEqual(entry.content_part_id, "part-ref-a")
        self.assertEqual((entry.start_offset, entry.end_offset), (6, len(record.text)))
        self.assertEqual(entry.source_time, None)
        self.assertEqual(entry.source_time_status, "unknown")
        self.assertEqual(entry.source_text_sha256, hashlib.sha256(record.text.encode()).hexdigest())
        self.assertEqual(entry.span_sha256, hashlib.sha256(record.text[6:].encode()).hexdigest())
        self.assertNotIn(record.text.encode(), manifest.canonical_bytes)
        self.assertEqual(manifest.manifest_sha256, hashlib.sha256(manifest.canonical_bytes).hexdigest())

    def test_explicit_locale_filter_is_carried_without_language_inference(self) -> None:
        record = _synthetic_record()
        unfiltered = build_index_lineage_manifest((record,), _spec(record))
        explicit = build_index_lineage_manifest((record,), _spec(record, locale_filter="en"))

        self.assertIsNone(unfiltered.locale_filter)
        self.assertEqual(explicit.locale_filter, "en")
        self.assertNotEqual(unfiltered.index_identity_id, explicit.index_identity_id)

    def test_same_inputs_produce_same_canonical_manifest(self) -> None:
        record = _synthetic_record()
        first = build_index_lineage_manifest((record,), _spec(record))
        second = build_index_lineage_manifest((record,), _spec(record))

        self.assertEqual(first.index_identity_id, second.index_identity_id)
        self.assertEqual(first.canonical_bytes, second.canonical_bytes)
        self.assertEqual(first.manifest_sha256, second.manifest_sha256)

    def test_corpus_manifest_digest_must_match_exact_inputs(self) -> None:
        record = _synthetic_record()

        with self.assertRaisesRegex(IndexLineageError, "CORPUS_MANIFEST_SHA256_MISMATCH"):
            build_index_lineage_manifest(
                (record,),
                _spec(record, corpus_manifest_sha256="a" * 64),
            )


if __name__ == "__main__":
    unittest.main()
