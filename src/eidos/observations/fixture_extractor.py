"""Deterministic, provider-free observation candidate generation for v1."""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from typing import Any, Callable, Protocol

from eidos.observations.evidence import validate_evidence_span

EXTRACTOR_NAME = "deterministic_fixture_extractor"
EXTRACTOR_VERSION = "0.2.0"
SCHEMA_VERSION = "1"

# This deliberately narrow rule demonstrates the interface without guessing at
# unrelated text. Unknown or ambiguous messages produce an abstention instead.
PATTERN = re.compile(
    r"^After my (?P<activity>[^,]+), I felt (?P<state>.+?) and want to do it again (?P<time>[^.]+)\.$"
)


class CandidateGenerator(Protocol):
    """Provider-independent boundary for deterministic or future generators."""

    name: str
    version: str

    def generate(
        self,
        source_import: Mapping[str, Any],
        messages: Sequence[Mapping[str, Any]],
        fixture: Mapping[str, Any],
    ) -> tuple[dict[str, Any], list[dict[str, Any]], list[dict[str, Any]], list[dict[str, str]]]:
        """Return a v1 extraction run, candidates, spans, and explicit holds."""


class DeterministicFixtureGenerator:
    """Generate only claims directly supported by the synthetic rule pattern."""

    name = EXTRACTOR_NAME
    version = EXTRACTOR_VERSION

    def generate_for_messages(
        self,
        source_import: Mapping[str, Any],
        messages: Sequence[Mapping[str, Any]],
        *,
        id_factory: Callable[[], str],
        started_at: str,
        finished_at: str,
    ) -> tuple[dict[str, Any], list[dict[str, Any]], list[dict[str, Any]], list[dict[str, str]]]:
        """Generate one synthetic observation run for canonical messages.

        Attribution labels are intentionally absent from this adapter path: raw
        export input does not provide trusted authorship metadata. The existing
        validator therefore marks candidate evidence uncertain and non-displayable.
        """
        matching_patterns = sum(
            1
            for message in messages
            if message.get("role") == "user"
            for part in message.get("content_parts", ())
            if isinstance(part, Mapping)
            and part.get("type") == "text"
            and isinstance(part.get("text"), str)
            and PATTERN.fullmatch(part["text"]) is not None
        )
        fixture = {
            "synthetic_id_plan": {
                "extraction_run_id": id_factory(),
                "observation_candidate_ids": [id_factory() for _ in range(2 * matching_patterns)],
                "evidence_span_ids": [id_factory() for _ in range(3 * matching_patterns)],
            },
            "parser": {"version": source_import.get("parser_version")},
            "run_context": {
                "extractor_name": self.name,
                "extractor_version": self.version,
                "started_at": started_at,
                "finished_at": finished_at,
            },
            "attribution_spans": [],
        }
        return self.generate(source_import, messages, fixture)

    def generate(
        self,
        source_import: Mapping[str, Any],
        messages: Sequence[Mapping[str, Any]],
        fixture: Mapping[str, Any],
    ) -> tuple[dict[str, Any], list[dict[str, Any]], list[dict[str, Any]], list[dict[str, str]]]:
        ids = fixture["synthetic_id_plan"]
        context = fixture["run_context"]
        candidates: list[dict[str, Any]] = []
        spans: list[dict[str, Any]] = []
        holds: list[dict[str, str]] = []

        for message in messages:
            # Non-user messages are context only and cannot support a claim.
            if message.get("role") != "user":
                continue
            for part in message.get("content_parts", []):
                if not isinstance(part, Mapping) or part.get("type") != "text":
                    continue
                text = part.get("text")
                match = PATTERN.fullmatch(text) if isinstance(text, str) else None
                if match is None:
                    holds.append({"message_id": str(message.get("message_id", "")), "reason": "NO_DETERMINISTIC_RULE_MATCH"})
                    continue

                activity, state, repeat_time = match["activity"], match["state"], match["time"]
                first_evidence = f"After my {activity}, I felt {state}"
                activity_start, activity_end = match.span("activity")
                time_start, time_end = match.span("time")
                repeat_prefix = "want to do it again "
                definitions = [
                    (
                        "emotional_responses",
                        f"The user reports feeling {state} after a {activity}.",
                        [(0, len(first_evidence))],
                        message.get("event_time"),
                    ),
                    (
                        "goals_aspirations",
                        f"The user intends to repeat the {activity} {repeat_time}.",
                        [
                            (activity_start, activity_end),
                            (time_start - len(repeat_prefix), time_end),
                        ],
                        None,
                    ),
                ]
                declared_attributions = [
                    item for item in fixture.get("attribution_spans", [])
                    if isinstance(item, Mapping)
                    and item.get("message_id") == message.get("message_id")
                    and item.get("content_part_id") == part.get("content_part_id")
                ]
                for dimension, claim, offsets, event_time in definitions:
                    candidate_index = len(candidates)
                    if candidate_index >= len(ids["observation_candidate_ids"]):
                        raise ValueError("SYNTHETIC_ID_PLAN_EXHAUSTED")
                    candidate = {
                        "observation_candidate_id": ids["observation_candidate_ids"][candidate_index],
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
                        "schema_version": SCHEMA_VERSION,
                    }
                    candidate_spans = []
                    for start, end in offsets:
                        span_index = len(spans)
                        if span_index >= len(ids["evidence_span_ids"]):
                            raise ValueError("SYNTHETIC_ID_PLAN_EXHAUSTED")
                        overlapping_attributions = [
                            item for item in declared_attributions
                            if isinstance(item.get("start_offset"), int)
                            and isinstance(item.get("end_offset"), int)
                            and item["start_offset"] < end and start < item["end_offset"]
                        ]
                        blocking_attributions = [
                            item for item in overlapping_attributions
                            if item.get("kind") == "third_party_quote"
                            or item.get("adoption") == "ambiguous"
                            or not (item["start_offset"] <= start < end <= item["end_offset"])
                        ]
                        attribution_choices = blocking_attributions or overlapping_attributions
                        attribution = dict(attribution_choices[0]) if len(attribution_choices) == 1 else None
                        span = {
                            "evidence_span_id": ids["evidence_span_ids"][span_index],
                            "user_id": source_import["user_id"],
                            "source_import_id": source_import["source_import_id"],
                            "observation_candidate_id": candidate["observation_candidate_id"],
                            "message_id": message["message_id"],
                            "content_part_id": part["content_part_id"],
                            "start_offset": start,
                            "end_offset": end,
                            "offset_unit": "unicode_code_point",
                            "quote_digest": None,
                            "attribution": attribution,
                            "validation_status": "pending",
                            "schema_version": SCHEMA_VERSION,
                        }
                        span = validate_evidence_span(span, candidate, messages, source_import)
                        spans.append(span)
                        candidate_spans.append(span)
                    candidate["candidate_status"] = (
                        "evidence_validated"
                        if candidate_spans and all(span["validation_status"] == "valid" for span in candidate_spans)
                        else "quarantined"
                    )
                    candidate["displayable"] = candidate["candidate_status"] == "evidence_validated"
                    if not candidate["displayable"]:
                        holds.append({
                            "message_id": str(message.get("message_id", "")),
                            "reason": "EVIDENCE_ATTRIBUTION_UNVERIFIED_OR_INSUFFICIENT",
                        })
                    candidates.append(candidate)

        message_ids = [message["message_id"] for message in messages]
        idempotency_key = {
            "source_import_id": source_import["source_import_id"],
            "operation": "observation_extraction",
            "input_message_ids": message_ids,
            "parser_version": fixture["parser"]["version"],
            "extractor_name": context["extractor_name"],
            "extractor_version": context["extractor_version"],
            "schema_version": SCHEMA_VERSION,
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
            "schema_version": SCHEMA_VERSION,
            "started_at": context["started_at"],
            "finished_at": context["finished_at"],
            "status": "succeeded",
            "attempt": 1,
            "failure_code": None,
            "metrics": {},
        }
        if len(candidates) > len(ids["observation_candidate_ids"]) or len(spans) > len(ids["evidence_span_ids"]):
            raise ValueError("SYNTHETIC_ID_PLAN_EXHAUSTED")
        return run, candidates, spans, holds


_DEFAULT_GENERATOR = DeterministicFixtureGenerator()


def extract_fixture_records(
    source_import: Mapping[str, Any],
    messages: Sequence[Mapping[str, Any]],
    fixture: Mapping[str, Any],
) -> tuple[dict[str, Any], list[dict[str, Any]], list[dict[str, Any]]]:
    """Return canonical v1 records; hold reasons remain available via generator."""
    run, candidates, spans, _holds = _DEFAULT_GENERATOR.generate(source_import, messages, fixture)
    candidate_by_id = {item["observation_candidate_id"]: item for item in candidates}
    for candidate in candidates:
        candidate.pop("displayable", None)
    for span in spans:
        span.pop("attribution", None)
        validated = validate_evidence_span(
            span, candidate_by_id[span["observation_candidate_id"]], messages, source_import
        )
        span.update(validated)
    return run, candidates, spans
