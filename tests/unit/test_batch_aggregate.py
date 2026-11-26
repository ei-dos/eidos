from __future__ import annotations

from dataclasses import dataclass
import json
import unittest

from eidos.batch.aggregate import ARTIFACT_SCHEMA_VERSION, aggregate_release


@dataclass(frozen=True)
class SyntheticRecord:
    message_id: str
    role: str
    text: str
    locale: str | None = None
    event_time: dict | None = None


@dataclass(frozen=True)
class SyntheticRelease:
    release_id: str
    source_sha256: str
    transform_version: str
    records: tuple[SyntheticRecord, ...]


class BatchAggregateTests(unittest.TestCase):
    def test_aggregates_role_locale_and_time_without_source_content(self) -> None:
        release = SyntheticRelease(
            release_id="synthetic-release-v1",
            source_sha256="a" * 64,
            transform_version="synthetic-transform-v1",
            records=(
                SyntheticRecord(
                    message_id="private-message-id-1",
                    role="user",
                    text="Private source text must not be copied.",
                    locale="en",
                    event_time={"kind": "date", "start": "2026-01-01"},
                ),
                SyntheticRecord(
                    message_id="private-message-id-2",
                    role="assistant",
                    text="Another private source string.",
                    event_time={"kind": "unknown"},
                ),
                SyntheticRecord(
                    message_id="private-message-id-3",
                    role="user",
                    text="Third source string.",
                    locale="ko",
                ),
            ),
        )

        result = aggregate_release(release)

        self.assertEqual(result, {
            "artifact_schema_version": ARTIFACT_SCHEMA_VERSION,
            "release_id": "synthetic-release-v1",
            "source_sha256": "a" * 64,
            "record_count": 3,
            "messages_by_role": {"assistant": 1, "user": 2},
            "messages_by_locale": {"en": 1, "ko": 1, "unknown": 1},
            "messages_by_time_status": {"known": 1, "unknown": 2},
        })
        serialized = json.dumps(result, sort_keys=True)
        for secret in (
            "private-message-id-1",
            "private-message-id-2",
            "private-message-id-3",
            "Private source text must not be copied.",
            "Another private source string.",
            "Third source string.",
        ):
            self.assertNotIn(secret, serialized)

    def test_empty_release_has_stable_zero_counts(self) -> None:
        release = SyntheticRelease(
            release_id="empty-synthetic-release",
            source_sha256="b" * 64,
            transform_version="synthetic-transform-v1",
            records=(),
        )

        result = aggregate_release(release)

        self.assertEqual(result["record_count"], 0)
        self.assertEqual(result["messages_by_role"], {})
        self.assertEqual(result["messages_by_locale"], {})
        self.assertEqual(result["messages_by_time_status"], {"known": 0, "unknown": 0})

    def test_invalid_event_time_fails_closed(self) -> None:
        release = SyntheticRelease(
            release_id="synthetic-release-v1",
            source_sha256="c" * 64,
            transform_version="synthetic-transform-v1",
            records=(SyntheticRecord(
                message_id="private-message-id",
                role="user",
                text="Private source text.",
                event_time={"kind": "unrecognized"},
            ),),
        )

        with self.assertRaisesRegex(ValueError, "INVALID_EVENT_TIME_KIND"):
            aggregate_release(release)


if __name__ == "__main__":
    unittest.main()
