"""Compose the canonical v1 synthetic import, extraction, and review slice."""

from __future__ import annotations

from collections.abc import Mapping
from copy import deepcopy
from typing import Any

from eidos.ingestion.synthetic import parse_synthetic_input
from eidos.observations.fixture_extractor import extract_fixture_records


def append_annotation(candidate: Mapping[str, Any], review_input: Mapping[str, Any], annotation_id: str) -> dict[str, Any]:
    action = review_input.get("action")
    if action not in {"accept", "edit", "hold", "reject"}:
        raise ValueError("INVALID_ANNOTATION_ACTION")
    edited_claim = review_input.get("edited_claim")
    if action == "edit" and (not isinstance(edited_claim, str) or not edited_claim.strip()):
        raise ValueError("EDIT_REQUIRES_CLAIM")
    return {
        "user_annotation_id": annotation_id,
        "user_id": candidate["user_id"],
        "observation_candidate_id": candidate["observation_candidate_id"],
        "revision": 1,
        "action": action,
        "edited_claim": edited_claim,
        "interpretation": review_input.get("interpretation"),
        "recorded_at": review_input["recorded_at"],
        "supersedes_annotation_id": None,
        "evidence_span_ids": [],
        "schema_version": "1",
    }


def process_synthetic_fixture(fixture: Mapping[str, Any], source_bytes: bytes) -> dict[str, Any]:
    """Run the deterministic v1 slice and return canonical contract records."""
    if fixture.get("fixture_version") != "1":
        raise ValueError("UNSUPPORTED_FIXTURE_VERSION")
    import_context = fixture["import_context"]
    source_import, messages = parse_synthetic_input(
        fixture["source_data"], import_context, source_bytes, fixture["parser"], fixture["synthetic_id_plan"]
    )
    extraction_run, candidates, evidence_spans = extract_fixture_records(source_import, messages, fixture)
    annotations = [
        append_annotation(candidates[item["candidate_index"]], item, fixture["synthetic_id_plan"]["user_annotation_ids"][index])
        for index, item in enumerate(fixture["review_inputs"])
    ]
    return {
        "source_import": source_import,
        "messages": messages,
        "extraction_run": extraction_run,
        "observation_candidates": candidates,
        "evidence_spans": evidence_spans,
        "user_annotations": annotations,
    }


class SyntheticReplayCache:
    """In-memory replay guard for synthetic fixture evaluation only."""

    def __init__(self) -> None:
        self._results: dict[tuple[str, tuple[Any, ...]], tuple[str, dict[str, Any]]] = {}

    def execute(self, fixture: Mapping[str, Any], source_bytes: bytes) -> dict[str, Any]:
        imp = fixture["synthetic_id_plan"]["source_import_id"]
        ctx, parser = fixture["run_context"], fixture["parser"]
        key = (str(imp), ("observation_extraction", tuple(fixture["synthetic_id_plan"]["message_ids"]), parser["version"], ctx["extractor_name"], ctx["extractor_version"], "1"))
        import hashlib, json
        fingerprint = hashlib.sha256(json.dumps({"fixture": fixture, "source": hashlib.sha256(source_bytes).hexdigest()}, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
        prior = self._results.get(key)
        if prior:
            prior_fingerprint, result = prior
            if prior_fingerprint != fingerprint:
                raise ValueError("IDEMPOTENCY_KEY_REUSED_WITH_DIFFERENT_INPUT")
            return deepcopy(result)
        result = process_synthetic_fixture(fixture, source_bytes)
        self._results[key] = (fingerprint, deepcopy(result))
        return deepcopy(result)
