"""Focused checks for the bytes-only v0.5 synthetic source parser."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
import unittest

from eidos.dataset.sources import SourceValidationError, parse_synthetic_source_record


REPOSITORY_ROOT = Path(__file__).resolve().parents[2]
FIXTURE_PATH = REPOSITORY_ROOT / "evals/fixtures/v05/sources/m1-source-record-v1.json"


class SyntheticSourceParserTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.fixture_bytes = FIXTURE_PATH.read_bytes()
        cls.fixture_sha256 = hashlib.sha256(cls.fixture_bytes).hexdigest()

    @staticmethod
    def _encode(payload: dict[str, object]) -> bytes:
        return json.dumps(payload, ensure_ascii=False, sort_keys=True).encode("utf-8")

    def _payload(self) -> dict[str, object]:
        return json.loads(self.fixture_bytes.decode("utf-8"))

    def _parse(self, data: bytes):
        return parse_synthetic_source_record(
            data,
            expected_sha256=hashlib.sha256(data).hexdigest(),
        )

    def test_parses_fixture_bytes_with_expected_checksum(self) -> None:
        record = parse_synthetic_source_record(
            self.fixture_bytes,
            expected_sha256=self.fixture_sha256,
        )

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

    def test_rejects_checksum_mismatch(self) -> None:
        with self.assertRaises(SourceValidationError) as raised:
            parse_synthetic_source_record(self.fixture_bytes, expected_sha256="0" * 64)

        self.assertEqual(raised.exception.code, "SOURCE_CHECKSUM_MISMATCH")

    def test_rejects_unsupported_record_schema(self) -> None:
        payload = self._payload()
        payload["record_schema"] = "eidos.v05.source-record-v2"

        with self.assertRaises(SourceValidationError) as raised:
            self._parse(self._encode(payload))

        self.assertEqual(raised.exception.code, "SOURCE_FIXTURE_NOT_APPROVED")

    def test_preserves_unicode_codepoint_length_and_half_open_slices(self) -> None:
        record = self._parse(self.fixture_bytes)
        message = record.messages[0]

        self.assertEqual(message.text_codepoint_length, 12)
        self.assertEqual(message.text[8:10], "산책")
        self.assertEqual(message.text[10:11], "🙂")

    def test_rejects_duplicate_json_keys(self) -> None:
        duplicate_key_bytes = (
            b'{"record_schema":"eidos.v05.source-record.v1","synthetic_only":true,'
            b'"source_record_id":"record-a","source_record_id":"record-b",'
            b'"conversation_group_id":"group-a","messages":[]}'
        )

        with self.assertRaises(SourceValidationError) as raised:
            self._parse(duplicate_key_bytes)

        self.assertEqual(raised.exception.code, "SOURCE_JSON_INVALID")

    def test_rejects_non_contiguous_message_order(self) -> None:
        payload = self._payload()
        messages = payload["messages"]
        messages[1]["message_ordinal"] = 3

        with self.assertRaises(SourceValidationError) as raised:
            self._parse(self._encode(payload))

        self.assertEqual(raised.exception.code, "SOURCE_MESSAGE_ORDER_INVALID")

    def test_rejects_unapproved_synthetic_marker(self) -> None:
        payload = self._payload()
        payload["synthetic_only"] = False

        with self.assertRaises(SourceValidationError) as raised:
            self._parse(self._encode(payload))

        self.assertEqual(raised.exception.code, "SOURCE_FIXTURE_NOT_APPROVED")


if __name__ == "__main__":
    unittest.main()
