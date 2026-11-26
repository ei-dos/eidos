"""Run the local synthetic v0.1 demo without printing conversation content."""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import sys
from datetime import timedelta
from typing import Any

from eidos.storage import CanonicalStorage, RetryPolicy
from eidos.storage.demo_sandbox import _validate_demo_database_url, reset_demo_database
from eidos.storage.migrations import apply_migrations
from eidos.worker.persisted_synthetic_pipeline import process_and_persist_synthetic_fixture


ROOT = Path(__file__).resolve().parents[1]
FIXTURE_PATH = ROOT / "evals" / "fixtures" / "vertical-slice-synthetic-v1.json"
WORKER_ID = "eidos-v01-demo"


def _database_url() -> str:
    value = os.environ.get("EIDOS_DEMO_DATABASE_URL")
    if not value:
        raise ValueError("DEMO_DATABASE_URL_REQUIRED")
    _validate_demo_database_url(value)
    return value


def _load_fixture() -> tuple[dict[str, Any], bytes]:
    fixture = json.loads(FIXTURE_PATH.read_text(encoding="utf-8"))
    source_bytes = (FIXTURE_PATH.parent / fixture["source_file"]).read_bytes()
    fixture["source_data"] = json.loads(source_bytes)
    return fixture, source_bytes


def _safe_status(storage: CanonicalStorage, fixture: dict[str, Any]) -> dict[str, Any]:
    context = fixture["import_context"]
    status = storage.get_import_status(context["user_id"], context["source_import_id"])
    if status is None:
        return {"status": "not_found"}
    return {
        "status": status["status"],
        "counts": status["counts"],
        "job_state_counts": status["job_state_counts"],
        "safe_error_categories": status["safe_error_categories"],
    }


def run_demo() -> dict[str, Any]:
    database_url = _database_url()
    apply_migrations(database_url)
    fixture, source_bytes = _load_fixture()
    storage = CanonicalStorage(database_url)
    result = process_and_persist_synthetic_fixture(
        fixture,
        source_bytes,
        storage,
        worker_id=WORKER_ID,
        lease_duration=timedelta(seconds=60),
        retry_policy=RetryPolicy(
            max_attempts=6,
            base_delay=timedelta(seconds=1),
            max_delay=timedelta(seconds=4),
        ),
    )
    summary = _safe_status(storage, fixture)
    summary["status"] = result["source_import"]["status"] if summary["status"] == "not_found" else summary["status"]
    summary["error_categories"] = []
    return summary


def inspect_status() -> dict[str, Any]:
    _database_url()
    fixture, _source_bytes = _load_fixture()
    return _safe_status(CanonicalStorage(_database_url()), fixture)


def reset_demo() -> dict[str, Any]:
    return reset_demo_database(_database_url())


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("inject", "status", "reset"))
    args = parser.parse_args(argv)
    try:
        result = {
            "inject": run_demo,
            "status": inspect_status,
            "reset": reset_demo,
        }[args.command]()
        print(json.dumps(result, sort_keys=True))
        return 0
    except Exception:
        print(json.dumps({"status": "error", "error": "demo_operation_failed"}, sort_keys=True))
        return 1


if __name__ == "__main__":
    sys.exit(main())
