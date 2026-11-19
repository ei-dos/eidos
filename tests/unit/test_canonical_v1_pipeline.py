from __future__ import annotations

import json
import unittest
from pathlib import Path

from eidos.worker.synthetic_pipeline import SyntheticReplayCache, process_synthetic_fixture

ROOT = Path(__file__).resolve().parents[2]
FIXTURE_PATH = ROOT / "evals/fixtures/vertical-slice-synthetic-v1.json"


def fixture_and_source():
    fixture = json.loads(FIXTURE_PATH.read_text(encoding="utf-8"))
    source_bytes = (FIXTURE_PATH.parent / fixture["source_file"]).read_bytes()
    fixture["source_data"] = json.loads(source_bytes)
    return fixture, source_bytes


class CanonicalV1PipelineTests(unittest.TestCase):
    def test_pipeline_matches_golden_records(self):
        fixture, source_bytes = fixture_and_source()
        expected = fixture.pop("expected_records")
        self.assertEqual(process_synthetic_fixture(fixture, source_bytes), expected)

    def test_replay_is_stable_and_changed_input_is_rejected(self):
        fixture, source_bytes = fixture_and_source()
        cache = SyntheticReplayCache()
        first = cache.execute(fixture, source_bytes)
        self.assertEqual(cache.execute(fixture, source_bytes), first)
        changed = dict(fixture)
        changed["import_context"] = dict(fixture["import_context"], consent_version="synthetic-consent-v2")
        with self.assertRaisesRegex(ValueError, "IDEMPOTENCY_KEY_REUSED_WITH_DIFFERENT_INPUT"):
            cache.execute(changed, source_bytes)

    def test_unverified_consent_is_blocked_before_import(self):
        fixture, source_bytes = fixture_and_source()
        fixture["import_context"] = dict(fixture["import_context"], consent_status="revoked")
        with self.assertRaisesRegex(ValueError, "CONSENT_SCOPE_NOT_VERIFIED"):
            process_synthetic_fixture(fixture, source_bytes)


if __name__ == "__main__":
    unittest.main()
