"""Minimal synthetic checks for content-free telemetry count summaries."""

from __future__ import annotations

import copy
import hashlib
import unittest

from eidos.retrieval.v06_candidate_telemetry import (
    build_postgres_lexical_candidate_telemetry_event,
)
from eidos.retrieval.v06_candidate_telemetry_summary import (
    TelemetrySummaryError,
    summarize_lexical_telemetry_reports,
)


def _event(outcome: str, suffix: str) -> dict[str, object]:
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
        "query_ref_id": f"synthetic-query-{suffix}",
        "query_sha256": hashlib.sha256(suffix.encode()).hexdigest(),
        "requires_source_time": False,
        "schema_version": "eidos.v06.postgres-lexical-candidate.v1",
        "source_release_ref_id": "synthetic-release-ref",
        "run_identity_sha256": hashlib.sha256(f"run-{suffix}".encode()).hexdigest(),
    }
    is_hit = outcome == "HIT"
    envelope = {
        "schema_version": "eidos.v06.postgres-lexical-candidate.v1",
        "status": "candidate_evidence" if is_hit else "abstained",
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
        "candidates": [{"synthetic": True}] if is_hit else [],
        "abstention_reason": None if is_hit else "NO_LEXICAL_HIT",
    }
    return build_postgres_lexical_candidate_telemetry_event({
        "adapter_envelope": envelope,
        "retrieval_duration_ms": 2,
    })


def _report(events: list[dict[str, object]]) -> dict[str, object]:
    lookups = []
    for index, event in enumerate(events):
        outcome = event["retrieval_outcome"]
        lookups.append({
            "query_ref_id": f"synthetic-ref-{index}",
            "query_sha256": hashlib.sha256(f"q{index}".encode()).hexdigest(),
            "lookup_kind": (
                "FIXED_SYNTHETIC_LEXICAL_HIT" if outcome == "HIT"
                else "EXISTING_SYNTHETIC_NO_MATCH_CONTROL"
            ),
            "retrieval_outcome": outcome,
            "abstention_reason": event["abstention_reason"],
            "candidate_count": 1 if outcome == "HIT" else 0,
            "measured_lookup_elapsed_ns": 1000 + index,
            "duration_origin": "MEASURED_AROUND_CANONICAL_STORAGE_LEXICAL_LOOKUP_CALL",
            "telemetry_duration_ms": event["retrieval_duration_ms"],
            "telemetry_duration_status": "CALLER_SUPPLIED_NOT_INDEPENDENTLY_VERIFIED",
            "telemetry_sha256": event["telemetry_sha256"],
            "telemetry_event": event,
        })
    first_event = events[0] if events else None
    return {
        "schema_version": "eidos.v06.m7.postgres-lexical-telemetry-diagnostic.v1",
        "diagnostic_scope": "LOCAL_ENGINEERING_DIAGNOSTIC_ONLY",
        "formal_status": "PREPARATION_ONLY",
        "evaluation_status": "NOT_EVALUATED",
        "m6_pinned_measurement_dependency": "UNVERIFIED",
        "m7_status": "PLAN",
        "answer_generation_latency_status": "NOT_MEASURED",
        "resource_cost_status": "NOT_MEASURED",
        "environment": {},
        "identities": {
            "corpus_manifest_sha256": first_event["corpus_manifest_sha256"] if first_event else "2" * 64,
            "source_time_status": "unknown",
            "index_ref_id": "synthetic-index-ref",
            "index_identity_id": "v06si_" + "5" * 64,
            "index_manifest_sha256": "6" * 64,
            "index_config_ref_id": "exact-source-span-no-normalization-v1",
            "index_config_sha256": "4" * 64,
            "query_config_ref_id": "postgres-simple-fts-no-rank-v1",
            "query_config_sha256": "1" * 64,
            "query_refs": [lookup["query_ref_id"] for lookup in lookups],
            "query_sha256s": [lookup["query_sha256"] for lookup in lookups],
            "run_identity_sha256s": [event["run_identity_sha256"] for event in events],
        },
        "outcome_counts": {
            "lookup_calls": len(events),
            "hits": sum(event["retrieval_outcome"] == "HIT" for event in events),
            "abstentions": sum(event["retrieval_outcome"] == "ABSTENTION" for event in events),
        },
        "lookups": lookups,
        "limitations": [],
    }


