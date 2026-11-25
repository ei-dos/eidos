from __future__ import annotations

import json
from pathlib import Path
import unittest

from jsonschema import Draft202012Validator

from eidos.observations.evidence import validate_evidence_span
from eidos.quality.harness import FAIL, NOT_COVERED, PASS, _check_evidence, evaluate_fixture

ROOT = Path(__file__).resolve().parents[2]
FIXTURE_PATH = ROOT / "evals/fixtures/vertical-slice-synthetic-v1.json"
SCHEMA_PATH = ROOT / "contracts/schemas/eidos-contracts-v1.schema.json"


def load_fixture() -> tuple[dict, list[dict]]:
    fixture = json.loads(FIXTURE_PATH.read_text(encoding="utf-8"))
    messages = fixture["expected_records"]["messages"]
    return fixture, messages


class QualityHarnessTests(unittest.TestCase):
    def test_approved_golden_fixture_reports_contract_checks(self) -> None:
        report = evaluate_fixture(FIXTURE_PATH)
        statuses = {item.name: item.status for item in report.checks}
        self.assertEqual(report.contract_version, "1")
        self.assertEqual(statuses["pipeline_execution"], PASS)
        self.assertEqual(statuses["canonical_schema"], PASS)
        self.assertEqual(statuses["golden_records"], PASS)
        self.assertEqual(statuses["evidence_exactness"], PASS)
        self.assertEqual(statuses["role_attribution"], PASS)
        self.assertEqual(statuses["replay_idempotency"], PASS)
        self.assertEqual(statuses["failure_behavior"], PASS)
        self.assertEqual(statuses["retry_state_behavior"], NOT_COVERED)
        self.assertEqual(statuses["ownership_isolation"], NOT_COVERED)
        self.assertEqual(statuses["import_deduplication"], NOT_COVERED)
        self.assertEqual(statuses["log_redaction"], PASS)
        self.assertTrue(report.passed)

    def test_mislocated_evidence_is_rejected(self) -> None:
        fixture, messages = load_fixture()
        records = fixture["expected_records"]
        candidate = records["observation_candidates"][0]
        span = dict(records["evidence_spans"][0], start_offset=1, end_offset=8)
        result = validate_evidence_span(span, candidate, messages)
        self.assertEqual(result["validation_status"], "invalid")
        altered = dict(records, evidence_spans=[span, *records["evidence_spans"][1:]])
        self.assertEqual(_check_evidence(altered, records).status, FAIL)

    def test_non_user_role_cannot_validate_as_direct_evidence(self) -> None:
        fixture, messages = load_fixture()
        records = fixture["expected_records"]
        candidate = records["observation_candidates"][0]
        span = dict(records["evidence_spans"][0])
        assistant = dict(messages[1])
        assistant["content_parts"] = [dict(messages[0]["content_parts"][0])]
        span["message_id"] = assistant["message_id"]
        span["user_id"] = assistant["user_id"]
        span["source_import_id"] = assistant["source_import_id"]
        for role in ("assistant", "tool", "system", "developer"):
            non_user = dict(assistant, role=role)
            self.assertEqual(validate_evidence_span(span, candidate, [*messages, non_user])["validation_status"], "invalid")

    def test_uncertain_event_time_remains_typed_and_valid(self) -> None:
        fixture, _ = load_fixture()
        message = dict(fixture["expected_records"]["messages"][0])
        message["event_time"] = {"kind": "unknown", "start": None, "end": None, "precision": "unknown", "source_expression": "sometime after the walk"}
        schema = json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))
        Draft202012Validator(schema).validate(message)
        self.assertEqual(message["event_time"]["kind"], "unknown")
        self.assertEqual(message["event_time"]["source_expression"], "sometime after the walk")

    def test_import_request_idempotency_is_outside_in_memory_harness(self) -> None:
        report = evaluate_fixture(FIXTURE_PATH)
        result = next(item for item in report.checks if item.name == "import_request_idempotency")
        self.assertEqual(result.status, NOT_COVERED)
        self.assertIn("approved same-key and new-upload-intent behavior", result.detail)


if __name__ == "__main__":
    unittest.main()
