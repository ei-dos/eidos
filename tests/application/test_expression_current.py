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
    assert journey.frames[-1].current == current.current
    assert journey.frames[-1].final is True
    assert journey.unknown_time_evidence_count == 1


def test_conflicting_duplicate_evidence_lineage_fails_closed(snapshot):
    with pytest.raises(ValueError, match="conflicting expression lineage"):
        build_expression_current(snapshot, (
            event("observation-one", "same-evidence", FIRST, 0.4),
            event("observation-two", "same-evidence", SECOND, 0.4),
        ))
