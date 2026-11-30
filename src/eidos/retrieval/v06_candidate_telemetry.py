"""Content-free telemetry contract for the local synthetic exact-term path.

This is schema/preparation work only. It does not persist or emit telemetry,
measure performance, run evaluation, or satisfy M7. Formal M7 remains Plan and
depends on pinned M6 measurements that are currently unverified.
"""

from __future__ import annotations

from collections.abc import Mapping
import hashlib
import json
import re
from typing import Any, Literal


TELEMETRY_SCHEMA_VERSION = "eidos.v06.candidate-telemetry.v1"
_SHA256 = re.compile(r"[0-9a-f]{64}\Z")
_INDEX_ID = re.compile(r"v06si_[0-9a-f]{64}\Z")
_INPUT_FIELDS = frozenset({
    "adapter_envelope",
    "run_identity_sha256",
    "corpus_manifest_sha256",
    "index_identity_id",
    "index_manifest_sha256",
    "index_config_sha256",
    "retrieval_duration_ms",
})
_CANDIDATE_ENVELOPE_FIELDS = frozenset({
    "schema_version", "status", "candidate_status", "lookup_scope",
    "evaluation_status", "index_provenance_status", "semantic_support",
    "final_answer_produced", "exact_term_sha256", "index_identity_id",
    "source_release_ref_id", "corpus_manifest_sha256",
    "lineage_manifest_sha256", "manifest_sha256", "candidates",
    "abstention_reason",
})
_ABSTENTION_ENVELOPE_FIELDS = frozenset({
    "schema_version", "status", "candidate_status", "lookup_scope",
    "evaluation_status", "index_provenance_status", "semantic_support",
    "final_answer_produced", "exact_term_sha256", "candidates",
    "abstention_reason",
})
_ABSTENTION_REASONS = frozenset({
    "NO_ACTIVE_INDEX", "NO_EXACT_HIT", "NO_USER_SOURCE_HIT", "SOURCE_BINDING_FAILED",
})
_EVENT_FIELDS = frozenset({
    "schema_version", "telemetry_scope", "run_identity_sha256",
    "corpus_manifest_sha256", "index_identity_id", "index_manifest_sha256",
    "index_config_sha256", "retrieval_duration_ms", "retrieval_outcome",
    "retrieval_duration_status", "abstention_reason", "answer_generation_latency_status",
    "resource_cost_status", "evaluation_status", "m7_status",
    "m6_pinned_measurement_dependency", "telemetry_sha256",
})

RetrievalOutcome = Literal["HIT", "ABSTENTION"]


class CandidateTelemetryError(ValueError):
    """Content-free validation error for a telemetry candidate record."""

    def __init__(self, code: str) -> None:
        self.code = code
        super().__init__(code)


