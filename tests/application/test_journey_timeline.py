from datetime import datetime, timezone
from types import SimpleNamespace

from eidos.application.journey_timeline import build_journey_timeline


def test_timeline_groups_tied_source_times_and_keeps_unknown_time_out_of_replay() -> None:
    first = datetime(2026, 1, 1, 12, 0, tzinfo=timezone.utc)
    second = datetime(2026, 1, 3, 9, 30, tzinfo=timezone.utc)
    snapshot = SimpleNamespace(
        start_utc=datetime(2026, 1, 1, 0, 0, tzinfo=timezone.utc),
        end_utc=datetime(2026, 1, 4, 0, 0, tzinfo=timezone.utc),
        crosswalk_version="fixture-bridge-v1",
    )
    events = (
        {"slot_id": "axis/a", "evidence_id": "e-a", "source_time_state": "known",
         "source_time_utc": first, "membership_weight": 1.0, "cosine_similarity": None},
        {"slot_id": "axis/b", "evidence_id": "e-b", "source_time_state": "known",
         "source_time_utc": first, "membership_weight": 1.0, "cosine_similarity": None},
        {"slot_id": "axis/a", "evidence_id": "e-c", "source_time_state": "unknown",
         "source_time_utc": None, "membership_weight": 1.0, "cosine_similarity": None},
        {"slot_id": "axis/a", "evidence_id": "e-d", "source_time_state": "known",
         "source_time_utc": second, "membership_weight": 1.0, "cosine_similarity": None},
    )

    timeline = build_journey_timeline(snapshot, events)

    assert [frame.source_time_utc for frame in timeline.frames] == [first, second]
    assert timeline.unknown_time_count == 1
    assert timeline.frames[0].active_cell_count == 2
    assert timeline.frames[0].cell_values == (("axis/a", 0.5), ("axis/b", 0.5))
    assert timeline.frames[1].active_cell_count == 2
    assert timeline.frames[1].cell_values == (("axis/a", 0.6667), ("axis/b", 0.5))
