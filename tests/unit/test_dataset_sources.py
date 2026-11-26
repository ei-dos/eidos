"""Focused checks for v0.5 synthetic source normalization."""

from __future__ import annotations

import json
from pathlib import Path
import shutil
import tempfile
import unittest

from eidos.dataset.sources import (
    SOURCE_RELATIVE_PATH,
    SourceValidationError,
    load_synthetic_source_record,
)


REPOSITORY_ROOT = Path(__file__).resolve().parents[2]


class SyntheticSourceTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary_directory = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary_directory.name)
        self.fixture_path = self.root / SOURCE_RELATIVE_PATH
        self.fixture_path.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(REPOSITORY_ROOT / SOURCE_RELATIVE_PATH, self.fixture_path)

    def tearDown(self) -> None:
        self.temporary_directory.cleanup()

    def _payload(self) -> dict[str, object]:
        return json.loads(self.fixture_path.read_text(encoding="utf-8"))

    def _write(self, payload: dict[str, object]) -> None:
        self.fixture_path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")

    def test_loads_explicit_lineage_order_and_source_metadata(self) -> None:
        record = load_synthetic_source_record(SOURCE_RELATIVE_PATH, self.root)

        self.assertEqual(record.source_record_id, "source-record-v05-walk-001")
        self.assertEqual(record.conversation_group_id, "conversation-group-v05-walk-001")
        self.assertEqual([message.message_ordinal for message in record.messages], [0, 1])
        first, second = record.messages
        self.assertEqual(first.message_id, "message-v05-walk-001")
        self.assertEqual(first.content_part_id, "content-v05-walk-001")
        self.assertEqual(first.role, "user")
        self.assertEqual(first.locale, "ko-KR")
        self.assertEqual(first.source_time, "2025-02-03T09:15:00+09:00")
        self.assertEqual(first.text, "I enjoy 산책🙂.")
        self.assertEqual(second.role, "assistant")
        self.assertIsNone(second.source_time)
        self.assertEqual(second.text, "Here is a short synthetic acknowledgement.")

    def test_preserves_unicode_codepoint_length_and_half_open_slices(self) -> None:
        record = load_synthetic_source_record(self.fixture_path, self.root)
        message = record.messages[0]

        self.assertEqual(message.text_codepoint_length, 12)
        self.assertEqual(message.text[8:10], "산책")
        self.assertEqual(message.text[10:11], "🙂")

    def test_rejects_fixture_path_outside_the_approved_root(self) -> None:
        with tempfile.TemporaryDirectory() as outside_directory:
            outside = Path(outside_directory) / "source.json"
            shutil.copyfile(self.fixture_path, outside)

            with self.assertRaises(SourceValidationError) as raised:
                load_synthetic_source_record(outside, self.root)

        self.assertEqual(raised.exception.code, "SOURCE_PATH_NOT_ALLOWED")

    def test_rejects_symlink_escape(self) -> None:
        with tempfile.TemporaryDirectory() as outside_directory:
            outside = Path(outside_directory) / "source.json"
            shutil.copyfile(self.fixture_path, outside)
            self.fixture_path.unlink()
            self.fixture_path.symlink_to(outside)

            with self.assertRaises(SourceValidationError) as raised:
                load_synthetic_source_record(self.fixture_path, self.root)

        self.assertEqual(raised.exception.code, "SOURCE_PATH_NOT_ALLOWED")

    def test_rejects_non_synthetic_fixture(self) -> None:
        payload = self._payload()
        payload["synthetic_only"] = False
        self._write(payload)

        with self.assertRaises(SourceValidationError) as raised:
            load_synthetic_source_record(self.fixture_path, self.root)

        self.assertEqual(raised.exception.code, "SOURCE_FIXTURE_NOT_APPROVED")

    def test_rejects_non_contiguous_message_ordinal(self) -> None:
        payload = self._payload()
        messages = payload["messages"]
        messages[1]["message_ordinal"] = 3
        self._write(payload)

        with self.assertRaises(SourceValidationError) as raised:
            load_synthetic_source_record(self.fixture_path, self.root)

        self.assertEqual(raised.exception.code, "SOURCE_MESSAGE_ORDER_INVALID")

    def test_rejects_duplicate_json_keys(self) -> None:
        self.fixture_path.write_text(
            '{"record_schema":"eidos.v05.source-record.v1","synthetic_only":true,'
            '"source_record_id":"record-a","source_record_id":"record-b",'
            '"conversation_group_id":"group-a","messages":[]}',
            encoding="utf-8",
        )

        with self.assertRaises(SourceValidationError) as raised:
            load_synthetic_source_record(self.fixture_path, self.root)

        self.assertEqual(raised.exception.code, "SOURCE_JSON_INVALID")


if __name__ == "__main__":
    unittest.main()