class CandidateTelemetrySummaryTests(unittest.TestCase):
    def test_summary_counts_outcomes_and_never_reports_performance(self) -> None:
        report = _report([_event("HIT", "one"), _event("ABSTENTION", "two")])

        summary = summarize_lexical_telemetry_reports([report])

        self.assertEqual(summary["unique_event_sample_size"], 2)
        self.assertEqual(summary["outcome_counts"], {"HIT": 1, "ABSTENTION": 1})
        self.assertEqual(summary["abstention_reason_counts"], {"NO_LEXICAL_HIT": 1})
        self.assertEqual(summary["duration_values_used"], 0)
        self.assertEqual(summary["p50_status"], "NOT_MEASURED")
        self.assertEqual(summary["p95_status"], "NOT_MEASURED")
        self.assertEqual(summary["resource_cost_status"], "NOT_MEASURED")
        self.assertEqual(summary["evaluation_status"], "NOT_EVALUATED")
        self.assertNotIn("retrieval_duration_ms", summary)
        self.assertNotIn("measured_lookup_elapsed_ns", summary)

    def test_repeated_report_does_not_double_count_identical_events(self) -> None:
        report = _report([_event("HIT", "one"), _event("ABSTENTION", "two")])

        summary = summarize_lexical_telemetry_reports([report, copy.deepcopy(report)])

        self.assertEqual(summary["source_report_count"], 2)
        self.assertEqual(summary["unique_event_sample_size"], 2)
        self.assertEqual(summary["duplicate_event_count"], 2)
        self.assertEqual(summary["outcome_counts"], {"HIT": 1, "ABSTENTION": 1})

    def test_event_run_corpus_and_index_identities_match_report(self) -> None:
        identity_fields = (
            "corpus_manifest_sha256",
            "index_identity_id",
            "index_manifest_sha256",
            "index_config_sha256",
        )
        for field in identity_fields:
            with self.subTest(field=field):
                report = _report([_event("HIT", field)])
                report["identities"][field] = "mismatched-report-identity"

                with self.assertRaisesRegex(
                    TelemetrySummaryError, "REPORT_IDENTITY_MISMATCH"
                ):
                    summarize_lexical_telemetry_reports([report])

        report = _report([_event("HIT", "run-identity")])
        report["identities"]["run_identity_sha256s"][0] = "0" * 64
        with self.assertRaisesRegex(TelemetrySummaryError, "REPORT_IDENTITY_MISMATCH"):
            summarize_lexical_telemetry_reports([report])

    def test_lookup_query_refs_and_digests_match_report_arrays_in_order(self) -> None:
        for identity_field in ("query_refs", "query_sha256s"):
            with self.subTest(identity_field=identity_field):
                report = _report([_event("HIT", "one"), _event("ABSTENTION", "two")])
                report["identities"][identity_field].reverse()

                with self.assertRaisesRegex(
                    TelemetrySummaryError, "REPORT_IDENTITY_MISMATCH"
                ):
                    summarize_lexical_telemetry_reports([report])

    def test_summary_is_order_independent_and_reproducible(self) -> None:
        first = _report([_event("HIT", "one")])
        second = _report([_event("ABSTENTION", "two")])

        self.assertEqual(
            summarize_lexical_telemetry_reports([first, second]),
            summarize_lexical_telemetry_reports([second, first]),
        )

    def test_non_prep_or_content_extended_reports_are_rejected(self) -> None:
        report = _report([_event("HIT", "one")])
        changed_status = copy.deepcopy(report)
        changed_status["evaluation_status"] = "EVALUATED"
        with self.assertRaisesRegex(TelemetrySummaryError, "REPORT_SCOPE_INVALID"):
            summarize_lexical_telemetry_reports([changed_status])

        changed_event = copy.deepcopy(report)
        changed_event["lookups"][0]["telemetry_event"]["query"] = "forbidden"
        with self.assertRaisesRegex(TelemetrySummaryError, "REPORT_TELEMETRY_EVENT_INVALID"):
            summarize_lexical_telemetry_reports([changed_event])


if __name__ == "__main__":
    unittest.main()
