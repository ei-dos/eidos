"""Narrow checks for the content-free v0.6 M7 telemetry preparation contract."""

from __future__ import annotations

import copy
import hashlib
import unittest

from eidos.retrieval.v06_candidate_telemetry import (
    CandidateTelemetryError,
    build_candidate_telemetry_event,
    canonical_candidate_telemetry_json,
    validate_candidate_telemetry_event,
)
from scripts.v06.build_grounded_answer_preview_data import build_preview_data


_RUN_IDENTITY = hashlib.sha256(b"synthetic-test-run-identity").hexdigest()


def _payload(adapter_envelope: dict[str, object]) -> dict[str, object]:
    data = build_preview_data()
    return {
        "adapter_envelope": adapter_envelope,
        "run_identity_sha256": _RUN_IDENTITY,
        "corpus_manifest_sha256": data["index_origin"]["corpus_manifest_sha256"],
        "index_identity_id": data["index_origin"]["index_identity_id"],
        "index_manifest_sha256": data["index_origin"]["manifest_sha256"],
        "index_config_sha256": data["index_origin"]["index_config_sha256"],
        # Fixed test input only; not a measured runtime or performance result.
        "retrieval_duration_ms": 17,
    }


class CandidateTelemetryTests(unittest.TestCase):
    def test_exact_candidate_emits_only_content_free_allowlisted_fields(self) -> None:
        data = build_preview_data()
        event = build_candidate_telemetry_event(_payload(data["candidate_envelope"]))
        serialized = canonical_candidate_telemetry_json(event)
        candidate = data["candidate_envelope"]["candidates"][0]

        self.assertEqual(event["retrieval_outcome"], "HIT")
        self.assertIsNone(event["abstention_reason"])
        self.assertEqual(event["run_identity_sha256"], _RUN_IDENTITY)
        self.assertEqual(event["corpus_manifest_sha256"], data["index_origin"]["corpus_manifest_sha256"])
        self.assertEqual(event["index_identity_id"], data["index_origin"]["index_identity_id"])
        self.assertEqual(event["index_manifest_sha256"], data["index_origin"]["manifest_sha256"])
        self.assertEqual(event["index_config_sha256"], data["index_origin"]["index_config_sha256"])
        self.assertEqual(event["retrieval_duration_ms"], 17)
        self.assertEqual(event["retrieval_duration_status"], "CALLER_SUPPLIED_NOT_INDEPENDENTLY_VERIFIED")
        self.assertEqual(event["answer_generation_latency_status"], "NOT_MEASURED")
        self.assertEqual(event["resource_cost_status"], "NOT_MEASURED")
        self.assertEqual(event["evaluation_status"], "NOT_EVALUATED")
        self.assertEqual(event["m7_status"], "PLAN")
        self.assertEqual(event["m6_pinned_measurement_dependency"], "UNVERIFIED")
        self.assertNotIn("exact_term_sha256", event)
        self.assertNotIn("p50", event)
        self.assertNotIn("p95", event)
        for forbidden_value in (
            candidate["exact_text"], candidate["source_record_id"],
            candidate["message_id"], candidate["content_part_id"],
        ):
            self.assertNotIn(forbidden_value, serialized)
        self.assertEqual(set(event), {
            "schema_version", "telemetry_scope", "run_identity_sha256",
            "corpus_manifest_sha256", "index_identity_id", "index_manifest_sha256",
            "index_config_sha256", "retrieval_duration_ms", "retrieval_duration_status", "retrieval_outcome",
            "abstention_reason", "answer_generation_latency_status", "resource_cost_status",
            "evaluation_status", "m7_status", "m6_pinned_measurement_dependency", "telemetry_sha256",
        })

    def test_adapter_abstention_is_content_free_and_reproducible(self) -> None:
        data = build_preview_data()
        payload = _payload(data["miss_envelope"])
        first = build_candidate_telemetry_event(payload)
        second = build_candidate_telemetry_event(payload)

        self.assertEqual(first, second)
        self.assertEqual(canonical_candidate_telemetry_json(first), canonical_candidate_telemetry_json(second))
        self.assertEqual(first["retrieval_outcome"], "ABSTENTION")
        self.assertEqual(first["abstention_reason"], "NO_EXACT_HIT")
        self.assertEqual(first["evaluation_status"], "NOT_EVALUATED")
        self.assertEqual(first["m7_status"], "PLAN")
        validate_candidate_telemetry_event(first)

    def test_forbidden_content_and_unknown_fields_fail_closed(self) -> None:
        data = build_preview_data()
        payload = _payload(data["candidate_envelope"])
        for field in ("query", "source_text", "source_locator", "source_record_id", "tenant_id", "secret"):
            with self.subTest(field=field):
                changed = dict(payload)
                changed[field] = "forbidden-test-value"
                with self.assertRaisesRegex(CandidateTelemetryError, "TELEMETRY_INPUT_FIELDS_INVALID"):
                    build_candidate_telemetry_event(changed)

        changed_adapter = dict(payload)
        changed_adapter["adapter_envelope"] = dict(payload["adapter_envelope"], query="forbidden-test-value")
        with self.assertRaisesRegex(CandidateTelemetryError, "TELEMETRY_ADAPTER_FIELDS_INVALID"):
            build_candidate_telemetry_event(changed_adapter)

        event = build_candidate_telemetry_event(payload)
        changed_event = copy.deepcopy(event)
        changed_event["source_locator"] = "forbidden-test-value"
        with self.assertRaisesRegex(CandidateTelemetryError, "TELEMETRY_EVENT_FIELDS_INVALID"):
            validate_candidate_telemetry_event(changed_event)

    def test_duration_and_identity_inputs_are_validated_without_echo(self) -> None:
        data = build_preview_data()
        payload = _payload(data["candidate_envelope"])
        payload["retrieval_duration_ms"] = True
        with self.assertRaisesRegex(CandidateTelemetryError, "RETRIEVAL_DURATION_INVALID"):
            build_candidate_telemetry_event(payload)

        payload = _payload(data["candidate_envelope"])
        payload["run_identity_sha256"] = "not-a-digest-secret"
        with self.assertRaisesRegex(CandidateTelemetryError, "RUN_IDENTITY_INVALID") as raised:
            build_candidate_telemetry_event(payload)
        self.assertNotIn("not-a-digest-secret", str(raised.exception))

    def test_reproducible_digest_changes_when_duration_input_changes(self) -> None:
        data = build_preview_data()
        payload = _payload(data["candidate_envelope"])
        first = build_candidate_telemetry_event(payload)
        changed = dict(payload, retrieval_duration_ms=18)
        second = build_candidate_telemetry_event(changed)
        self.assertNotEqual(first["telemetry_sha256"], second["telemetry_sha256"])


if __name__ == "__main__":
    unittest.main()
