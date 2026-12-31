from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

from eidos.application.expression_current import (
    build_expression_current,
    build_expression_journey,
)
from eidos.moonphase.expression_layout import expression_count


MEANING = "pdm:v0.7-m4/preferences/r01/m001"
START = datetime(2026, 1, 1, tzinfo=timezone.utc)
FIRST = datetime(2026, 1, 1, 12, tzinfo=timezone.utc)
SECOND = datetime(2026, 1, 2, 12, tzinfo=timezone.utc)


@pytest.fixture
def snapshot():
    return SimpleNamespace(
        start_utc=START,
        end_utc=datetime(2026, 1, 3, tzinfo=timezone.utc),
        cell_states=(SimpleNamespace(slot_id=MEANING),),
    )


def event(observation, evidence, instant, similarity):
    return {
        "slot_id": MEANING,
        "observation_id": observation,
        "evidence_id": evidence,
        "source_time_state": "known" if instant is not None else "unknown",
        "source_time_utc": instant,
        "cosine_similarity": similarity,
    }


def test_current_deduplicates_evidence_ids_for_frequency_and_mean(snapshot):
    result = build_expression_current(snapshot, (
        event("observation-one", "evidence-one", FIRST, 0.4),
        event("observation-two", "evidence-one", FIRST, 0.4),
        event("observation-three", "evidence-two", SECOND, 0.8),
    ))

    assert len(result.current) == 1
    assert result.current[0].active_count == 58
    assert result.current[0].brightness == 60
    assert result.current[0].evidence_count == 2


def test_triangular_frequency_matches_approved_sequence():
    assert [expression_count(n) for n in range(7)] == [0, 25, 58, 82, 94, 99, 100]


def test_journey_incrementally_counts_distinct_ids_and_final_matches_current(snapshot):
    events = (
        event("observation-one", "evidence-one", FIRST, 0.4),
        event("observation-two", "evidence-one", FIRST, 0.4),
        event("observation-three", "evidence-two", SECOND, 0.8),
        event("observation-four", "evidence-three", None, 0.2),
    )
    current = build_expression_current(snapshot, events)
    journey = build_expression_journey(snapshot, events)

    assert [frame.source_time_utc for frame in journey.frames] == [FIRST, SECOND, None]
    assert journey.frames[0].current[0].evidence_count == 1
    assert journey.frames[1].current[0].evidence_count == 2
    assert journey.layout_version == current.layout_version
    assert journey.frames[-1].current == current.current
    assert journey.frames[-1].final is True
    assert journey.unknown_time_evidence_count == 1


def test_conflicting_duplicate_evidence_lineage_fails_closed(snapshot):
    with pytest.raises(ValueError, match="conflicting expression lineage"):
        build_expression_current(snapshot, (
            event("observation-one", "same-evidence", FIRST, 0.4),
            event("observation-two", "same-evidence", SECOND, 0.4),
        ))


def test_incremental_journey_matches_independent_current_for_every_frame():
    from datetime import timedelta

    from eidos.moonphase.expression_layout import read_expression_layout

    meanings = read_expression_layout().meaning_ids[:12]
    snapshot = SimpleNamespace(
        start_utc=START,
        end_utc=START + timedelta(days=10),
        cell_states=tuple(SimpleNamespace(slot_id=meaning) for meaning in meanings),
    )
    events = tuple({
        **event(f"observation-{i}", f"evidence-{i}",
                START + timedelta(hours=i // 3) if i < 120 else None,
                (i % 101) / 100),
        "slot_id": meanings[i % len(meanings)],
    } for i in range(126))
    # A duplicate observation for one evidence ID cannot add another light.
    events += ({**events[3], "observation_id": "duplicate-observation"},)
    journey = build_expression_journey(snapshot, tuple(reversed(events)))
    for frame in journey.frames:
        prefix = tuple(item for item in events if frame.final or (
            item["source_time_utc"] is not None
            and item["source_time_utc"] <= frame.source_time_utc
        ))
        assert frame.current == build_expression_current(snapshot, prefix).current
    assert journey.frames[-1].final
    assert journey.unknown_time_evidence_count == 6
    # A cell not touched by the new time group keeps its immutable summary.
    previous = {cell.meaning_id: cell for cell in journey.frames[0].current}
    for cell in journey.frames[1].current:
        if cell.meaning_id in previous:
            assert cell is previous[cell.meaning_id]
