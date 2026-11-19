from __future__ import annotations

import json
import unittest
from pathlib import Path

from eidos.ingestion.synthetic import ImportFormatError, parse_synthetic_input


ROOT = Path(__file__).resolve().parents[2]
FIXTURE_PATH = ROOT / "evals/fixtures/vertical-slice-synthetic-v1.json"


def parser_inputs():
    fixture = json.loads(FIXTURE_PATH.read_text(encoding="utf-8"))
    source_bytes = (FIXTURE_PATH.parent / fixture["source_file"]).read_bytes()
    source = json.loads(source_bytes)
    return (
        source,
        fixture["import_context"],
        source_bytes,
        fixture["parser"],
        fixture["synthetic_id_plan"],
    )


class IngestionHardeningTests(unittest.TestCase):
    def parse(self, inputs):
        return parse_synthetic_input(*inputs)

    def test_preserves_ordered_text_parts_with_distinct_ids(self):
        inputs = list(parser_inputs())
        source = inputs[0]
        source["messages"][0]["content_parts"] = [
            {"type": "text", "text": "Synthetic first segment."},
            {"type": "text", "text": "Synthetic second segment."},
        ]
        id_plan = dict(inputs[4])
        id_plan["content_part_ids"] = [
            [
                "01a1f25d-2b64-7051-8e70-ed3ecd6a42a7",
                "01a1f25d-2b64-7051-8e70-ed3ecd6a42a8",
            ],
            id_plan["content_part_ids"][1],
        ]
        inputs[4] = id_plan

        _, messages = self.parse(inputs)

        parts = messages[0]["content_parts"]
        self.assertEqual([part["text"] for part in parts], [
            "Synthetic first segment.",
            "Synthetic second segment.",
        ])
        self.assertEqual(len({part["content_part_id"] for part in parts}), 2)

    def test_legacy_single_part_id_is_supported(self):
        _, messages = self.parse(parser_inputs())
        self.assertEqual(
            messages[0]["content_parts"][0]["content_part_id"],
            "01a1f25d-2b64-7051-8e70-ed3ecd6a42a7",
        )

    def test_invalid_missing_or_duplicate_part_ids_are_rejected(self):
        cases = (
            ([], "missing part IDs"),
            ([""], "empty part ID"),
            (["01a1f25d-2b64-7051-8e70-ed3ecd6a42a7", "01a1f25d-2b64-7051-8e70-ed3ecd6a42a7"], "duplicate part IDs"),
        )
        for part_ids, label in cases:
            with self.subTest(label=label):
                inputs = list(parser_inputs())
                inputs[0]["messages"][0]["content_parts"] = [
                    {"type": "text", "text": "Synthetic one."},
                    {"type": "text", "text": "Synthetic two."},
                ]
                id_plan = dict(inputs[4])
                id_plan["content_part_ids"] = [part_ids, id_plan["content_part_ids"][1]]
                inputs[4] = id_plan
                with self.assertRaises(ImportFormatError) as raised:
                    self.parse(inputs)
                self.assertEqual(raised.exception.code, "INVALID_CONTENT_PART")

    def test_invalid_context_and_source_references_are_rejected(self):
        cases = (
            ("context", "INVALID_MESSAGE_RECORD"),
            ("message_source_id", "INVALID_SOURCE_MESSAGE_ID"),
            ("part_reference", "INVALID_CONTENT_PART"),
        )
        for mutation, expected_code in cases:
            with self.subTest(mutation=mutation):
                inputs = list(parser_inputs())
                if mutation == "context":
                    context = dict(inputs[1])
                    context.pop("user_id")
                    inputs[1] = context
                elif mutation == "message_source_id":
                    inputs[0]["messages"][0]["source_message_id"] = ""
                else:
                    inputs[0]["messages"][0]["content_parts"] = [
                        {"type": "image", "reference": 42},
                    ]
                with self.assertRaises(ImportFormatError) as raised:
                    self.parse(inputs)
                self.assertEqual(raised.exception.code, expected_code)

    def test_duplicate_source_message_ids_within_import_are_rejected(self):
        inputs = list(parser_inputs())
        first_source_id = inputs[0]["messages"][0]["source_message_id"]
        inputs[0]["messages"][1]["source_message_id"] = first_source_id

        with self.assertRaises(ImportFormatError) as raised:
            self.parse(inputs)

        self.assertEqual(raised.exception.code, "DUPLICATE_SOURCE_MESSAGE_ID")


if __name__ == "__main__":
    unittest.main()
