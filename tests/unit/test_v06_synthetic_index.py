"""Focused checks for in-memory exact-term synthetic index preparation."""

from __future__ import annotations

from dataclasses import replace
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
    IndexLineageSpec,
    build_index_lineage_manifest,
)
from eidos.retrieval.v06_synthetic_index import (
    SyntheticIndexError,
    build_synthetic_index,
    rebuild_synthetic_index,
)


def _record(text: str = "prefix exact-term suffix", *, source_time: str | None = None) -> CorpusRecord:
    text_digest = hashlib.sha256(text.encode("utf-8")).hexdigest()
    return CorpusRecord(
        corpus_record_id="corpus-record-" + text_digest[:10],
        schema_version=CORPUS_RECORD_SCHEMA_VERSION,
        candidate_status="synthetic_conditional",
        source_locator=SourceLocator(
            source_record_id="source-ref-a",
            conversation_group_id="group-ref-a",
            message_id="message-ref-a",
            content_part_id="part-ref-a",
            message_ordinal=0,
            role="user",
            source_time=source_time,
        ),
        source_time_status="provided" if source_time is not None else "unknown",
        text=text,
        source_span=CorpusSourceSpan(
            start_offset=7,
            end_offset=17,
            text_sha256=text_digest,
        ),
    )


def _build(
    records: tuple[CorpusRecord, ...],
    *,
    config_sha256: str = "b" * 64,
):
    corpus_manifest = build_synthetic_corpus_manifest(records)
    lineage = build_index_lineage_manifest(
        records,
        IndexLineageSpec(
            source_release_ref_id="synthetic-release-ref",
            corpus_manifest_sha256=corpus_manifest.sha256,
            index_ref_id="synthetic-index-ref",
            index_config_ref_id="synthetic-index-config-ref",
            index_config_sha256=config_sha256,
            locale_filter=None,
            filter_ref_ids=("synthetic-filter-ref",),
        ),
    )
    index = build_synthetic_index(records, corpus_manifest, lineage)
    return corpus_manifest, lineage, index


class V06SyntheticIndexTests(unittest.TestCase):
    def test_repeat_build_is_deterministic_and_posts_only_exact_subspan(self) -> None:
        records = (_record(),)
        _, _, first = _build(records)
        _, _, second = _build(records)

        self.assertEqual(first.canonical_bytes, second.canonical_bytes)
        self.assertEqual(first.index_identity_id, second.index_identity_id)
        self.assertEqual(first.manifest_sha256, second.manifest_sha256)
        self.assertEqual(len(first.postings), 1)
        posting = first.postings[0]
        self.assertEqual(posting.term, "exact-term")
        source = posting.sources[0]
        self.assertEqual(source.corpus_record_id, records[0].corpus_record_id)
        self.assertEqual(source.source_record_id, "source-ref-a")
        self.assertEqual(source.message_id, "message-ref-a")
        self.assertEqual(source.content_part_id, "part-ref-a")
        self.assertEqual((source.start_offset, source.end_offset), (7, 17))
        self.assertEqual(source.span_sha256, hashlib.sha256(b"exact-term").hexdigest())
        self.assertNotIn(records[0].text.encode(), first.canonical_bytes)
        self.assertNotIn(b"exact-term", first.canonical_bytes)
        self.assertEqual(first.preparation_status, "PREPARATION_ONLY")
        self.assertFalse(first.runnable)
        self.assertFalse(first.filters_executed)

    def test_unknown_time_is_preserved_as_unknown_without_substitution(self) -> None:
        _, _, index = _build((_record(source_time=None),))

        source = index.postings[0].sources[0]
        self.assertIsNone(source.source_time)
        self.assertEqual(source.source_time_status, "unknown")

    def test_changed_config_and_input_produce_distinct_rebuild_identity(self) -> None:
        original_records = (_record(),)
        _, _, original = _build(original_records)

        _, _, changed_config_index = _build(original_records, config_sha256="c" * 64)
        config_rebuild = rebuild_synthetic_index(
            original,
            original_records,
            build_synthetic_corpus_manifest(original_records),
            build_index_lineage_manifest(
                original_records,
                IndexLineageSpec(
                    source_release_ref_id="synthetic-release-ref",
                    corpus_manifest_sha256=build_synthetic_corpus_manifest(original_records).sha256,
                    index_ref_id="synthetic-index-ref",
                    index_config_ref_id="synthetic-index-config-ref",
                    index_config_sha256="c" * 64,
                    locale_filter=None,
                    filter_ref_ids=("synthetic-filter-ref",),
                ),
            ),
        )
        self.assertTrue(config_rebuild.changed)
        self.assertEqual(config_rebuild.index.index_identity_id, changed_config_index.index_identity_id)

        changed_records = (_record("prefix other-term suffix"),)
        changed_corpus, changed_lineage, changed_index = _build(changed_records)
        input_rebuild = rebuild_synthetic_index(
            original,
            changed_records,
            changed_corpus,
            changed_lineage,
        )
        self.assertTrue(input_rebuild.changed)
        self.assertNotEqual(input_rebuild.index.index_identity_id, original.index_identity_id)
        self.assertNotEqual(changed_index.index_identity_id, original.index_identity_id)

    def test_rejects_corpus_digest_mismatch_and_stale_lineage(self) -> None:
        original_records = (_record(),)
        original_corpus, original_lineage, _ = _build(original_records)
        changed_records = (_record("prefix other-term suffix"),)
        changed_corpus, _, _ = _build(changed_records)

        with self.assertRaises(SyntheticIndexError) as mismatch:
            build_synthetic_index(changed_records, original_corpus, original_lineage)
        self.assertEqual(mismatch.exception.code, "CORPUS_MANIFEST_MISMATCH")

        with self.assertRaises(SyntheticIndexError) as stale:
            build_synthetic_index(changed_records, changed_corpus, original_lineage)
        self.assertEqual(stale.exception.code, "STALE_M4_INDEX_LINEAGE")

    def test_rebuild_rejects_previous_identity_fields_not_bound_to_canonical_bytes(self) -> None:
        records = (_record(),)
        corpus, lineage, index = _build(records)
        tampered = replace(index, index_identity_id="v06si_forged")

        with self.assertRaises(SyntheticIndexError) as invalid:
            rebuild_synthetic_index(tampered, records, corpus, lineage)
        self.assertEqual(invalid.exception.code, "PREVIOUS_SYNTHETIC_INDEX_INVALID")


if __name__ == "__main__":
    unittest.main()
