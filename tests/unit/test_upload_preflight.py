from __future__ import annotations

from io import BytesIO
import unittest
from zipfile import ZIP_DEFLATED, ZipFile

from eidos.ingestion.upload_preflight import UploadPreflightLimits, preflight_zip_upload


def build_zip(entries: list[tuple[str, bytes]]) -> bytes:
    buffer = BytesIO()
    with ZipFile(buffer, "w", compression=ZIP_DEFLATED) as archive:
        for name, payload in entries:
            archive.writestr(name, payload)
    return buffer.getvalue()


class UploadPreflightTests(unittest.TestCase):
    def test_checks_synthetic_zip_metadata_without_decoding_member_content(self):
        limits = UploadPreflightLimits(
            max_archive_bytes=4096,
            max_member_count=4,
            max_member_uncompressed_bytes=64,
            max_total_uncompressed_bytes=128,
            max_compression_ratio=20,
        )
        accepted = preflight_zip_upload(
            build_zip([("conversation/data.bin", b"\xff\xfe synthetic bytes")]), limits
        )
        self.assertTrue(accepted.accepted)
        self.assertEqual(accepted.error_codes, ())
        self.assertEqual(accepted.member_count, 1)

        cases = (
            ([ ("../escape.txt", b"x") ], {"ARCHIVE_MEMBER_PATH_TRAVERSAL"}),
            ([ ("/absolute.txt", b"x") ], {"ABSOLUTE_ARCHIVE_MEMBER_PATH"}),
            ([ ("same.txt", b"a"), ("SAME.txt", b"b") ], {"DUPLICATE_ARCHIVE_MEMBER_NAME"}),
            ([ ("large.txt", b"x" * 65) ], {"ARCHIVE_MEMBER_SIZE_LIMIT_EXCEEDED"}),
            (
                [("a", b"a"), ("b", b"b"), ("c", b"c"), ("d", b"d"), ("e", b"e")],
                {"ARCHIVE_MEMBER_COUNT_LIMIT_EXCEEDED"},
            ),
        )
        for entries, expected_codes in cases:
            with self.subTest(expected_codes=expected_codes):
                report = preflight_zip_upload(build_zip(entries), limits)
                self.assertFalse(report.accepted)
                self.assertTrue(expected_codes.issubset(report.error_codes))
                self.assertNotIn("../escape.txt", repr(report))
                self.assertNotIn("ratio.txt", repr(report))


if __name__ == "__main__":
    unittest.main()
