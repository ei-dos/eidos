from __future__ import annotations

import json
import unittest
from pathlib import Path

from eidos.ingestion.synthetic import (
    parse_synthetic_input,
    parse_synthetic_input_with_source_time,
)


ROOT = Path(__file__).resolve().parents[2]
FIXTURE_PATH = ROOT / "evals/fixtures/vertical-slice-synthetic-v1.json"


def fixture_inputs():
    fixture = json.loads(FIXTURE_PATH.read_text(encoding="utf-8"))
    source_bytes = (FIXTURE_PATH.parent / fixture["source_file"]).read_bytes()
    source = json.loads(source_bytes)
    return fixture, source, source_bytes


class IngestionSourceTimeTests(unittest.TestCase):
    def test_caller_selected_source_time_uses_separate_message_sidecar(self):
        fixture, source, source_bytes = fixture_inputs()
        template = source["messages"][0]
        timestamp_values = (
            {"timestamp": "2024-06-01T12:34:56.1200+09:00"},
            {"timestamp": None},
            {},
            {"timestamp": "synthetic unparsed timestamp"},
        )
        synthetic_messages = []
        message_ids = []
        content_part_ids = []
        for index, metadata in enumerate(timestamp_values):
            message = dict(template)
            message["sequence"] = index
            message["source_message_id"] = f"synthetic-source-message-{index}"
            message["content_parts"] = [{"type": "text", "text": f"synthetic item {index}"}]
            message["metadata"] = metadata
            synthetic_messages.append(message)
            message_ids.append(f"01a1f25d-2b64-7000-8000-0000000000{index:02d}")
            content_part_ids.append([f"01a1f25d-2b64-7000-8000-0000000001{index:02d}"])

        source["messages"] = synthetic_messages
        id_plan = dict(fixture["synthetic_id_plan"])
        id_plan["message_ids"] = message_ids
        id_plan["content_part_ids"] = content_part_ids
        canonical_import, canonical_messages = parse_synthetic_input(
            source,
            fixture["import_context"],
            source_bytes,
            fixture["parser"],
            id_plan,
        )
        imported, messages, sidecar = parse_synthetic_input_with_source_time(
            source,
            fixture["import_context"],
            source_bytes,
            fixture["parser"],
            id_plan,
            source_time_field_path=("metadata", "timestamp"),
            source_time_adapter_version="synthetic-adapter-v1",
        )

        source_times = [sidecar[message["message_id"]] for message in messages]
        self.assertEqual([item["status"] for item in source_times], ["present", "unknown", "missing", "unparsed"])
        self.assertEqual(source_times[0]["source_field_path"], ["metadata", "timestamp"])
        self.assertEqual(source_times[0]["adapter_version"], "synthetic-adapter-v1")
        self.assertEqual(source_times[0]["source_value"], "2024-06-01T12:34:56.1200+09:00")
        self.assertIs(source_times[0]["timezone_present"], True)
        self.assertEqual(source_times[0]["fractional_precision"], 4)
        self.assertIsNone(source_times[0]["parsed_instant"])
        self.assertIsNone(source_times[1]["source_value"])
        self.assertIsNone(source_times[2]["source_value"])
        self.assertEqual(source_times[3]["source_value"], "synthetic unparsed timestamp")
        self.assertEqual(imported, canonical_import)
        self.assertEqual(messages, canonical_messages)
        for message, raw_message in zip(messages, synthetic_messages, strict=True):
            self.assertEqual(message["event_time"], raw_message["event_time"])
            self.assertEqual(
                set(message["provenance"]), {"source_locator", "record_index"}
            )


if __name__ == "__main__":
    unittest.main()
