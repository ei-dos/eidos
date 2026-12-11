from __future__ import annotations

import ast
from pathlib import Path

import pytest

from portfolio.kafka_synthetic.release import (
    RIGHTS_BASIS,
    delivery_plan,
    load_release,
    validate_events,
)

ROOT = Path(__file__).parents[2]
EXERCISE = ROOT / "portfolio" / "kafka_synthetic"


def test_frozen_release_digest_rights_and_event_ids_are_valid() -> None:
    manifest, events = load_release()

    assert manifest["author"] == "EIDOS"
    assert manifest["rights_basis"] == RIGHTS_BASIS
    assert len(events) == manifest["event_count"] == 3
    assert len({event["event_id"] for event in events}) == 3
    assert {event["source_id"] for event in events} == {manifest["release_id"]}


def test_delivery_plan_is_repeatable_and_exercises_order_duplicate_and_restart_gap() -> None:
    _, events = load_release()

    plan = delivery_plan(events)
    assert [event["sequence"] for event in plan] == [2, 1, 3, 2]
    assert plan[0] == plan[3]


def test_release_rejects_fictional_rights_or_duplicate_event_ids() -> None:
    _, events = load_release()
    wrong_rights = [dict(event) for event in events]
    wrong_rights[0]["rights_basis"] = "unverified license"
    with pytest.raises(ValueError, match="provenance"):
        validate_events(wrong_rights, "eidos-synthetic-release-01")

    duplicate_id = [dict(event) for event in events]
    duplicate_id[1]["event_id"] = duplicate_id[0]["event_id"]
    with pytest.raises(ValueError, match="IDs must be unique"):
        validate_events(duplicate_id, "eidos-synthetic-release-01")


def test_compose_is_private_and_has_no_product_or_connector_dependency() -> None:
    compose = (EXERCISE / "compose.yaml").read_text(encoding="utf-8")
    assert "apache/kafka:4.1.2@sha256:" in compose
    assert "postgres:17.6-alpine@sha256:" in compose
    assert "internal: true" in compose
    assert "ports:" not in compose
    assert "baseline_data:" in compose and "sink_data:" in compose and "kafka_data:" in compose

    imported = set()
    for source in EXERCISE.glob("*.py"):
        tree = ast.parse(source.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                imported.update(alias.name.split(".")[0] for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module:
                imported.add(node.module.split(".")[0])
    assert "eidos" not in imported
    assert "connect" not in imported
