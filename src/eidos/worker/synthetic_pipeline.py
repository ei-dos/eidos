"""Compose the synthetic import, extraction, evidence, and review slice."""

from __future__ import annotations

from collections.abc import Mapping
from copy import deepcopy
from typing import Any

from eidos.ingestion.synthetic import parse_synthetic_input
from eidos.observations.fixture_extractor import extract_fixture_records


def append_annotation(
    candidate: Mapping[str, Any],
    review_input: Mapping[str, Any],
    existing_annotations: list[Mapping[str, Any]] | None = None,
) -> dict[str, Any]:
    """Create a new review event without mutating the candidate or prior events."""
    if review_input.get("user_id", candidate.get("user_id")) != candidate.get("user_id"):
        raise ValueError("ANNOTATION_OWNER_MISMATCH")
    if review_input.get("observation_candidate_id", candidate.get("observation_candidate_id")) != candidate.get("observation_candidate_id"):
        raise ValueError("ANNOTATION_CANDIDATE_MISMATCH")
    action = review_input.get("action")
    if action not in {"accept", "edit", "hold", "reject"}:
        raise ValueError("INVALID_ANNOTATION_ACTION")
    previous = existing_annotations or []
    revision = max((int(item["revision"]) for item in previous), default=0) + 1
    latest_id = max(previous, key=lambda item: int(item["revision"])).get("user_annotation_id") if previous else None
    return {
        "user_annotation_id": review_input["user_annotation_id"],
        "user_id": candidate["user_id"],
        "observation_candidate_id": candidate["observation_candidate_id"],
        "revision": revision,
        "action": action,
        "edited_claim": review_input.get("edited_claim"),
        "interpretation": review_input.get("interpretation"),
        "recorded_at": review_input["recorded_at"],
        "supersedes_annotation_id": latest_id,
        "schema_version": "1",
    }


def process_synthetic_fixture(fixture: Mapping[str, Any]) -> dict[str, Any]:
    """Run the deterministic, fixture-only vertical slice and return v1 records."""
    if fixture.get("fixture_version") != "1" or fixture.get("schema_version") != "1":
        raise ValueError("UNSUPPORTED_FIXTURE_VERSION")
    source_import, messages = parse_synthetic_input(fixture["source_input"])
    extraction_run, candidates, evidence_spans = extract_fixture_records(
        source_import,
        messages,
        fixture["run_config"],
    )
    annotations: list[dict[str, Any]] = []
    review_input = fixture.get("review_input")
    if review_input is not None:
        if not candidates:
            raise ValueError("ANNOTATION_WITHOUT_CANDIDATE")
        annotations.append(append_annotation(candidates[0], review_input))
    return {
        "source_import": source_import,
        "messages": messages,
        "extraction_run": extraction_run,
        "observation_candidates": candidates,
        "evidence_spans": evidence_spans,
        "user_annotations": annotations,
    }


class SyntheticReplayCache:
    """In-memory replay guard for fixture evaluation; not a persistent job store."""

    def __init__(self) -> None:
        self._results: dict[tuple[str, str], tuple[Mapping[str, Any], dict[str, Any]]] = {}

    def execute(self, fixture: Mapping[str, Any]) -> dict[str, Any]:
        source_import = fixture["source_input"]["source_import"]
        run_config = fixture["run_config"]
        key = (str(source_import["source_import_id"]), str(run_config["idempotency_key"]))
        prior = self._results.get(key)
        if prior is not None:
            prior_fixture, result = prior
            if prior_fixture != fixture:
                raise ValueError("IDEMPOTENCY_KEY_REUSED_WITH_DIFFERENT_INPUT")
            return deepcopy(result)
        result = process_synthetic_fixture(fixture)
        self._results[key] = (deepcopy(fixture), deepcopy(result))
        return deepcopy(result)