def build_candidate_telemetry_event(payload: Mapping[str, Any]) -> dict[str, Any]:
    """Create a deterministic allowlisted event from a local adapter envelope.

    The caller supplies pinned run/index identities and retrieval duration.
    Adapter candidate details are inspected only to validate envelope scope and
    outcome; no query digest, candidate text, tenant, locator, or secret enters
    the returned event.
    """
    if not isinstance(payload, Mapping) or set(payload) != _INPUT_FIELDS:
        raise CandidateTelemetryError("TELEMETRY_INPUT_FIELDS_INVALID")

    adapter = payload["adapter_envelope"]
    if not isinstance(adapter, Mapping):
        raise CandidateTelemetryError("TELEMETRY_ADAPTER_ENVELOPE_INVALID")
    status = adapter.get("status")
    expected_fields = _CANDIDATE_ENVELOPE_FIELDS if status == "candidate_evidence" else _ABSTENTION_ENVELOPE_FIELDS
    if set(adapter) != expected_fields:
        raise CandidateTelemetryError("TELEMETRY_ADAPTER_FIELDS_INVALID")
    if (
        adapter.get("schema_version") != "eidos.v06.exact-term-candidate-envelope.v1"
        or adapter.get("candidate_status") != "synthetic_conditional"
        or adapter.get("lookup_scope") != "LOCAL_SYNTHETIC_BASELINE"
        or adapter.get("evaluation_status") != "NOT_EVALUATED"
        or adapter.get("semantic_support") != "NOT_EVALUATED"
        or adapter.get("index_provenance_status") != "NOT_VERIFIED_BY_ADAPTER"
        or adapter.get("final_answer_produced") is not False
    ):
        raise CandidateTelemetryError("TELEMETRY_ADAPTER_SCOPE_INVALID")

    if status == "candidate_evidence":
        if (
            adapter.get("abstention_reason") is not None
            or not isinstance(adapter.get("candidates"), list)
            or not adapter["candidates"]
            or adapter.get("corpus_manifest_sha256") != payload["corpus_manifest_sha256"]
            or adapter.get("index_identity_id") != payload["index_identity_id"]
            or adapter.get("manifest_sha256") != payload["index_manifest_sha256"]
        ):
            raise CandidateTelemetryError("TELEMETRY_HIT_BINDING_INVALID")
        outcome: RetrievalOutcome = "HIT"
        reason = None
    elif status == "abstained":
        reason = adapter.get("abstention_reason")
        if (
            not isinstance(reason, str)
            or reason not in _ABSTENTION_REASONS
            or adapter.get("candidates") != []
        ):
            raise CandidateTelemetryError("TELEMETRY_ABSTENTION_INVALID")
        outcome = "ABSTENTION"
    else:
        raise CandidateTelemetryError("TELEMETRY_ADAPTER_STATUS_INVALID")

    _require_sha256(payload["run_identity_sha256"], "RUN_IDENTITY_INVALID")
    _require_sha256(payload["corpus_manifest_sha256"], "CORPUS_MANIFEST_INVALID")
    if not isinstance(payload["index_identity_id"], str) or not _INDEX_ID.fullmatch(payload["index_identity_id"]):
        raise CandidateTelemetryError("INDEX_IDENTITY_INVALID")
    _require_sha256(payload["index_manifest_sha256"], "INDEX_MANIFEST_INVALID")
    _require_sha256(payload["index_config_sha256"], "INDEX_CONFIG_INVALID")
    duration = payload["retrieval_duration_ms"]
    if not isinstance(duration, int) or isinstance(duration, bool) or duration < 0:
        raise CandidateTelemetryError("RETRIEVAL_DURATION_INVALID")

    event: dict[str, Any] = {
        "schema_version": TELEMETRY_SCHEMA_VERSION,
        "telemetry_scope": "LOCAL_SYNTHETIC_EXACT_TERM_CANDIDATE_PATH",
        "run_identity_sha256": payload["run_identity_sha256"],
        "corpus_manifest_sha256": payload["corpus_manifest_sha256"],
        "index_identity_id": payload["index_identity_id"],
        "index_manifest_sha256": payload["index_manifest_sha256"],
        "index_config_sha256": payload["index_config_sha256"],
        "retrieval_duration_ms": duration,
        "retrieval_duration_status": "CALLER_SUPPLIED_NOT_INDEPENDENTLY_VERIFIED",
        "retrieval_outcome": outcome,
        "abstention_reason": reason,
        "answer_generation_latency_status": "NOT_MEASURED",
        "resource_cost_status": "NOT_MEASURED",
        "evaluation_status": "NOT_EVALUATED",
        "m7_status": "PLAN",
        "m6_pinned_measurement_dependency": "UNVERIFIED",
    }
    event["telemetry_sha256"] = hashlib.sha256(_canonical_bytes(event)).hexdigest()
    validate_candidate_telemetry_event(event)
    return event


