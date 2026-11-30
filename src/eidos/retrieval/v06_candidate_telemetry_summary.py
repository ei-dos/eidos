"""Pure outcome counts over content-free local synthetic telemetry reports."""

from __future__ import annotations

from collections import Counter
from collections.abc import Mapping, Sequence
import hashlib
import json
from typing import Any

from eidos.retrieval.v06_candidate_telemetry import (
    CandidateTelemetryError,
    validate_postgres_lexical_candidate_telemetry_event,
)


REPORT_SCHEMA_VERSION = "eidos.v06.m7.postgres-lexical-telemetry-diagnostic.v1"
SUMMARY_SCHEMA_VERSION = "eidos.v06.m7.content-free-count-summary.v1"


class TelemetrySummaryError(ValueError):
    """Content-free failure for an unsupported or malformed report."""

    def __init__(self, code: str) -> None:
        self.code = code
        super().__init__(code)


def summarize_lexical_telemetry_reports(
    reports: Sequence[Mapping[str, Any]],
) -> dict[str, Any]:
    """Count distinct outcomes; never calculate or emit timing statistics."""
    if not isinstance(reports, Sequence) or isinstance(reports, (str, bytes, bytearray)):
        raise TelemetrySummaryError("REPORT_SEQUENCE_REQUIRED")

    unique_events: dict[str, tuple[str, str | None]] = {}
    event_count = 0
    for report in reports:
        lookups = _validated_report_lookups(report)
        report_outcomes: Counter[str] = Counter()
        for lookup in lookups:
            event = lookup["telemetry_event"]
            digest = event["telemetry_sha256"]
            outcome = event["retrieval_outcome"]
            reason = event["abstention_reason"]
            report_outcomes[outcome] += 1
            event_count += 1
            value = (outcome, reason)
            if digest in unique_events and unique_events[digest] != value:
                raise TelemetrySummaryError("DUPLICATE_EVENT_DIGEST_CONFLICT")
            unique_events[digest] = value
        reported_counts = report["outcome_counts"]
        if reported_counts != {
            "lookup_calls": len(lookups),
            "hits": report_outcomes.get("HIT", 0),
            "abstentions": report_outcomes.get("ABSTENTION", 0),
        }:
            raise TelemetrySummaryError("REPORT_OUTCOME_COUNTS_INVALID")

    outcomes = Counter(outcome for outcome, _ in unique_events.values())
    reasons = Counter(
        reason for outcome, reason in unique_events.values()
        if outcome == "ABSTENTION" and reason is not None
    )
    summary: dict[str, Any] = {
        "schema_version": SUMMARY_SCHEMA_VERSION,
        "summary_scope": "LOCAL_SYNTHETIC_CONTENT_FREE_COUNTS",
        "formal_status": "PREPARATION_ONLY",
        "evaluation_status": "NOT_EVALUATED",
        "m6_pinned_measurement_dependency": "UNVERIFIED",
        "m7_status": "PLAN",
        "source_report_count": len(reports),
        "unique_event_sample_size": len(unique_events),
        "duplicate_event_count": event_count - len(unique_events),
        "outcome_counts": {
            "HIT": outcomes.get("HIT", 0),
            "ABSTENTION": outcomes.get("ABSTENTION", 0),
        },
        "abstention_reason_counts": dict(sorted(reasons.items())),
        "duration_values_used": 0,
        "p50_status": "NOT_MEASURED",
        "p95_status": "NOT_MEASURED",
        "resource_cost_status": "NOT_MEASURED",
    }
    summary["summary_sha256"] = hashlib.sha256(_canonical_bytes(summary)).hexdigest()
    return summary


def _validated_report_lookups(report: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    if not isinstance(report, Mapping) or report.get("schema_version") != REPORT_SCHEMA_VERSION:
        raise TelemetrySummaryError("REPORT_SCHEMA_INVALID")
    if (
        report.get("diagnostic_scope") != "LOCAL_ENGINEERING_DIAGNOSTIC_ONLY"
        or report.get("formal_status") != "PREPARATION_ONLY"
        or report.get("evaluation_status") != "NOT_EVALUATED"
        or report.get("m6_pinned_measurement_dependency") != "UNVERIFIED"
        or report.get("m7_status") != "PLAN"
        or report.get("answer_generation_latency_status") != "NOT_MEASURED"
        or report.get("resource_cost_status") != "NOT_MEASURED"
    ):
        raise TelemetrySummaryError("REPORT_SCOPE_INVALID")
    lookups = report.get("lookups")
    counts = report.get("outcome_counts")
    if not isinstance(lookups, list) or not isinstance(counts, Mapping):
        raise TelemetrySummaryError("REPORT_SHAPE_INVALID")

    validated: list[Mapping[str, Any]] = []
    for lookup in lookups:
        if not isinstance(lookup, Mapping):
            raise TelemetrySummaryError("REPORT_LOOKUP_INVALID")
        if (
            lookup.get("duration_origin") != "MEASURED_AROUND_CANONICAL_STORAGE_LEXICAL_LOOKUP_CALL"
            or lookup.get("telemetry_duration_status") != "CALLER_SUPPLIED_NOT_INDEPENDENTLY_VERIFIED"
        ):
            raise TelemetrySummaryError("REPORT_DURATION_SCOPE_INVALID")
        event = lookup.get("telemetry_event")
        try:
            validate_postgres_lexical_candidate_telemetry_event(event)
        except CandidateTelemetryError:
            raise TelemetrySummaryError("REPORT_TELEMETRY_EVENT_INVALID") from None
        if (
            lookup.get("telemetry_sha256") != event.get("telemetry_sha256")
            or lookup.get("retrieval_outcome") != event.get("retrieval_outcome")
            or lookup.get("abstention_reason") != event.get("abstention_reason")
            or lookup.get("telemetry_duration_ms") != event.get("retrieval_duration_ms")
        ):
            raise TelemetrySummaryError("REPORT_EVENT_MISMATCH")
        validated.append(lookup)
    _validate_report_identity_alignment(report, validated)
    return validated


def _validate_report_identity_alignment(
    report: Mapping[str, Any],
    lookups: Sequence[Mapping[str, Any]],
) -> None:
    identities = report.get("identities")
    if not isinstance(identities, Mapping):
        raise TelemetrySummaryError("REPORT_IDENTITY_MISMATCH")

    event_identity_fields = (
        "corpus_manifest_sha256",
        "index_identity_id",
        "index_manifest_sha256",
        "index_config_sha256",
    )
    events = [lookup["telemetry_event"] for lookup in lookups]
    for event in events:
        if any(event[field] != identities.get(field) for field in event_identity_fields):
            raise TelemetrySummaryError("REPORT_IDENTITY_MISMATCH")

    expected_report_arrays = {
        "run_identity_sha256s": [event["run_identity_sha256"] for event in events],
        "query_refs": [lookup.get("query_ref_id") for lookup in lookups],
        "query_sha256s": [lookup.get("query_sha256") for lookup in lookups],
    }
    if any(
        not isinstance(identities.get(field), list)
        or identities[field] != expected_values
        for field, expected_values in expected_report_arrays.items()
    ):
        raise TelemetrySummaryError("REPORT_IDENTITY_MISMATCH")


def _canonical_bytes(value: object) -> bytes:
    return json.dumps(
        value, ensure_ascii=True, sort_keys=True, separators=(",", ":"), allow_nan=False
    ).encode("ascii")
