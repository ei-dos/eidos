"""Frozen, self-authored synthetic publication events."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

FIXTURE_DIR = Path(__file__).parent / "fixtures"
EVENT_PATH = FIXTURE_DIR / "release.jsonl"
MANIFEST_PATH = FIXTURE_DIR / "release.manifest.json"
RIGHTS_BASIS = (
    "Self-authored invented fixture; no third-party or personal content; "
    "local demonstration only."
)


def load_release() -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Load and verify the frozen release before any side effect."""
    manifest = json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))
    payload = EVENT_PATH.read_bytes()
    if manifest["fixture"] != EVENT_PATH.name:
        raise ValueError("manifest fixture path does not match")
    if manifest["author"] != "EIDOS" or manifest["rights_basis"] != RIGHTS_BASIS:
        raise ValueError("release provenance is not the approved synthetic basis")
    if manifest["size_bytes"] != len(payload):
        raise ValueError("release size does not match frozen manifest")
    digest = hashlib.sha256(payload).hexdigest()
    if manifest["sha256"] != digest:
        raise ValueError("release digest does not match frozen manifest")
    events = [json.loads(line) for line in payload.decode("utf-8").splitlines()]
    if len(events) != manifest["event_count"]:
        raise ValueError("release event count does not match frozen manifest")
    validate_events(events, manifest["release_id"])
    return manifest, events


def validate_events(events: list[dict[str, Any]], release_id: str) -> None:
    if not events:
        raise ValueError("release is empty")
    event_ids: set[str] = set()
    sequences: set[tuple[str, int]] = set()
    for event in events:
        required = {
            "author",
            "event_id",
            "event_type",
            "object_id",
            "published_at",
            "rights_basis",
            "sequence",
            "source_id",
            "title",
            "version",
        }
        if set(event) != required:
            raise ValueError("event fields do not match the synthetic publication schema")
        if event["author"] != "EIDOS" or event["rights_basis"] != RIGHTS_BASIS:
            raise ValueError("event provenance is not the approved synthetic basis")
        if not event["event_id"].startswith("eidos-synthetic-pub-"):
            raise ValueError("event ID is outside the invented synthetic namespace")
        if event["source_id"] != release_id:
            raise ValueError("source ID does not match release ID")
        if event["event_id"] in event_ids:
            raise ValueError("release event IDs must be unique")
        key = (event["object_id"], event["sequence"])
        if key in sequences:
            raise ValueError("release event sequences must be unique per object")
        if not isinstance(event["sequence"], int) or event["sequence"] < 1:
            raise ValueError("event sequence must be a positive integer")
        event_ids.add(event["event_id"])
        sequences.add(key)
    grouped: dict[str, list[int]] = {}
    for obj, sequence in sequences:
        grouped.setdefault(obj, []).append(sequence)
    if any(sorted(values) != list(range(1, len(values) + 1)) for values in grouped.values()):
        raise ValueError("each object sequence must be contiguous starting at one")


def delivery_plan(events: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """A fixed disorder and duplicate pattern, stable across runs."""
    by_sequence = {event["sequence"]: event for event in events}
    if set(by_sequence) != {1, 2, 3}:
        raise ValueError("the published recovery scenario requires sequences 1, 2, 3")
    return [by_sequence[2], by_sequence[1], by_sequence[3], by_sequence[2]]