def validate_candidate_telemetry_event(event: Mapping[str, Any]) -> None:
    """Validate exact event fields and fixed non-acceptance labels."""
    if not isinstance(event, Mapping) or set(event) != _EVENT_FIELDS:
        raise CandidateTelemetryError("TELEMETRY_EVENT_FIELDS_INVALID")
    _require_sha256(event["run_identity_sha256"], "RUN_IDENTITY_INVALID")
    _require_sha256(event["corpus_manifest_sha256"], "CORPUS_MANIFEST_INVALID")
    if not isinstance(event["index_identity_id"], str) or not _INDEX_ID.fullmatch(event["index_identity_id"]):
        raise CandidateTelemetryError("INDEX_IDENTITY_INVALID")
    for field in ("index_manifest_sha256", "index_config_sha256", "telemetry_sha256"):
        _require_sha256(event[field], "TELEMETRY_DIGEST_INVALID")
    duration = event["retrieval_duration_ms"]
    if not isinstance(duration, int) or isinstance(duration, bool) or duration < 0:
        raise CandidateTelemetryError("RETRIEVAL_DURATION_INVALID")
    if not isinstance(event["retrieval_outcome"], str) or event["retrieval_outcome"] not in {"HIT", "ABSTENTION"}:
        raise CandidateTelemetryError("RETRIEVAL_OUTCOME_INVALID")
    if event["abstention_reason"] is not None and not isinstance(event["abstention_reason"], str):
        raise CandidateTelemetryError("ABSTENTION_REASON_INVALID")
    if (event["retrieval_outcome"] == "HIT") != (event["abstention_reason"] is None):
        raise CandidateTelemetryError("RETRIEVAL_REASON_INVALID")
    if event["abstention_reason"] is not None and event["abstention_reason"] not in _ABSTENTION_REASONS:
        raise CandidateTelemetryError("ABSTENTION_REASON_INVALID")
    if (
        event["schema_version"] != TELEMETRY_SCHEMA_VERSION
        or event["telemetry_scope"] != "LOCAL_SYNTHETIC_EXACT_TERM_CANDIDATE_PATH"
        or event["retrieval_duration_status"] != "CALLER_SUPPLIED_NOT_INDEPENDENTLY_VERIFIED"
        or event["answer_generation_latency_status"] != "NOT_MEASURED"
        or event["resource_cost_status"] != "NOT_MEASURED"
        or event["evaluation_status"] != "NOT_EVALUATED"
        or event["m7_status"] != "PLAN"
        or event["m6_pinned_measurement_dependency"] != "UNVERIFIED"
    ):
        raise CandidateTelemetryError("TELEMETRY_STATUS_INVALID")
    unsigned_event = {key: value for key, value in event.items() if key != "telemetry_sha256"}
    expected = hashlib.sha256(_canonical_bytes(unsigned_event)).hexdigest()
    if event["telemetry_sha256"] != expected:
        raise CandidateTelemetryError("TELEMETRY_DIGEST_MISMATCH")


def canonical_candidate_telemetry_json(event: Mapping[str, Any]) -> str:
    """Serialize a validated event deterministically; performs no persistence."""
    validate_candidate_telemetry_event(event)
    return _canonical_bytes(event).decode("ascii")


