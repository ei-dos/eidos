"""Run the synthetic M1 vertical slice through a disposable PostgreSQL database."""

from __future__ import annotations

import argparse
import json
import os
from datetime import timedelta
from pathlib import Path

from eidos.storage import CanonicalStorage, RetryPolicy
from eidos.worker.persisted_synthetic_pipeline import process_and_persist_synthetic_fixture


ROOT = Path(__file__).resolve().parents[1]
FIXTURE_PATH = ROOT / "evals" / "fixtures" / "vertical-slice-synthetic-v1.json"


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--worker-id", required=True)
    parser.add_argument("--lease-seconds", type=float, required=True)
    parser.add_argument("--retry-base-delay-seconds", type=float, required=True)
    parser.add_argument("--retry-max-delay-seconds", type=float, required=True)
    args = parser.parse_args()
    database_url = os.environ.get("DATABASE_URL")
    if not database_url:
        raise SystemExit("DATABASE_URL_REQUIRED_FOR_SYNTHETIC_POSTGRES_SLICE")

    fixture = json.loads(FIXTURE_PATH.read_text(encoding="utf-8"))
    source_bytes = (FIXTURE_PATH.parent / fixture["source_file"]).read_bytes()
    fixture["source_data"] = json.loads(source_bytes)
    storage = CanonicalStorage(database_url)
    result = process_and_persist_synthetic_fixture(
        fixture,
        source_bytes,
        storage,
        worker_id=args.worker_id,
        lease_duration=timedelta(seconds=args.lease_seconds),
        retry_policy=RetryPolicy(
            max_attempts=6,
            base_delay=timedelta(seconds=args.retry_base_delay_seconds),
            max_delay=timedelta(seconds=args.retry_max_delay_seconds),
        ),
    )
    expected = fixture["expected_records"]
    if result["source_import"] != expected["source_import"]:
        raise SystemExit("SYNTHETIC_POSTGRES_IMPORT_GOLDEN_MISMATCH")
    for key, id_field in (
        ("messages", "message_id"),
        ("observation_candidates", "observation_candidate_id"),
        ("evidence_spans", "evidence_span_id"),
        ("user_annotations", "user_annotation_id"),
    ):
        actual_by_id = {record[id_field]: record for record in result[key]}
        expected_by_id = {record[id_field]: record for record in expected[key]}
        if actual_by_id != expected_by_id:
            raise SystemExit(f"SYNTHETIC_POSTGRES_{key.upper()}_GOLDEN_MISMATCH")
    if (
        result["extraction_run"]["extraction_run_id"]
        != expected["extraction_run"]["extraction_run_id"]
        or result["extraction_run"]["status"] != "succeeded"
    ):
        raise SystemExit("SYNTHETIC_POSTGRES_RUN_GOLDEN_MISMATCH")
    print("SYNTHETIC_POSTGRES_SLICE_MATCHED_GOLDEN")
    print(json.dumps(result, ensure_ascii=False, indent=2, default=str))


if __name__ == "__main__":
    main()
