from __future__ import annotations

import json
import unittest

from scripts.v05.audit_synthetic_kit_split import SplitAuditError, _read_metadata_rows


class SplitAuditMetadataTests(unittest.TestCase):
    def test_extracts_only_group_and_language_metadata(self) -> None:
        source_record = {
            "case_id": "case-1",
            "context": "synthetic context",
            "conversation_group_id": "group-1",
            "language": "ko",
            "message_time_utc": None,
            "target_text": "synthetic source text",
        }
        rows = _read_metadata_rows(
            (json.dumps(source_record, ensure_ascii=False) + "\n").encode("utf-8")
        )
        self.assertEqual(rows, [("group-1", "ko")])
        self.assertNotIn("synthetic source text", repr(rows))
        self.assertNotIn("case-1", repr(rows))

    def test_rejects_rows_with_unexpected_fields(self) -> None:
        payload = json.dumps({
            "case_id": "case-1",
            "context": "synthetic context",
            "conversation_group_id": "group-1",
            "language": "en",
            "message_time_utc": None,
            "target_text": "synthetic source text",
            "label": "not permitted in split input",
        }).encode("utf-8")
        with self.assertRaises(SplitAuditError) as error:
            _read_metadata_rows(payload)
        self.assertEqual(str(error.exception), "AUDIT_RECORD_SCHEMA_UNSUPPORTED")


if __name__ == "__main__":
    unittest.main()
