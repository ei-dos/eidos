"""Deterministic, provider-free extractor for the synthetic v1 golden case."""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from typing import Any

from eidos.observations.evidence import validate_evidence_span

PATTERN = re.compile(r"^After my (?P<activity>[^,]+), I felt (?P<state>.+?) and want to do it again (?P<time>[^.]+)\.$")


def extract_fixture_records(source_import: Mapping[str, Any], messages: Sequence[Mapping[str, Any]], fixture: Mapping[str, Any]) -> tuple[dict[str, Any], list[dict[str, Any]], list[dict[str, Any]]]:
    ids = fixture["synthetic_id_plan"]
    context = fixture["run_context"]
    candidates: list[dict[str, Any]] = []
    spans: list[dict[str, Any]] = []
    for message in messages:
        if message["role"] != "user":
            continue
        for part in message["content_parts"]:
            text = part.get("text")
            match = PATTERN.fullmatch(text) if isinstance(text, str) else None
            if not match:
                continue
            definitions = [
                ("emotional_responses", f"The user reports feeling {match['state']} after a {match['activity']}.", [(0, len(f"After my {match['activity']}, I felt {match['state']}"))], message.get("event_time")),
                ("goals_aspirations", f"The user intends to repeat the {match['activity']} {match['time']}.", [(text.index(match['activity']), text.index(match['activity']) + len(match['activity'])), (text.index(f"want to do it again {match['time']}"), text.index(f"want to do it again {match['time']}") + len(f"want to do it again {match['time']}"))], None),
            ]
            for dimension, claim, offsets, event_time in definitions:
                candidate_id = ids["observation_candidate_ids"][len(candidates)]
                candidate = {
                    "observation_candidate_id": candidate_id,
                    "user_id": source_import["user_id"],
                    "source_import_id": source_import["source_import_id"],
                    "extraction_run_id": ids["extraction_run_id"],
                    "dimension_id": dimension,
                    "dimension_registry_version": "1",
                    "claim": claim,
                    "epistemic_type": "observation",
                    "confidence": None,
                    "event_time": event_time,
                    "candidate_status": "candidate",
                    "created_at": context["finished_at"],
                    "schema_version": "1",
                }
                candidate_spans = []
                for start, end in offsets:
                    span = {
                        "evidence_span_id": ids["evidence_span_ids"][len(spans)],
                        "user_id": source_import["user_id"],
                        "source_import_id": source_import["source_import_id"],
                        "observation_candidate_id": candidate_id,
                        "message_id": message["message_id"],
                        "content_part_id": part["content_part_id"],
                        "start_offset": start,
                        "end_offset": end,
                        "offset_unit": "unicode_code_point",
                        "quote_digest": None,
                        "validation_status": "pending",
                        "schema_version": "1",
                    }
                    span = validate_evidence_span(span, candidate, messages)
                    spans.append(span)
                    candidate_spans.append(span)
                candidate["candidate_status"] = "evidence_validated" if all(s["validation_status"] == "valid" for s in candidate_spans) else "quarantined"
                candidates.append(candidate)

    message_ids = [m["message_id"] for m in messages]
    idempotency_key = {
        "source_import_id": source_import["source_import_id"],
        "operation": "observation_extraction",
        "input_message_ids": message_ids,
        "parser_version": fixture["parser"]["version"],
        "extractor_name": context["extractor_name"],
        "extractor_version": context["extractor_version"],
        "schema_version": "1",
    }
    run = {
        "extraction_run_id": ids["extraction_run_id"],
        "user_id": source_import["user_id"],
        "source_import_id": source_import["source_import_id"],
        "input_message_ids": message_ids,
        "idempotency_key": idempotency_key,
        "extractor_name": context["extractor_name"],
        "extractor_version": context["extractor_version"],
        "prompt_version": None,
        "provider": None,
        "model": None,
        "schema_version": "1",
        "started_at": context["started_at"],
        "finished_at": context["finished_at"],
        "status": "succeeded",
        "attempt": 1,
        "failure_code": None,
        "metrics": {},
    }
    if len(candidates) != len(ids["observation_candidate_ids"]) or len(spans) != len(ids["evidence_span_ids"]):
        raise ValueError("SYNTHETIC_ID_PLAN_COUNT_MISMATCH")
    return run, candidates, spans