def build_postgres_lexical_candidate_telemetry_event(
    payload: Mapping[str, Any],
) -> dict[str, Any]:
    """Build a content-free v2 event for the separate PostgreSQL lexical path.

    The caller supplies elapsed milliseconds and separately retains measured
    nanoseconds in its local diagnostic report. Candidate text, query digest,
    tenant, source locators, and the adapter envelope are never copied into the
    event. This extension leaves the v1 exact-term schema unchanged.
    """
    if not isinstance(payload, Mapping) or set(payload) != {
        "adapter_envelope", "retrieval_duration_ms"
    }:
        raise CandidateTelemetryError("LEXICAL_TELEMETRY_INPUT_FIELDS_INVALID")
    adapter = payload["adapter_envelope"]
    if not isinstance(adapter, Mapping):
        raise CandidateTelemetryError("LEXICAL_TELEMETRY_ADAPTER_INVALID")
    status = adapter.get("status")
    expected_adapter_fields = {
        "schema_version", "status", "candidate_status", "lookup_scope",
        "evaluation_status", "semantic_support", "final_answer_produced",
        "index_provenance_status", "identity", "source_release_ref_id",
        "corpus_manifest_sha256", "lineage_manifest_sha256",
        "index_manifest_sha256", "index_preparation_status", "runnable",
        "candidates", "abstention_reason",
    }
    if set(adapter) != expected_adapter_fields:
        raise CandidateTelemetryError("LEXICAL_TELEMETRY_ADAPTER_FIELDS_INVALID")
    identity = adapter.get("identity")
    identity_fields = {
        "query_config_ref_id", "query_config_sha256", "corpus_manifest_sha256",
        "index_config_ref_id", "filter_sha256", "index_config_sha256",
        "index_identity_id", "index_manifest_sha256", "index_ref_id",
        "lineage_manifest_sha256", "query_ref_id", "query_sha256",
        "requires_source_time", "schema_version", "source_release_ref_id",
        "run_identity_sha256",
    }
    if not isinstance(identity, Mapping) or set(identity) != identity_fields:
        raise CandidateTelemetryError("LEXICAL_TELEMETRY_IDENTITY_FIELDS_INVALID")
    if (
        adapter.get("schema_version") != "eidos.v06.postgres-lexical-candidate.v1"
        or adapter.get("candidate_status") != "synthetic_conditional"
        or adapter.get("lookup_scope") != "LOCAL_SYNTHETIC_POSTGRES_BASELINE"
        or adapter.get("evaluation_status") != "NOT_EVALUATED"
        or adapter.get("semantic_support") != "NOT_EVALUATED"
        or adapter.get("index_provenance_status") != "NOT_VERIFIED_BY_ADAPTER"
        or adapter.get("final_answer_produced") is not False
        or adapter.get("index_preparation_status") != "PREPARATION_ONLY"
        or adapter.get("runnable") is not False
        or identity.get("schema_version") != adapter.get("schema_version")
        or identity.get("query_config_ref_id") != "postgres-simple-fts-no-rank-v1"
        or not isinstance(identity.get("requires_source_time"), bool)
    ):
        raise CandidateTelemetryError("LEXICAL_TELEMETRY_SCOPE_INVALID")
    for field in (
        "query_config_sha256", "filter_sha256", "index_config_sha256",
        "query_sha256", "run_identity_sha256",
    ):
        _require_sha256(identity.get(field), "LEXICAL_TELEMETRY_IDENTITY_INVALID")
    for field in (
        "corpus_manifest_sha256", "lineage_manifest_sha256",
        "index_manifest_sha256",
    ):
        _require_sha256(identity.get(field), "LEXICAL_TELEMETRY_IDENTITY_INVALID")
    for field in ("query_ref_id", "index_config_ref_id", "index_ref_id", "source_release_ref_id"):
        if not isinstance(identity.get(field), str) or not identity[field]:
            raise CandidateTelemetryError("LEXICAL_TELEMETRY_IDENTITY_INVALID")
    index_id = identity.get("index_identity_id")
    if not isinstance(index_id, str) or not _INDEX_ID.fullmatch(index_id):
        raise CandidateTelemetryError("LEXICAL_TELEMETRY_INDEX_ID_INVALID")

    if status == "candidate_evidence":
        if (
            adapter.get("abstention_reason") is not None
            or not isinstance(adapter.get("candidates"), list)
            or not adapter["candidates"]
            or adapter.get("corpus_manifest_sha256") != identity.get("corpus_manifest_sha256")
            or adapter.get("index_manifest_sha256") != identity.get("index_manifest_sha256")
        ):
            raise CandidateTelemetryError("LEXICAL_TELEMETRY_HIT_BINDING_INVALID")
        outcome = "HIT"
        reason = None
    elif status == "abstained":
        reason = adapter.get("abstention_reason")
        if (
            not isinstance(reason, str)
            or reason not in {
                "NO_ACTIVE_INDEX", "NO_LEXICAL_HIT", "UNSUPPORTED_QUERY",
                "UNSUPPORTED_FILTER", "UNKNOWN_SOURCE_TIME",
                "SOURCE_BINDING_FAILED", "MULTIPLE_SOURCE_IMPORTS",
            }
            or adapter.get("candidates") != []
        ):
            raise CandidateTelemetryError("LEXICAL_TELEMETRY_ABSTENTION_INVALID")
        outcome = "ABSTENTION"
    else:
        raise CandidateTelemetryError("LEXICAL_TELEMETRY_STATUS_INVALID")

    duration = payload["retrieval_duration_ms"]
    if not isinstance(duration, int) or isinstance(duration, bool) or duration < 0:
        raise CandidateTelemetryError("RETRIEVAL_DURATION_INVALID")
    event: dict[str, Any] = {
        "schema_version": "eidos.v06.candidate-telemetry.v2",
        "telemetry_scope": "LOCAL_SYNTHETIC_POSTGRES_LEXICAL_CANDIDATE_PATH",
        "run_identity_sha256": identity["run_identity_sha256"],
        "corpus_manifest_sha256": identity["corpus_manifest_sha256"],
        "index_identity_id": index_id,
        "index_manifest_sha256": identity["index_manifest_sha256"],
        "index_config_sha256": identity["index_config_sha256"],
        "retrieval_duration_ms": duration,
        "retrieval_duration_status": "CALLER_SUPPLIED_NOT_INDEPENDENTLY_VERIFIED",
        "retrieval_outcome": outcome,
        "abstention_reason": reason,
        "answer_generation_latency_status": "NOT_MEASURED",
        "resource_cost_status": "NOT_MEASURED",
        "evaluation_status": "NOT_EVALUATED",
        "m7_status": "PLAN",
        "m6_pinned_measurement_dependency": "UNVERIFIED",
    }
    event["telemetry_sha256"] = hashlib.sha256(_canonical_bytes(event)).hexdigest()
    validate_postgres_lexical_candidate_telemetry_event(event)
    return event


