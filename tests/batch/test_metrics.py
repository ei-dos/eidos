from __future__ import annotations

import json
import logging

import pytest

from eidos.batch.metrics import emit_batch_metric, sanitize_batch_metric


def test_metric_allowlist_removes_identifiers_records_secrets_and_messages(caplog) -> None:
    supplied = {
        "status": "failure",
        "count": 10,
        "duration_seconds": 0.25,
        "error_class": "PasswordError: do-not-log",
        "run_id": "airflow-run-private-id",
        "records": [{"record_id": "invented-sensitive-record", "secret": "fixture-secret"}],
        "token": "fixture-token",
    }

    with caplog.at_level(logging.INFO, logger="eidos.batch.metrics"):
        sanitized = sanitize_batch_metric(supplied)
        emitted = emit_batch_metric(
            status="failure", count=10, duration_seconds=0.25,
            error=RuntimeError("exception text must not be logged"),
        )

    assert set(sanitized) == {"status", "count", "duration_seconds", "error_class"}
    assert sanitized == {
        "status": "failure", "count": 10, "duration_seconds": 0.25,
        "error_class": "OtherError",
    }
    assert emitted["error_class"] == "RuntimeError"
    for forbidden in (
        "airflow-run-private-id", "invented-sensitive-record", "fixture-secret",
        "fixture-token", "do-not-log", "exception text must not be logged",
    ):
        assert forbidden not in caplog.text
    logged = caplog.text.split("eidos_batch_metric=", maxsplit=1)[1].strip()
    assert set(json.loads(logged)) == {"status", "count", "duration_seconds", "error_class"}


@pytest.mark.parametrize("count", [10, 100, 1000, 10000])
def test_synthetic_scale_counts_remain_allowlisted(count: int) -> None:
    metric = sanitize_batch_metric({
        "status": "success", "count": count, "duration_seconds": 1.0,
        "error_class": "must-be-removed", "raw_rows": [{"payload": "private"}],
    })

    assert metric == {
        "status": "success", "count": count, "duration_seconds": 1.0,
        "error_class": None,
    }


@pytest.mark.parametrize("metric", [
    {"status": "running", "count": 0, "duration_seconds": 1},
    {"status": "success", "count": True, "duration_seconds": 1},
    {"status": "success", "count": -1, "duration_seconds": 1},
    {"status": "success", "count": 1, "duration_seconds": float("nan")},
    {"status": "success", "count": 1, "duration_seconds": float("inf")},
    {"status": "success", "count": 1, "duration_seconds": -0.1},
])
def test_invalid_metric_values_fail_closed(metric: dict[str, object]) -> None:
    with pytest.raises(ValueError):
        sanitize_batch_metric(metric)
