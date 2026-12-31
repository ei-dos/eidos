"""Deterministic replay frames from already-persisted Moonphase lineage."""
from __future__ import annotations

import math
from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Mapping, Sequence

from eidos.pdm.catalog_matching import SEMANTIC_AGGREGATE_CROSSWALK_VERSIONS


@dataclass(frozen=True, slots=True)
class JourneyFrame:
    source_time_utc: datetime
    active_cell_count: int
    cell_values: tuple[tuple[str, float], ...]


@dataclass(frozen=True, slots=True)
class JourneyTimeline:
    frames: tuple[JourneyFrame, ...]
    unknown_time_count: int



def _utc(value: Any) -> datetime:
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("journey source times must be timezone-aware")
    return value.astimezone(timezone.utc)


def build_journey_timeline(snapshot: Any, events: Sequence[Mapping[str, Any]]) -> JourneyTimeline:
    """Group equal source instants and accumulate cell values without inference.

    ``events`` must come from the current tenant/selection/rights-fenced stored
    snapshot lineage. Unknown-time memberships are reported separately and are
    never assigned a replay position.
    """
    start, end = _utc(snapshot.start_utc), _utc(snapshot.end_utc)
    if end <= start:
        raise ValueError("journey snapshot period is invalid")
    grouped: dict[datetime, list[Mapping[str, Any]]] = defaultdict(list)
    unknown_count = 0
    seen_observations: set[tuple[str, str]] = set()
    for event in events:
        slot_id = event.get("slot_id")
        observation_id, evidence_id = event.get("observation_id"), event.get("evidence_id")
        state, instant = event.get("source_time_state"), event.get("source_time_utc")
        weight, similarity = event.get("membership_weight"), event.get("cosine_similarity")
        if (not isinstance(slot_id, str) or not slot_id
                or not isinstance(observation_id, str) or not observation_id
                or not isinstance(evidence_id, str) or not evidence_id):
            raise ValueError("journey lineage identity is invalid")
        identity = (slot_id, observation_id)
        if identity in seen_observations:
            raise ValueError("journey lineage contains duplicate cell observations")
        seen_observations.add(identity)
        if (isinstance(weight, bool) or not isinstance(weight, (int, float))
                or not math.isfinite(weight) or weight <= 0):
            raise ValueError("journey membership weight is invalid")
        if state == "unknown":
            if instant is not None:
                raise ValueError("unknown-time lineage must not include an instant")
            unknown_count += 1
            continue
        if state != "known":
            raise ValueError("journey time state is invalid")
        at = _utc(instant)
        if not start <= at < end:
            raise ValueError("journey evidence lies outside the current snapshot period")
        if snapshot.crosswalk_version in SEMANTIC_AGGREGATE_CROSSWALK_VERSIONS:
            if (isinstance(similarity, bool) or not isinstance(similarity, (int, float))
                    or not math.isfinite(similarity) or not 0 <= similarity <= 1):
                raise ValueError("journey similarity lineage is invalid")
        elif similarity is not None and (
            isinstance(similarity, bool) or not isinstance(similarity, (int, float))
            or not math.isfinite(similarity)
        ):
            raise ValueError("journey similarity lineage is invalid")
        grouped[at].append(event)

    totals: dict[str, float] = defaultdict(float)
    similarity_totals: dict[str, list[float]] = defaultdict(list)
    frames: list[JourneyFrame] = []
    current_values: dict[str, float] = {}
    semantic = snapshot.crosswalk_version in SEMANTIC_AGGREGATE_CROSSWALK_VERSIONS
    for instant in sorted(grouped):
        # The whole tie group is applied before emitting a frame, so replay never
        # invents an order between observations with equal source timestamps.
        changed: set[str] = set()
        for event in grouped[instant]:
            slot_id = event["slot_id"]
            totals[slot_id] += float(event["membership_weight"])
            if semantic:
                similarity_totals[slot_id].append(float(event["cosine_similarity"]))
            changed.add(slot_id)
        for slot_id in changed:
            if semantic:
                values = similarity_totals[slot_id]
                current_values[slot_id] = round(min(.99, sum(values) / len(values)), 4)
            else:
                weight = totals[slot_id]
                current_values[slot_id] = round(weight / (weight + 1.0), 4)
        cell_values = tuple(sorted(current_values.items()))
        frames.append(JourneyFrame(
            source_time_utc=instant,
            active_cell_count=len(totals),
            cell_values=cell_values,
        ))
    return JourneyTimeline(tuple(frames), unknown_count)
