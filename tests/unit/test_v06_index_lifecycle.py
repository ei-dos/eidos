"""Focused checks for non-DB synthetic index lifecycle preparation."""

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
from eidos.retrieval.v06_index_lineage import IndexLineageSpec
from eidos.retrieval.v06_index_lifecycle import (
    IndexLifecycleError,
    advance_synthetic_index_lifecycle,
    empty_synthetic_index_lifecycle,
)


def _record(
    source_record_id: str,
    text: str,
    *,
    source_time: str | None = None,
) -> CorpusRecord:
    term = text.split("|")[1]
    start = len(text.split("|")[0]) + 1
    end = start + len(term)
    return CorpusRecord(
        corpus_record_id=f"corpus-{source_record_id}",
        schema_version=CORPUS_RECORD_SCHEMA_VERSION,
        candidate_status="synthetic_conditional",
        source_locator=SourceLocator(
            source_record_id=source_record_id,
            conversation_group_id=f"group-{source_record_id}",
            message_id=f"message-{source_record_id}",
            content_part_id=f"part-{source_record_id}",
            message_ordinal=0,
            role="user",
            source_time=source_time,
        ),
        source_time_status="provided" if source_time is not None else "unknown",
        text=text,
        source_span=CorpusSourceSpan(
            start_offset=start,
            end_offset=end,
            text_sha256=hashlib.sha256(text.encode("utf-8")).hexdigest(),
        ),
    )


def _spec(config_sha256: str = "b" * 64) -> IndexLineageSpec:
    return IndexLineageSpec(
        source_release_ref_id="synthetic-release-ref",
        corpus_manifest_sha256="0" * 64,
        index_ref_id="synthetic-index-ref",
        index_config_ref_id="synthetic-config-ref",
        index_config_sha256=config_sha256,
        locale_filter=None,
        filter_ref_ids=("synthetic-filter-ref",),
    )


class V06IndexLifecycleTests(unittest.TestCase):
    def test_create_and_exact_replay_are_deterministic_and_non_runnable(self) -> None:
        records = (_record("source-a", "left|cooking|right"),)
        created = advance_synthetic_index_lifecycle(None, records, _spec())
        replay = advance_synthetic_index_lifecycle(created.state, records, _spec())

        self.assertTrue(created.changed)
        self.assertFalse(replay.changed)
        self.assertEqual(created.state.canonical_bytes, replay.state.canonical_bytes)
        self.assertEqual(created.state.manifest_sha256, replay.state.manifest_sha256)
        self.assertFalse(created.state.runnable)
        self.assertEqual(created.state.preparation_status, "PREPARATION_ONLY")
        self.assertEqual(created.state.active_index.postings[0].term, "cooking")

    def test_changed_configuration_rebuild_invalidates_previous_identity(self) -> None:
        records = (_record("source-a", "left|cooking|right"),)
        original = advance_synthetic_index_lifecycle(None, records, _spec())
        rebuilt = advance_synthetic_index_lifecycle(
            original.state,
            records,
            _spec("c" * 64),
        )

        self.assertTrue(rebuilt.changed)
        self.assertNotEqual(
            original.state.active_index.index_identity_id,
            rebuilt.state.active_index.index_identity_id,
        )
        self.assertEqual(
            rebuilt.invalidated_index_identity_ids,
            (original.state.active_index.index_identity_id,),
        )

    def test_changed_input_invalidates_stale_generation_and_exact_lineage_updates(self) -> None:
        original_record = _record("source-a", "left|cooking|right")
        changed_record = _record("source-a", "left|baking|right")
        original = advance_synthetic_index_lifecycle(None, (original_record,), _spec())
        rebuilt = advance_synthetic_index_lifecycle(
            original.state,
            (changed_record,),
            _spec(),
        )

        active_sources = rebuilt.state.active_index.postings[0].sources
        self.assertEqual(len(active_sources), 1)
        self.assertEqual(active_sources[0].source_record_id, "source-a")
        self.assertEqual(active_sources[0].message_id, "message-source-a")
        self.assertEqual((active_sources[0].start_offset, active_sources[0].end_offset), (5, 11))
        self.assertEqual(rebuilt.removed_source_record_ids, ())
        self.assertIn(
            original.state.active_index.index_identity_id,
            rebuilt.state.invalidated_index_identity_ids,
        )
        self.assertEqual(rebuilt.state.active_index.postings[0].term, "baking")

    def test_delete_fence_removes_source_and_stale_replay_cannot_resurrect_it(self) -> None:
        records = (
            _record("source-a", "left|cooking|right"),
            _record("source-b", "left|baking|right"),
        )
        created = advance_synthetic_index_lifecycle(None, records, _spec())
        deleted = advance_synthetic_index_lifecycle(
            created.state,
            records,
            _spec(),
            delete_source_record_ids=("source-a",),
        )
        replay = advance_synthetic_index_lifecycle(deleted.state, records, _spec())

        active_source_ids = {
            source.source_record_id
            for posting in replay.state.active_index.postings
            for source in posting.sources
        }
        self.assertEqual(active_source_ids, {"source-b"})
        self.assertEqual(deleted.removed_source_record_ids, ("source-a",))
        self.assertEqual(replay.state.canonical_bytes, deleted.state.canonical_bytes)
        self.assertFalse(replay.changed)
        self.assertEqual(replay.state.tombstoned_source_record_ids, ("source-a",))

    def test_delete_all_leaves_empty_snapshot_and_unknown_time_unsubstituted(self) -> None:
        records = (_record("source-a", "left|cooking|right"),)
        created = advance_synthetic_index_lifecycle(None, records, _spec())
        source = created.state.active_index.postings[0].sources[0]
        self.assertIsNone(source.source_time)
        self.assertEqual(source.source_time_status, "unknown")

        deleted = advance_synthetic_index_lifecycle(
            created.state,
            records,
            _spec(),
            delete_source_record_ids=("source-a",),
        )
        self.assertIsNone(deleted.state.active_index)
        self.assertEqual(deleted.removed_source_record_ids, ("source-a",))
        self.assertEqual(
            deleted.invalidated_index_identity_ids,
            (created.state.active_index.index_identity_id,),
        )

    def test_tampered_state_fails_closed(self) -> None:
        records = (_record("source-a", "left|cooking|right"),)
        created = advance_synthetic_index_lifecycle(None, records, _spec())
        tampered = replace(created.state, tombstoned_source_record_ids=("source-a",))

        with self.assertRaisesRegex(IndexLifecycleError, "PREVIOUS_LIFECYCLE_STATE_INVALID"):
            advance_synthetic_index_lifecycle(tampered, records, _spec())

    def test_empty_lifecycle_has_deterministic_preparation_marker(self) -> None:
        first = empty_synthetic_index_lifecycle()
        second = empty_synthetic_index_lifecycle()

        self.assertEqual(first.canonical_bytes, second.canonical_bytes)
        self.assertEqual(first.manifest_sha256, second.manifest_sha256)
        self.assertIsNone(first.active_index)
        self.assertFalse(first.runnable)


if __name__ == "__main__":
    unittest.main()
