"""Pure aggregation for the owner-pinned urban expression layout."""
from __future__ import annotations

import math
from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime, timezone
from functools import lru_cache
from typing import Any, Mapping, Sequence

from eidos.moonphase.expression_layout import (
    expression_count,
    mean_similarity_brightness,
    read_expression_layout,
)


@dataclass(frozen=True, slots=True)
class ExpressionEvidence:
    meaning_id: str
    evidence_id: str
    similarity: float
    source_time_utc: datetime | None


@dataclass(frozen=True, slots=True)
class ExpressionCell:
    meaning_id: str
    active_count: int
    brightness: int
    evidence_count: int


@dataclass(frozen=True, slots=True)
class ExpressionCurrent:
    layout_version: str
    current: tuple[ExpressionCell, ...]
    unknown_time_evidence_count: int


@dataclass(frozen=True, slots=True)
class ExpressionFrame:
    source_time_utc: datetime | None
    current: tuple[ExpressionCell, ...]
    final: bool


@dataclass(frozen=True, slots=True)
class ExpressionJourney:
    layout_version: str
    frames: tuple[ExpressionFrame, ...]
    unknown_time_evidence_count: int


@lru_cache(maxsize=1)
def _layout_identity() -> tuple[str, frozenset[str]]:
    layout = read_expression_layout()
    return layout.version, frozenset(layout.meaning_ids)


def _utc(value: Any) -> datetime:
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("expression source times must be timezone-aware")
    return value.astimezone(timezone.utc)


def prepare_expression_evidence(
    snapshot: Any,
    events: Sequence[Mapping[str, Any]],
) -> tuple[str, tuple[ExpressionEvidence, ...], int]:
    """Validate and deduplicate already rights-fenced observation lineage by evidence ID."""
    start, end = _utc(snapshot.start_utc), _utc(snapshot.end_utc)
    if end <= start:
        raise ValueError("expression snapshot period is invalid")
    layout_version, approved_ids = _layout_identity()
    current_meanings = {cell.slot_id for cell in snapshot.cell_states}
    distinct: dict[tuple[str, str], ExpressionEvidence] = {}
    for event in events:
        meaning_id = event.get("slot_id")
        observation_id = event.get("observation_id")
        evidence_id = event.get("evidence_id")
        similarity = event.get("cosine_similarity")
        state = event.get("source_time_state")
        instant = event.get("source_time_utc")
        if (not isinstance(meaning_id, str) or meaning_id not in approved_ids
                or meaning_id not in current_meanings
                or not isinstance(observation_id, str) or not observation_id
                or not isinstance(evidence_id, str) or not evidence_id
                or isinstance(similarity, bool) or not isinstance(similarity, (int, float))
                or not math.isfinite(similarity) or not 0 <= similarity <= 1):
            raise ValueError("expression evidence is not an approved current meaning")
        if state == "known":
            at = _utc(instant)
            if not start <= at < end:
                raise ValueError("expression evidence lies outside the snapshot period")
        elif state == "unknown" and instant is None:
            at = None
        else:
            raise ValueError("expression evidence time state is invalid")
        record = ExpressionEvidence(meaning_id, evidence_id, float(similarity), at)
        identity = (meaning_id, evidence_id)
        previous = distinct.get(identity)
        if previous is not None and previous != record:
            raise ValueError("one evidence ID has conflicting expression lineage")
        distinct[identity] = record
    records = tuple(distinct[key] for key in sorted(distinct))
    return layout_version, records, sum(record.source_time_utc is None for record in records)


def expression_cell(meaning_id: str, similarities: Mapping[str, float]) -> ExpressionCell:
    """Project distinct evidence similarities to one fixed rank-prefix summary."""
    if not isinstance(meaning_id, str) or not meaning_id:
        raise ValueError("expression meaning ID is required")
    values = dict(similarities)
    return ExpressionCell(
        meaning_id=meaning_id,
        active_count=expression_count(len(values)),
        brightness=mean_similarity_brightness(values),
        evidence_count=len(values),
    )


def expression_cells(records: Sequence[ExpressionEvidence]) -> tuple[ExpressionCell, ...]:
    by_meaning: dict[str, dict[str, float]] = defaultdict(dict)
    for record in records:
        previous = by_meaning[record.meaning_id].get(record.evidence_id)
        if previous is not None and previous != record.similarity:
            raise ValueError("one evidence ID has conflicting expression similarities")
        by_meaning[record.meaning_id][record.evidence_id] = record.similarity
    return tuple(expression_cell(meaning_id, values)
                 for meaning_id, values in sorted(by_meaning.items()))


def build_expression_current(snapshot: Any, events: Sequence[Mapping[str, Any]]) -> ExpressionCurrent:
    """Compute current frequency and mean similarity from distinct authorized evidence IDs."""
    version, records, unknown_count = prepare_expression_evidence(snapshot, events)
    return ExpressionCurrent(version, expression_cells(records), unknown_count)


def build_expression_journey(snapshot: Any, events: Sequence[Mapping[str, Any]]) -> ExpressionJourney:
    """Accumulate distinct evidence by source time; unknown evidence is terminal."""
    version, records, unknown_count = prepare_expression_evidence(snapshot, events)
    known: dict[datetime, list[ExpressionEvidence]] = defaultdict(list)
    unknown: list[ExpressionEvidence] = []
    for record in records:
        if record.source_time_utc is None:
            unknown.append(record)
        else:
            known[record.source_time_utc].append(record)
    # Prepared records are unique by meaning/evidence. Update only the meanings
    # touched at each instant, reusing immutable summaries for every other cell.
    similarities: dict[str, dict[str, float]] = defaultdict(dict)
    current: dict[str, ExpressionCell] = {}
    frames: list[ExpressionFrame] = []

    def append_frame(instant: datetime | None, additions: Sequence[ExpressionEvidence]) -> None:
        changed: set[str] = set()
        for record in additions:
            similarities[record.meaning_id][record.evidence_id] = record.similarity
            changed.add(record.meaning_id)
        for meaning_id in changed:
            current[meaning_id] = expression_cell(meaning_id, similarities[meaning_id])
        frames.append(ExpressionFrame(
            instant, tuple(current[key] for key in sorted(current)), False,
        ))

    for instant in sorted(known):
        append_frame(instant, known[instant])
    if unknown:
        append_frame(None, unknown)
    if frames:
        last = frames[-1]
        frames[-1] = ExpressionFrame(last.source_time_utc, last.current, True)
    return ExpressionJourney(version, tuple(frames), unknown_count)
