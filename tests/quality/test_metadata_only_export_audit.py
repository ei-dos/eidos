from __future__ import annotations

from io import BytesIO
import json
import unittest
from unittest.mock import patch
from zipfile import ZIP_DEFLATED, ZipFile

from eidos.ingestion.chatgpt_export_metadata import (
    MetadataAuditError,
    MetadataAuditManifest,
    MetadataAuditLimits,
    MetadataField,
    audit_chatgpt_export_metadata,
)


class MetadataOnlyExportAuditTests(unittest.TestCase):
    def test_scans_only_manifest_fields_and_skips_opaque_content_strings(self) -> None:
        sentinel = "SYNTHETIC_PRIVATE_TRANSCRIPT_SENTINEL"
        payload = (
            '{"records":[{"stamp":"2026-11-25T10:20:30.123+09:00",'
            '"content":{"parts":["' + sentinel + '"]}}]}'
        ).encode()
        archive = BytesIO()
        with ZipFile(archive, "w", ZIP_DEFLATED) as zipped:
            zipped.writestr("fixture.json", payload)
            zipped.writestr("ignored.txt", sentinel)
        manifest = MetadataAuditManifest(
            allowed_members=("fixture.json",),
            fields=(MetadataField(("records", "*", "stamp")),),
            opaque_paths=(("records", "*", "content"),),
        )

        decoded_json_arguments: list[bytes | str] = []
        read_sizes: list[int] = []
        real_loads = json.loads
        real_open = ZipFile.open

        class TrackingReader:
            def __init__(self, wrapped):
                self.wrapped = wrapped

            def read(self, size=-1):
                read_sizes.append(size)
                return self.wrapped.read(size)

            def __enter__(self):
                self.wrapped.__enter__()
                return self

            def __exit__(self, *args):
                return self.wrapped.__exit__(*args)

        def observe_loads(value, *args, **kwargs):
            decoded_json_arguments.append(value)
            return real_loads(value, *args, **kwargs)

        def observe_open(archive_file, *args, **kwargs):
            return TrackingReader(real_open(archive_file, *args, **kwargs))

        with (
            patch("eidos.ingestion.chatgpt_export_metadata.json.loads", side_effect=observe_loads),
            patch.object(ZipFile, "open", autospec=True, side_effect=observe_open),
        ):
            report = audit_chatgpt_export_metadata(
                archive.getvalue(), manifest=manifest,
                limits=MetadataAuditLimits(100_000, 4, 50_000, 100_000),
            )

        self.assertNotIn(sentinel, repr(report))
        self.assertTrue(all(sentinel.encode() not in (
            value if isinstance(value, bytes) else value.encode()
        ) for value in decoded_json_arguments))
        self.assertTrue(read_sizes)
        self.assertGreater(max(read_sizes), 1)
        self.assertLessEqual(max(read_sizes), 4096)
        stats = report["members"][0]["fields"][0]
        self.assertEqual(report["members"][0]["root_type"], "object")
        self.assertEqual(report["members"][0]["structure_counts"]["array_count"], 2)
        self.assertEqual(stats["occurrences"], 1)
        self.assertEqual(stats["format_valid"], 1)
        self.assertEqual(stats["timezone_present"], 1)
        self.assertEqual(stats["fractional_precision_max"], 3)

    def test_invalid_opaque_json_reports_content_free_error(self) -> None:
        sentinel = "SYNTHETIC_SECRET_SENTINEL"
        archive = BytesIO()
        with ZipFile(archive, "w") as zipped:
            zipped.writestr("fixture.json", ('{"content":["' + sentinel + '",]}').encode())
        manifest = MetadataAuditManifest(
            allowed_members=("fixture.json",), fields=(), opaque_paths=(("content",),)
        )
        with self.assertRaises(MetadataAuditError) as raised:
            audit_chatgpt_export_metadata(archive.getvalue(), manifest=manifest)
        self.assertEqual(str(raised.exception), "INVALID_JSON")
        self.assertNotIn(sentinel, str(raised.exception))

    def test_manifest_rejects_fields_inside_opaque_path(self) -> None:
        manifest = MetadataAuditManifest(
            allowed_members=("fixture.json",),
            fields=(MetadataField(("records", "*", "content", "stamp")),),
            opaque_paths=(("records", "*", "content"),),
        )
        with self.assertRaises(MetadataAuditError) as raised:
            audit_chatgpt_export_metadata(b"{}", manifest=manifest)
        self.assertEqual(str(raised.exception), "INVALID_AUDIT_MANIFEST")

    def test_duplicate_allowlisted_zip_member_is_rejected(self) -> None:
        archive = BytesIO()
        with self.assertWarns(UserWarning):
            with ZipFile(archive, "w") as zipped:
                zipped.writestr("fixture.json", "{}")
                zipped.writestr("fixture.json", "[]")
        manifest = MetadataAuditManifest(("fixture.json",), (), ())
        with self.assertRaises(MetadataAuditError) as raised:
            audit_chatgpt_export_metadata(archive.getvalue(), manifest=manifest)
        self.assertEqual(str(raised.exception), "DUPLICATE_ARCHIVE_MEMBER")

    def test_duplicate_json_key_in_opaque_content_is_rejected_safely(self) -> None:
        sentinel = "SYNTHETIC_DUPLICATE_KEY_SENTINEL"
        archive = BytesIO()
        with ZipFile(archive, "w") as zipped:
            zipped.writestr(
                "fixture.json",
                ('{"content":{"part":"' + sentinel + '","part":"x"}}').encode(),
            )
        manifest = MetadataAuditManifest(("fixture.json",), (), (("content",),))
        with self.assertRaises(MetadataAuditError) as raised:
            audit_chatgpt_export_metadata(archive.getvalue(), manifest=manifest)
        self.assertEqual(str(raised.exception), "DUPLICATE_JSON_KEY")
        self.assertNotIn(sentinel, str(raised.exception))

    def test_escaped_manifest_string_obeys_retained_token_limit(self) -> None:
        archive = BytesIO()
        with ZipFile(archive, "w") as zipped:
            zipped.writestr("fixture.json", (b'{"stamp":"' + b"\\u0061" * 700 + b'"}'))
        manifest = MetadataAuditManifest(("fixture.json",), (MetadataField(("stamp",)),), ())
        with self.assertRaises(MetadataAuditError) as raised:
            audit_chatgpt_export_metadata(archive.getvalue(), manifest=manifest)
        self.assertEqual(str(raised.exception), "JSON_TOKEN_LIMIT")

    def test_non_ascii_scalar_bytes_fail_closed(self) -> None:
        archive = BytesIO()
        with ZipFile(archive, "w") as zipped:
            zipped.writestr("fixture.json", b'{"content":tr\xffue}')
        manifest = MetadataAuditManifest(("fixture.json",), (), (("content",),))
        with self.assertRaises(MetadataAuditError) as raised:
            audit_chatgpt_export_metadata(archive.getvalue(), manifest=manifest)
        self.assertEqual(str(raised.exception), "INVALID_JSON")


if __name__ == "__main__":
    unittest.main()
