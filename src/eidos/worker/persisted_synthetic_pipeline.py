"""Persist the approved synthetic v1 slice through PostgreSQL for M1 only."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from typing import Any

from eidos.memory.projection import project_timeline
from eidos.storage.repositories import CanonicalStorage, RetryPolicy
from eidos.worker.synthetic_pipeline import process_synthetic_fixture


def process_and_persist_synthetic_fixture(
    fixture: Mapping[str, Any],
    source_bytes: bytes,
    storage: CanonicalStorage,
    *,
    worker_id: str,
    lease_duration: timedelta,
    retry_policy: RetryPolicy,
) -> dict[str, Any]:
    """Process one synthetic fixture, persist it atomically, and read its draft.

    This is a local M1 demonstration helper, not a production ingestion entry
    point. Fixture consent is illustrative and does not authorize real data.
    """
    if fixture.get("fixture_status") != "synthetic_illustrative":
        raise ValueError("SYNTHETIC_FIXTURE_REQUIRED")
    records = process_synthetic_fixture(fixture, source_bytes)
    user_id = records["source_import"]["user_id"]
    staged_import = dict(records["source_import"], status="processing")
    storage.create_source_import(
        user_id,
        staged_import,
        idempotency_key=f"m1-synthetic-fixture:{fixture['fixture_id']}",
    )
    stored_messages = [storage.create_message(user_id, message) for message in records["messages"]]

    queued_run = dict(
        records["extraction_run"],
        started_at=None,
        finished_at=None,
        status="queued",
        attempt=1,
        metrics={},
    )
    run, _inserted = storage.create_or_get_extraction_run(user_id, queued_run)
    if run["status"] != "succeeded":
        lease = storage.claim_next_extraction_run(
            user_id,
            worker_id,
            lease_duration=lease_duration,
            retry_policy=retry_policy,
        )
        if lease is None or lease.run["extraction_run_id"] != run["extraction_run_id"]:
            raise RuntimeError("SYNTHETIC_EXTRACTION_RUN_NOT_CLAIMED")
        finished_at = datetime.now(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")
        persisted = storage.persist_extraction_result(
            user_id,
            worker_id,
            run["extraction_run_id"],
            lease.lease_token,
            candidates=records["observation_candidates"],
            evidence_spans=records["evidence_spans"],
            annotations=records["user_annotations"],
            finished_at=finished_at,
            metrics={
                "candidate_count": len(records["observation_candidates"]),
                "evidence_span_count": len(records["evidence_spans"]),
            },
        )
        run = persisted["extraction_run"]

    candidate_ids = {item["observation_candidate_id"] for item in records["observation_candidates"]}
    bundles = [
        item
        for item in storage.list_candidate_exploration_records(user_id)
        if item["candidate"]["observation_candidate_id"] in candidate_ids
    ]
    bundles.sort(key=lambda item: item["candidate"]["observation_candidate_id"])
    draft = project_timeline(bundles)
    return {
        "source_import": storage.get_source_import(user_id, records["source_import"]["source_import_id"]),
        "messages": stored_messages,
        "extraction_run": run,
        "observation_candidates": [item["candidate"] for item in draft],
        "evidence_spans": [span for item in draft for span in item["evidence_spans"]],
        "user_annotations": [annotation for item in draft for annotation in item["annotations"]],
        "moonphase_draft": {
            "timeline_basis": "candidate.event_time",
            "items": draft,
        },
    }