def validate_postgres_lexical_candidate_telemetry_event(
    event: Mapping[str, Any],
) -> None:
    """Validate exact fields and non-acceptance labels for lexical telemetry v2."""
    if not isinstance(event, Mapping) or set(event) != _EVENT_FIELDS:
        raise CandidateTelemetryError("TELEMETRY_EVENT_FIELDS_INVALID")
    _require_sha256(event.get("run_identity_sha256"), "RUN_IDENTITY_INVALID")
    _require_sha256(event.get("corpus_manifest_sha256"), "CORPUS_MANIFEST_INVALID")
    if not isinstance(event.get("index_identity_id"), str) or not _INDEX_ID.fullmatch(event["index_identity_id"]):
        raise CandidateTelemetryError("INDEX_IDENTITY_INVALID")
    for field in ("index_manifest_sha256", "index_config_sha256", "telemetry_sha256"):
        _require_sha256(event.get(field), "TELEMETRY_DIGEST_INVALID")
    duration = event.get("retrieval_duration_ms")
    if not isinstance(duration, int) or isinstance(duration, bool) or duration < 0:
        raise CandidateTelemetryError("RETRIEVAL_DURATION_INVALID")
    if event.get("retrieval_outcome") not in {"HIT", "ABSTENTION"}:
        raise CandidateTelemetryError("RETRIEVAL_OUTCOME_INVALID")
    reason = event.get("abstention_reason")
    if (event["retrieval_outcome"] == "HIT") != (reason is None):
        raise CandidateTelemetryError("RETRIEVAL_REASON_INVALID")
    if reason is not None and reason not in {
        "NO_ACTIVE_INDEX", "NO_LEXICAL_HIT", "UNSUPPORTED_QUERY",
        "UNSUPPORTED_FILTER", "UNKNOWN_SOURCE_TIME", "SOURCE_BINDING_FAILED",
        "MULTIPLE_SOURCE_IMPORTS",
    }:
        raise CandidateTelemetryError("ABSTENTION_REASON_INVALID")
    if (
        event.get("schema_version") != "eidos.v06.candidate-telemetry.v2"
        or event.get("telemetry_scope") != "LOCAL_SYNTHETIC_POSTGRES_LEXICAL_CANDIDATE_PATH"
        or event.get("retrieval_duration_status") != "CALLER_SUPPLIED_NOT_INDEPENDENTLY_VERIFIED"
        or event.get("answer_generation_latency_status") != "NOT_MEASURED"
        or event.get("resource_cost_status") != "NOT_MEASURED"
        or event.get("evaluation_status") != "NOT_EVALUATED"
        or event.get("m7_status") != "PLAN"
        or event.get("m6_pinned_measurement_dependency") != "UNVERIFIED"
    ):
        raise CandidateTelemetryError("TELEMETRY_STATUS_INVALID")
    unsigned_event = {key: value for key, value in event.items() if key != "telemetry_sha256"}
    if event["telemetry_sha256"] != hashlib.sha256(_canonical_bytes(unsigned_event)).hexdigest():
        raise CandidateTelemetryError("TELEMETRY_DIGEST_MISMATCH")


def canonical_postgres_lexical_candidate_telemetry_json(
    event: Mapping[str, Any],
) -> str:
    """Serialize a validated lexical v2 event without persisting it."""
    validate_postgres_lexical_candidate_telemetry_event(event)
    return _canonical_bytes(event).decode("ascii")


def _require_sha256(value: object, code: str) -> None:
    if not isinstance(value, str) or not _SHA256.fullmatch(value):
        raise CandidateTelemetryError(code)


def _canonical_bytes(value: object) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True, allow_nan=False).encode("utf-8")
