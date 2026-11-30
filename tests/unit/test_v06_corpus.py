"""Focused checks for the synthetic-only v0.6 corpus record mapper."""

from __future__ import annotations

from dataclasses import replace
import hashlib
from pathlib import Path
import unittest

from eidos.dataset.sources import parse_synthetic_source_record
from eidos.retrieval.v06_corpus import (
    CORPUS_RECORD_SCHEMA_VERSION,
    map_synthetic_source_record,
)


REPOSITORY_ROOT = Path(__file__).resolve().parents[2]
SOURCE_FIXTURE = REPOSITORY_ROOT / "evals/fixtures/v05/sources/m1-source-record-v1.json"


class V06CorpusMapperTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.source_bytes = SOURCE_FIXTURE.read_bytes()
        cls.source_record = parse_synthetic_source_record(
            cls.source_bytes,
            expected_sha256=hashlib.sha256(cls.source_bytes).hexdigest(),
        )

    def test_maps_each_message_with_exact_locator_and_full_source_span(self) -> None:
        records = map_synthetic_source_record(self.source_record)

        self.assertEqual(len(records), len(self.source_record.messages))
        self.assertEqual([row.source_locator.message_ordinal for row in records], [0, 1])
        for source_message, row in zip(self.source_record.messages, records, strict=True):
            self.assertEqual(row.schema_version, CORPUS_RECORD_SCHEMA_VERSION)
            self.assertEqual(row.candidate_status, "synthetic_conditional")
            self.assertEqual(row.source_locator.source_record_id, self.source_record.source_record_id)
            self.assertEqual(row.source_locator.conversation_group_id, self.source_record.conversation_group_id)
            self.assertEqual(row.source_locator.message_id, source_message.message_id)
            self.assertEqual(row.source_locator.content_part_id, source_message.content_part_id)
            self.assertEqual(row.source_locator.message_ordinal, source_message.message_ordinal)
            self.assertEqual(row.source_locator.role, source_message.role)
            self.assertEqual(row.source_locator.source_time, source_message.source_time)
            self.assertEqual(row.text, source_message.text)
            self.assertEqual((row.source_span.start_offset, row.source_span.end_offset), (0, len(source_message.text)))
            self.assertEqual(
                row.text[row.source_span.start_offset:row.source_span.end_offset],
                source_message.text,
            )
            self.assertEqual(
                row.source_span.text_sha256,
                hashlib.sha256(source_message.text.encode("utf-8")).hexdigest(),
            )

    def test_preserves_unknown_time_without_treating_candidate_as_m6_result(self) -> None:
        records = map_synthetic_source_record(self.source_record)
        unknown_time_record = records[1]

        self.assertIsNone(unknown_time_record.source_locator.source_time)
        self.assertEqual(unknown_time_record.source_time_status, "unknown")
        self.assertEqual(unknown_time_record.candidate_status, "synthetic_conditional")
        self.assertNotIn("m6_pass", unknown_time_record.candidate_status)
        self.assertNotIn("quality", unknown_time_record.candidate_status)

    def test_record_ids_are_stable_for_the_same_source_record(self) -> None:
        first = map_synthetic_source_record(self.source_record)
        second = map_synthetic_source_record(self.source_record)

        self.assertEqual(
            [row.corpus_record_id for row in first],
            [row.corpus_record_id for row in second],
        )

        changed_message = replace(
            self.source_record.messages[0],
            text=self.source_record.messages[0].text + " ",
        )
        changed_source = replace(
            self.source_record,
            messages=(changed_message, *self.source_record.messages[1:]),
        )
        changed = map_synthetic_source_record(changed_source)
        self.assertNotEqual(first[0].corpus_record_id, changed[0].corpus_record_id)
        self.assertEqual(first[1].corpus_record_id, changed[1].corpus_record_id)


if __name__ == "__main__":
    unittest.main()
