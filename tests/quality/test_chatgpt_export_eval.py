from __future__ import annotations

import unittest

from eidos.ingestion.chatgpt_export import (
    ChatGPTExportLimits,
    parse_chatgpt_export_file,
    parse_chatgpt_export_input,
    parse_chatgpt_export_json,
)
from eidos.quality.chatgpt_export_eval import _load_fixture, _zip_export, evaluate_chatgpt_export_bytes
from eidos.ingestion.synthetic import ImportFormatError


class ChatGPTExportEvaluationTests(unittest.TestCase):
    def test_full_content_parser_requires_explicit_synthetic_fixture_mode(self) -> None:
        fixture, source_bytes = _load_fixture()
        parsers = (
            lambda: parse_chatgpt_export_json(source_bytes),
            lambda: parse_chatgpt_export_file(source_bytes),
            lambda: parse_chatgpt_export_input(
                source_bytes,
                fixture["import_context"],
                fixture["parser"],
                fixture["synthetic_id_plan"],
            ),
        )
        for parser in parsers:
            with self.subTest(parser=parser):
                with self.assertRaisesRegex(
                    ImportFormatError, "OPENAI_EXPORT_CONTENT_INGESTION_DISABLED"
                ):
                    parser()

    def test_synthetic_json_export_to_m2_projection(self) -> None:
        _, source_bytes = _load_fixture()
        report = evaluate_chatgpt_export_bytes(source_bytes)
        self.assertTrue(report.passed)
        self.assertTrue(all(check.status == "pass" for check in report.checks))

    def test_synthetic_zip_export_to_m2_projection(self) -> None:
        _, source_bytes = _load_fixture()
        report = evaluate_chatgpt_export_bytes(
            _zip_export(source_bytes),
            archive_limits=ChatGPTExportLimits(100_000, 10, 100_000, 100_000),
        )
        self.assertTrue(report.passed)
        self.assertTrue(all(check.status == "pass" for check in report.checks))

    def test_invalid_archive_fails_safely(self) -> None:
        report = evaluate_chatgpt_export_bytes(
            b"PK\x03\x04bad",
            archive_limits=ChatGPTExportLimits(100_000, 10, 100_000, 100_000),
        )
        self.assertFalse(report.passed)
        self.assertEqual(report.checks[0].name, "adapter_pipeline")
        self.assertEqual(report.checks[0].status, "fail")
