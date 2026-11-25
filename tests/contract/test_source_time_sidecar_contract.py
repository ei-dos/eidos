from __future__ import annotations

import json
import unittest
from pathlib import Path

from jsonschema import Draft202012Validator, FormatChecker, ValidationError


ROOT = Path(__file__).resolve().parents[2]
SCHEMA_PATH = ROOT / "contracts/schemas/source-time-sidecar-v1.schema.json"


def valid_sidecar(status: str) -> dict:
    record = {
        "contract_version": "1",
        "user_id": "synthetic-sidecar-user",
        "source_import_id": "0196f456-789a-7123-8123-456789abc001",
        "message_id": "0196f456-789a-7123-8123-456789abc002",
        "adapter_version": "synthetic-adapter-v1",
        "source_field_path": ["metadata", "timestamp"],
        "raw_timestamp": "2030-06-01T12:34:56.1200+09:00",
        "status": status,
        "timezone_present": True,
        "fractional_precision": 4,
        "parsed_instant": None,
        "semantics_evidence_ref": None,
    }
    if status in {"missing", "unknown"}:
        record.update(
            raw_timestamp=None,
            timezone_present=None,
            fractional_precision=None,
        )
    elif status == "unparsed":
        record.update(timezone_present=None, fractional_precision=None)
    return record


class SourceTimeSidecarContractTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.schema = json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))
        Draft202012Validator.check_schema(cls.schema)
        cls.validator = Draft202012Validator(
            cls.schema, format_checker=FormatChecker()
        )

    def test_all_statuses_keep_parsed_instant_unknown(self):
        for status in ("present", "missing", "unknown", "unparsed"):
            with self.subTest(status=status):
                record = valid_sidecar(status)
                self.validator.validate(record)
                self.assertIsNone(record["parsed_instant"])

    def test_parsed_instant_requires_timezone_and_semantics_reference(self):
        record = valid_sidecar("present")
        record["parsed_instant"] = "2030-06-01T03:34:56.1200Z"
        with self.assertRaises(ValidationError):
            self.validator.validate(record)

        record["timezone_present"] = True
        record["semantics_evidence_ref"] = "source-doc://synthetic-approved-semantics"
        self.validator.validate(record)

        record["timezone_present"] = False
        with self.assertRaises(ValidationError):
            self.validator.validate(record)

    def test_raw_timestamp_limit_rejects_without_truncation(self):
        record = valid_sidecar("unparsed")
        record["raw_timestamp"] = "x" * 513
        with self.assertRaises(ValidationError):
            self.validator.validate(record)


if __name__ == "__main__":
    unittest.main()
