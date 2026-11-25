from __future__ import annotations

import unittest

from eidos.memory.source_time import inspect_source_time


class SourceTimeTests(unittest.TestCase):
    def test_preserves_explicit_source_time_and_distinguishes_unknown_or_missing(self):
        source_record = {
            "message": {"timestamp": "2024-06-01T12:34:56.1200+09:00"},
            "other": {"timestamp": None},
        }

        timestamp = inspect_source_time(source_record, ("message", "timestamp"))
        self.assertEqual(timestamp.source_field_path, ("message", "timestamp"))
        self.assertEqual(timestamp.status, "present")
        self.assertEqual(timestamp.source_value, "2024-06-01T12:34:56.1200+09:00")
        self.assertIs(timestamp.timezone_present, True)
        self.assertEqual(timestamp.fractional_precision, 4)

        unknown = inspect_source_time(source_record, ("other", "timestamp"))
        self.assertEqual(unknown.status, "unknown")
        self.assertIsNone(unknown.source_value)
        self.assertIsNone(unknown.timezone_present)

        missing = inspect_source_time(source_record, ("message", "created_at"))
        self.assertEqual(missing.status, "missing")
        self.assertIsNone(missing.source_value)
        self.assertIsNone(missing.fractional_precision)

    def test_timezone_absence_is_not_filled_and_unparsed_value_is_preserved(self):
        source_record = {
            "message": {"timestamp": "2024-06-01T12:34:56"},
            "legacy": {"timestamp": "yesterday afternoon"},
        }

        timestamp = inspect_source_time(source_record, ("message", "timestamp"))
        self.assertIs(timestamp.timezone_present, False)
        self.assertEqual(timestamp.fractional_precision, 0)

        unparsed = inspect_source_time(source_record, ("legacy", "timestamp"))
        self.assertEqual(unparsed.status, "unparsed")
        self.assertEqual(unparsed.source_value, "yesterday afternoon")
        self.assertIsNone(unparsed.timezone_present)


if __name__ == "__main__":
    unittest.main()
