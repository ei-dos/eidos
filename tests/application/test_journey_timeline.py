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
        {"slot_id": "axis/a", "observation_id": "o-a", "evidence_id": "e-a", "source_time_state": "known",
         "source_time_utc": first, "membership_weight": 1.0, "cosine_similarity": None},
        {"slot_id": "axis/b", "observation_id": "o-b", "evidence_id": "e-b", "source_time_state": "known",
         "source_time_utc": first, "membership_weight": 1.0, "cosine_similarity": None},
        {"slot_id": "axis/a", "observation_id": "o-c", "evidence_id": "e-c", "source_time_state": "unknown",
         "source_time_utc": None, "membership_weight": 1.0, "cosine_similarity": None},
        {"slot_id": "axis/a", "observation_id": "o-d", "evidence_id": "e-d", "source_time_state": "known",
         "source_time_utc": second, "membership_weight": 1.0, "cosine_similarity": None},
    )

    timeline = build_journey_timeline(snapshot, events)

    assert [frame.source_time_utc for frame in timeline.frames] == [first, second]
    assert timeline.unknown_time_count == 1
    assert timeline.frames[0].active_cell_count == 2
    assert timeline.frames[0].cell_values == (("axis/a", 0.5), ("axis/b", 0.5))
    assert timeline.frames[1].active_cell_count == 2
    assert timeline.frames[1].cell_values == (("axis/a", 0.6667), ("axis/b", 0.5))


def test_timeline_counts_distinct_observations_even_when_evidence_ids_repeat() -> None:
    instant = datetime(2026, 1, 1, 12, 0, tzinfo=timezone.utc)
    snapshot = SimpleNamespace(
        start_utc=datetime(2026, 1, 1, 0, 0, tzinfo=timezone.utc),
        end_utc=datetime(2026, 1, 2, 0, 0, tzinfo=timezone.utc),
        crosswalk_version="fixture-bridge-v1",
    )
    events = tuple({
        "slot_id": "axis/a", "observation_id": observation_id,
        "evidence_id": "same-evidence", "source_time_state": "known",
        "source_time_utc": instant, "membership_weight": 1.0,
        "cosine_similarity": None,
    } for observation_id in ("observation-one", "observation-two"))

    timeline = build_journey_timeline(snapshot, events)

    assert len(timeline.frames) == 1
    assert timeline.frames[0].cell_values == (("axis/a", 0.6667),)


def test_all_semantic_crosswalks_use_same_similarity_replay_contract():
    from eidos.pdm.catalog_matching import (
        MULTILINGUAL_SIMILARITY_CROSSWALK_VERSION,
        SEMANTIC_CROSSWALK_VERSION,
        SIMILARITY_CROSSWALK_VERSION,
        SINGLE_SIMILARITY_CROSSWALK_VERSION,
    )

    instant = datetime(2026, 1, 1, 12, tzinfo=timezone.utc)
    events = tuple({
        "slot_id": "meaning/a", "observation_id": f"o-{index}",
        "evidence_id": f"e-{index}", "source_time_state": "known",
        "source_time_utc": instant, "membership_weight": 1.0,
        "cosine_similarity": similarity,
    } for index, similarity in enumerate((0.2, 0.8)))
    for version in (
        SEMANTIC_CROSSWALK_VERSION, SINGLE_SIMILARITY_CROSSWALK_VERSION,
        SIMILARITY_CROSSWALK_VERSION, MULTILINGUAL_SIMILARITY_CROSSWALK_VERSION,
    ):
        snapshot = SimpleNamespace(
            start_utc=datetime(2026, 1, 1, tzinfo=timezone.utc),
            end_utc=datetime(2026, 1, 2, tzinfo=timezone.utc),
            crosswalk_version=version,
        )
        timeline = build_journey_timeline(snapshot, events)
        assert timeline.frames[0].cell_values == (("meaning/a", 0.5),)


def test_every_replay_frame_matches_independent_prefix_for_both_formula_families():
    from datetime import timedelta

    from eidos.pdm.catalog_matching import MULTILINGUAL_SIMILARITY_CROSSWALK_VERSION

    start = datetime(2026, 1, 1, tzinfo=timezone.utc)
    events = tuple({
        "slot_id": f"meaning/{i % 11}", "observation_id": f"o-{i}",
        "evidence_id": f"e-{i}", "source_time_state": "known",
        "source_time_utc": start + timedelta(minutes=i // 3),
        "membership_weight": (i % 7 + 1) / 7,
        "cosine_similarity": (i % 101) / 100,
    } for i in range(120))
    for version in ("fixture-bridge-v1", MULTILINGUAL_SIMILARITY_CROSSWALK_VERSION):
        snapshot = SimpleNamespace(
            start_utc=start, end_utc=start + timedelta(days=1),
            crosswalk_version=version,
        )
        timeline = build_journey_timeline(snapshot, events)
        for frame in timeline.frames:
            prefix = tuple(item for item in events if item["source_time_utc"] <= frame.source_time_utc)
            assert frame == build_journey_timeline(snapshot, prefix).frames[-1]
