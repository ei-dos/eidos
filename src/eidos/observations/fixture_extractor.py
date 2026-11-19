"""Deterministic extractor for one synthetic evaluation pattern.

This module is fixture-only. It is not a general personal-record extractor and
does not call a model provider.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from typing import Any

from eidos.observations.evidence import validate_evidence_span

PATTERN = re.compile(
    r"^After my (?P<activity>[^,]+), I felt (?P<state>.+?) and want to do it again (?P<time>[^.]+)\.$"
)


def extract_fixture_records(
    source_import: Mapping[str, Any],
    messages: Sequence[Mapping[str, Any]],
    run_config: Mapping[str, Any],
) -> tuple[dict[str, Any], list[dict[str, Any]], list[dict[str, Any]]]:
    """Build a deterministic run, candidates, and validated evidence spans."""
    run_id = run_config.get("extraction_run_id")
    idempotency_key = run_config.get("idempotency_key")
    extractor_name = run_config.get("extractor_name")
    extractor_version = run_config.get("extractor_version")
    candidate_ids = run_config.get("candidate_ids")
    evidence_ids = run_config.get("evidence_span_ids")
    if not all(isinstance(value, str) and value for value in (run_id, idempotency_key, extractor_name, extractor_version)):
        raise ValueError("INVALID_EXTRACTION_RUN_CONFIG")
    if not isinstance(candidate_ids, list) or not isinstance(evidence_ids, list):
        raise ValueError("INVALID_SYNTHETIC_ID_PLAN")

    run = {
        "extraction_run_id": run_id,
        "user_id": source_import["user_id"],
        "source_import_id": source_import["source_import_id"],
        "input_message_ids": [str(message["message_id"]) for message in messages],
        "idempotency_key": idempotency_key,
        "extractor_name": extractor_name,
        "extractor_version": extractor_version,
        "prompt_version": None,
        "provider": None,
        "model": None,
        "schema_version": "1",
        "started_at": run_config.get("started_at"),
        "finished_at": run_config.get("finished_at"),
        "status": "succeeded",
        "attempt": 1,
        "failure_code": None,
        "metrics": {},
    }

    candidates: list[dict[str, Any]] = []
    spans: list[dict[str, Any]] = []
    for message in messages:
        if message.get("role") != "user":
            continue
        for part in message.get("content_parts", []):
            text = part.get("text") if part.get("type") == "text" else None
            if not isinstance(text, str):
                continue
            match = PATTERN.fullmatch(text)
            if match is None:
                continue
            candidate_index = len(candidates)
            if candidate_index >= len(candidate_ids) or candidate_index >= len(evidence_ids):
                raise ValueError("SYNTHETIC_ID_PLAN_TOO_SHORT")
            candidate_id = candidate_ids[candidate_index]
            evidence_id = evidence_ids[candidate_index]
            if not all(isinstance(value, str) and value for value in (candidate_id, evidence_id)):
                raise ValueError("INVALID_SYNTHETIC_ID")
            event_time = message.get("event_time")
            candidate = {
                "observation_candidate_id": candidate_id,
                "user_id": source_import["user_id"],
                "source_import_id": source_import["source_import_id"],
                "extraction_run_id": run_id,
                "dimension_id": None,
                "claim": (
                    f"The user reports feeling {match.group('state')} after a {match.group('activity')} "
                    f"and intends to repeat it {match.group('time')}."
                ),
                "epistemic_type": "observation",
                "confidence": None,
                "event_time_start": event_time,
                "event_time_end": event_time,
                "event_time_precision": message.get("event_time_precision"),
                "candidate_status": "candidate",
                "created_at": run["finished_at"],
                "schema_version": "1",
            }
            span = {
                "evidence_span_id": evidence_id,
                "user_id": source_import["user_id"],
                "source_import_id": source_import["source_import_id"],
                "observation_candidate_id": candidate_id,
                "message_id": message["message_id"],
                "content_part_id": part["content_part_id"],
                "start_offset": 0,
                "end_offset": len(text),
                "offset_unit": "unicode_code_point",
                "quote_digest": None,
                "validation_status": "pending",
                "schema_version": "1",
            }
            span = validate_evidence_span(span, candidate, messages)
            candidate["candidate_status"] = "evidence_validated" if span["validation_status"] == "valid" else "quarantined"
            candidates.append(candidate)
            spans.append(span)

    if len(candidates) != len(candidate_ids) or len(spans) != len(evidence_ids):
        raise ValueError("SYNTHETIC_ID_PLAN_COUNT_MISMATCH")
    return run, candidates, spans
