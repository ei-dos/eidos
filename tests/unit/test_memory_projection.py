from __future__ import annotations

import unittest

from eidos.memory import project_timeline, retrieve_observations


def event_time(kind: str, start: str | None, precision: str, source_expression: str) -> dict:
    return {
        "kind": kind,
        "start": start,
        "end": None,
        "precision": precision,
        "source_expression": source_expression,
    }


def exploration_record(
    candidate_id: str,
    time: dict | None,
    claim: str,
    *,
    dimension: str = "goals_aspirations",
    annotations: list[dict] | None = None,
    evidence_spans: list[dict] | None = None,
    source_messages: list[dict] | None = None,
) -> dict:
    return {
        "candidate": {
            "observation_candidate_id": candidate_id,
            "dimension_id": dimension,
            "claim": claim,
            "event_time": time,
            "created_at": "2025-01-01T00:00:00Z",
        },
        "evidence_spans": evidence_spans or [],
        "source_messages": source_messages or [],
        "source_import_time": {
            "observed_at": "2025-02-01T00:00:00Z",
            "recorded_at": "2025-02-02T00:00:00Z",
        },
        "annotations": annotations or [],
    }


class MemoryProjectionTests(unittest.TestCase):
    def test_retrieval_filters_dimension_and_searches_annotation_text(self):
        records = [
            exploration_record(
                "c-goal",
                None,
                "Plan a trip",
                annotations=[
                    {
                        "user_annotation_id": "a-goal",
                        "observation_candidate_id": "c-goal",
                        "revision": 1,
                        "edited_claim": "A quiet trip with friends",
                        "interpretation": None,
                        "evidence_span_ids": [],
                    }
                ],
                source_messages=[
                    {
                        "message_id": "m-goal",
                        "content_parts": [
                            {"type": "text", "text": "I want a quiet morning walk."}
                        ],
                    }
                ],
            ),
            exploration_record(
                "c-value", None, "Prioritize family", dimension="core_values"
            ),
        ]

        results = retrieve_observations(
            records, dimension_id="goals_aspirations", query="QUIET"
        )

        self.assertEqual(
            [item["candidate"]["observation_candidate_id"] for item in results],
            ["c-goal"],
        )
        self.assertEqual(
            results[0]["annotations"][0]["edited_claim"], "A quiet trip with friends"
        )
        source_match = retrieve_observations(
            records, dimension_id="goals_aspirations", query="MORNING WALK"
        )
        self.assertEqual(len(source_match), 1)

    def test_timeline_orders_by_candidate_time_without_substituting_source_time(self):
        old = exploration_record(
            "c-old",
            event_time("date", "2022-05-01", "day", "May 2022"),
            "Travel alone",
        )
        new = exploration_record(
            "c-new",
            event_time("period", "2024-01-01", "year", "2024"),
            "Travel with friends",
        )
        unknown = exploration_record(
            "c-unknown",
            event_time("unknown", None, "unknown", "during school"),
            "Travel someday",
            source_messages=[
                {
                    "message_id": "m-unknown",
                    "event_time": event_time("date", "2020-01-01", "day", "in 2020"),
                    "observed_at": "2025-02-01T00:00:00Z",
                    "recorded_at": "2025-02-02T00:00:00Z",
                }
            ],
        )

        results = project_timeline([unknown, new, old])

        self.assertEqual(
            [item["candidate"]["observation_candidate_id"] for item in results],
            ["c-old", "c-new", "c-unknown"],
        )
        self.assertIsNone(results[-1]["candidate"]["event_time"]["start"])
        self.assertEqual(
            results[-1]["source_messages"][0]["event_time"]["start"], "2020-01-01"
        )

    def test_annotation_evidence_is_explicit_and_bundle_is_not_mutated(self):
        record = exploration_record(
            "c1",
            event_time("instant", "2024-02-03T10:00:00Z", "second", "yesterday"),
            "I like to travel",
            evidence_spans=[
                {
                    "evidence_span_id": "e1",
                    "observation_candidate_id": "c1",
                    "message_id": "m1",
                },
                {
                    "evidence_span_id": "e2",
                    "observation_candidate_id": "c1",
                    "message_id": "m2",
                },
            ],
            annotations=[
                {
                    "user_annotation_id": "a1",
                    "observation_candidate_id": "c1",
                    "revision": 1,
                    "action": "edit",
                    "edited_claim": "I like local travel",
                    "interpretation": None,
                    "evidence_span_ids": ["e2"],
                }
            ],
        )

        result = project_timeline([record])[0]

        self.assertEqual(
            [span["evidence_span_id"] for span in result["evidence_spans"]],
            ["e1", "e2"],
        )
        self.assertEqual(
            record["annotations"][0]["evidence_span_ids"], ["e2"]
        )
        self.assertEqual(result["candidate"], record["candidate"])
        self.assertIsNot(result, record)


if __name__ == "__main__":
    unittest.main()
