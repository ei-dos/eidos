from __future__ import annotations

import unittest

from eidos.dataset.contracts import EvidencePurpose
from eidos.dataset.chunking import chunk_source_record
from eidos.dataset.sources import SourceMessage, SourceRecord


def _message(
    ordinal: int,
    role: str,
    text: str,
    *,
    locale: str | None = "en-US",
    source_time: str | None = None,
) -> SourceMessage:
    return SourceMessage(
        message_id=f"message-{ordinal}",
        content_part_id=f"content-{ordinal}",
        message_ordinal=ordinal,
        role=role,
        locale=locale,
        source_time=source_time,
        text=text,
    )


def _record(*messages: SourceMessage) -> SourceRecord:
    return SourceRecord(
        source_record_id="source-record-synthetic-1",
        conversation_group_id="conversation-group-synthetic-1",
        messages=messages,
    )


class DatasetChunkingTests(unittest.TestCase):
    def test_long_unicode_message_round_trips_across_bounded_codepoint_chunks(self) -> None:
        text = ("🙂e\u0301산책abc" * 1200) + "終"
        source = _record(_message(
            0, "user", text, locale="ko-KR", source_time="2025-02-03T09:15:00+09:00",
        ))

        chunks = chunk_source_record(source, len, max_tokens=4096)

        self.assertGreater(len(chunks), 1)
        self.assertEqual("".join(chunk.primary.text for chunk in chunks), text)
        self.assertEqual(
            [(chunk.primary.evidence.start_offset, chunk.primary.evidence.end_offset) for chunk in chunks],
            [
                (0, chunks[0].primary.evidence.end_offset),
                *[
                    (left.primary.evidence.end_offset, right.primary.evidence.end_offset)
                    for left, right in zip(chunks, chunks[1:])
                ],
            ],
        )
        for chunk in chunks:
            evidence = chunk.primary.evidence
            self.assertEqual(chunk.token_count, len(chunk.rendered_text))
            self.assertLessEqual(chunk.token_count, 4096)
            self.assertEqual(evidence.locator.source_record_id, source.source_record_id)
            self.assertEqual(evidence.locator.conversation_group_id, source.conversation_group_id)
            self.assertEqual(evidence.locator.message_id, "message-0")
            self.assertEqual(evidence.locator.content_part_id, "content-0")
            self.assertEqual(evidence.locator.role, "user")
            self.assertEqual(chunk.primary.locale, "ko-KR")
            self.assertEqual(evidence.locator.source_time, "2025-02-03T09:15:00+09:00")
            self.assertEqual(evidence.validate_against(text), chunk.primary.text)
            self.assertIs(evidence.purpose, EvidencePurpose.SUPPORTING)

    def test_adjacent_user_turns_are_overlapping_context_only_when_they_fit(self) -> None:
        source = _record(
            _message(0, "user", "Before", locale="en"),
            _message(1, "assistant", "x" * 30, locale="ko", source_time=None),
            _message(2, "user", "After", locale="fr"),
        )

        chunks = chunk_source_record(source, len, max_tokens=16)
        assistant_chunks = [chunk for chunk in chunks if chunk.primary.evidence.locator.message_id == "message-1"]

        self.assertGreater(len(assistant_chunks), 1)
        self.assertTrue(all(chunk.primary.context_only for chunk in assistant_chunks))
        self.assertTrue(all(
            chunk.primary.evidence.purpose is EvidencePurpose.CONTEXT_ONLY
            for chunk in assistant_chunks
        ))
        self.assertTrue(all(chunk.context for chunk in assistant_chunks))
        self.assertTrue(all(chunk.token_count <= 16 for chunk in assistant_chunks))
        self.assertTrue(all(span.context_only for chunk in assistant_chunks for span in chunk.context))
        self.assertTrue(all(span.evidence.purpose is EvidencePurpose.CONTEXT_ONLY for chunk in assistant_chunks for span in chunk.context))
        self.assertTrue(all(span.evidence.locator.role == "user" for chunk in assistant_chunks for span in chunk.context))
        self.assertEqual(
            [[span.locale for span in chunk.context] for chunk in assistant_chunks],
            [["en", "fr"]] * len(assistant_chunks),
        )
        source_text_by_id = {
            message.message_id: message.text for message in source.messages
        }
        self.assertEqual(
            [[span.text for span in chunk.context] for chunk in assistant_chunks],
            [["Before", "After"]] * len(assistant_chunks),
        )
        self.assertEqual(
            [chunk.primary.text for chunk in assistant_chunks],
            ["x" * 3] * 10,
        )
        self.assertEqual(
            [span.text for span in assistant_chunks[0].context],
            ["Before", "After"],
        )
        for chunk in assistant_chunks:
            self.assertEqual(chunk.rendered_text, f"Before\n{chunk.primary.text}\nAfter")
            self.assertEqual(chunk.token_count, len(chunk.rendered_text))
            self.assertIsNone(chunk.primary.evidence.locator.source_time)
            for span in chunk.context:
                self.assertEqual(
                    span.evidence.validate_against(source_text_by_id[span.evidence.locator.message_id]),
                    span.text,
                )

    def test_context_is_omitted_when_neighbouring_turn_cannot_fit(self) -> None:
        source = _record(
            _message(0, "user", "context " * 8),
            _message(1, "assistant", "abc"),
        )

        chunks = chunk_source_record(source, len, max_tokens=5)
        assistant_chunk = next(chunk for chunk in chunks if chunk.primary.evidence.locator.message_id == "message-1")

        self.assertEqual(assistant_chunk.primary.text, "abc")
        self.assertEqual(assistant_chunk.context, ())
        self.assertEqual(assistant_chunk.token_count, 3)

    def test_invalid_counter_and_limit_fail_with_stable_errors(self) -> None:
        source = _record(_message(0, "user", "a"))

        with self.assertRaisesRegex(ValueError, "^TOKEN_COUNTER_REQUIRED$"):
            chunk_source_record(source, None)  # type: ignore[arg-type]
        with self.assertRaisesRegex(ValueError, "^TOKEN_LIMIT_INVALID$"):
            chunk_source_record(source, len, max_tokens=4097)
        with self.assertRaisesRegex(ValueError, "^TOKEN_COUNT_INVALID$"):
            chunk_source_record(source, lambda _text: True)
        with self.assertRaisesRegex(ValueError, "^TOKEN_COUNT_FAILED$"):
            chunk_source_record(source, lambda _text: (_ for _ in ()).throw(RuntimeError("synthetic")))


if __name__ == "__main__":
    unittest.main()
