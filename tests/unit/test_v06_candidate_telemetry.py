"""Narrow checks for the content-free v0.6 M7 telemetry preparation contract."""

from __future__ import annotations

import copy
import hashlib
import unittest

from eidos.retrieval.v06_candidate_telemetry import (
    CandidateTelemetryError,
    build_candidate_telemetry_event,
    build_postgres_lexical_candidate_telemetry_event,
    canonical_candidate_telemetry_json,
    canonical_postgres_lexical_candidate_telemetry_json,
    validate_candidate_telemetry_event,
    validate_postgres_lexical_candidate_telemetry_event,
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


class PostgresLexicalCandidateTelemetryTests(unittest.TestCase):
    @staticmethod
    def _envelope(status: str = "candidate_evidence") -> dict[str, object]:
        identity = {
            "query_config_ref_id": "postgres-simple-fts-no-rank-v1",
            "query_config_sha256": "1" * 64,
            "corpus_manifest_sha256": "2" * 64,
            "index_config_ref_id": "exact-source-span-no-normalization-v1",
            "filter_sha256": "3" * 64,
            "index_config_sha256": "4" * 64,
            "index_identity_id": "v06si_" + "5" * 64,
            "index_manifest_sha256": "6" * 64,
            "index_ref_id": "synthetic-index-ref",
            "lineage_manifest_sha256": "7" * 64,
            "query_ref_id": "fixed-smoke-ref-v1",
            "query_sha256": "8" * 64,
            "requires_source_time": False,
            "schema_version": "eidos.v06.postgres-lexical-candidate.v1",
            "source_release_ref_id": "synthetic-release-ref",
            "run_identity_sha256": "9" * 64,
        }
        candidate = {
            "source_record_id": "synthetic-source-id",
            "message_id": "synthetic-message-id",
            "content_part_id": "synthetic-part-id",
            "exact_text": "raw source text must not propagate",
        }
        is_hit = status == "candidate_evidence"
        return {
            "schema_version": "eidos.v06.postgres-lexical-candidate.v1",
            "status": status,
            "candidate_status": "synthetic_conditional",
            "lookup_scope": "LOCAL_SYNTHETIC_POSTGRES_BASELINE",
            "evaluation_status": "NOT_EVALUATED",
            "semantic_support": "NOT_EVALUATED",
            "final_answer_produced": False,
            "index_provenance_status": "NOT_VERIFIED_BY_ADAPTER",
            "identity": identity,
            "source_release_ref_id": "synthetic-release-ref",
            "corpus_manifest_sha256": identity["corpus_manifest_sha256"],
            "lineage_manifest_sha256": identity["lineage_manifest_sha256"],
            "index_manifest_sha256": identity["index_manifest_sha256"],
            "index_preparation_status": "PREPARATION_ONLY",
            "runnable": False,
            "candidates": [candidate] if is_hit else [],
            "abstention_reason": None if is_hit else "NO_LEXICAL_HIT",
        }

    def test_lexical_hit_event_keeps_only_content_free_identities_and_counts(self) -> None:
        envelope = self._envelope()
        event = build_postgres_lexical_candidate_telemetry_event({
            "adapter_envelope": envelope,
            "retrieval_duration_ms": 2,
        })
        serialized = canonical_postgres_lexical_candidate_telemetry_json(event)
        self.assertEqual(event["schema_version"], "eidos.v06.candidate-telemetry.v2")
        self.assertEqual(event["telemetry_scope"], "LOCAL_SYNTHETIC_POSTGRES_LEXICAL_CANDIDATE_PATH")
        self.assertEqual(event["retrieval_outcome"], "HIT")
        self.assertEqual(event["retrieval_duration_status"], "CALLER_SUPPLIED_NOT_INDEPENDENTLY_VERIFIED")
        self.assertEqual(event["m7_status"], "PLAN")
        self.assertEqual(event["m6_pinned_measurement_dependency"], "UNVERIFIED")
        for forbidden in (
            "raw source text must not propagate", "synthetic-source-id",
            "synthetic-message-id", "8" * 64,
        ):
            self.assertNotIn(forbidden, serialized)
        validate_postgres_lexical_candidate_telemetry_event(event)

    def test_lexical_abstention_is_reproducible_and_duration_is_caller_supplied(self) -> None:
        payload = {
            "adapter_envelope": self._envelope("abstained"),
            "retrieval_duration_ms": 0,
        }
        first = build_postgres_lexical_candidate_telemetry_event(payload)
        second = build_postgres_lexical_candidate_telemetry_event(payload)
        self.assertEqual(first, second)
        self.assertEqual(first["retrieval_outcome"], "ABSTENTION")
        self.assertEqual(first["abstention_reason"], "NO_LEXICAL_HIT")
        self.assertEqual(first["evaluation_status"], "NOT_EVALUATED")

    def test_lexical_telemetry_rejects_unknown_or_content_fields(self) -> None:
        payload = {
            "adapter_envelope": self._envelope(),
            "retrieval_duration_ms": 1,
            "query": "must not be accepted",
        }
        with self.assertRaisesRegex(CandidateTelemetryError, "LEXICAL_TELEMETRY_INPUT_FIELDS_INVALID"):
            build_postgres_lexical_candidate_telemetry_event(payload)
        event = build_postgres_lexical_candidate_telemetry_event({
            "adapter_envelope": self._envelope(),
            "retrieval_duration_ms": 1,
        })
        changed = dict(event, query="forbidden")
        with self.assertRaisesRegex(CandidateTelemetryError, "TELEMETRY_EVENT_FIELDS_INVALID"):
            validate_postgres_lexical_candidate_telemetry_event(changed)


if __name__ == "__main__":
    unittest.main()
