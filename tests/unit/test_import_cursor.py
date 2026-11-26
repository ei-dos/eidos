from __future__ import annotations

from datetime import datetime, timezone
import unittest
from uuid import UUID

from eidos.storage.repositories import (
    StorageValidationError,
    _decode_import_cursor,
    _encode_import_cursor,
)


class ImportCursorTests(unittest.TestCase):
    def test_cursor_round_trips_stable_ordering_key(self) -> None:
        accepted_at = datetime(2026, 11, 26, 12, 30, tzinfo=timezone.utc)
        import_id = UUID("019b5a10-0000-7000-8000-000000000001")
        cursor = _encode_import_cursor(accepted_at, import_id)
        self.assertEqual(_decode_import_cursor(cursor), (accepted_at, import_id))

    def test_cursor_rejects_malformed_or_non_v7_identifier(self) -> None:
        for value in ("!", "e30", "eyJhY2NlcHRlZF9hdCI6Im4ifQ"):
            with self.subTest(value=value), self.assertRaises(StorageValidationError):
                _decode_import_cursor(value)


if __name__ == "__main__":
    unittest.main()
