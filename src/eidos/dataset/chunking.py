"""Evidence-preserving, message-aware chunking for normalized source records."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
import hashlib

from eidos.dataset.contracts import EvidencePurpose, SourceEvidence, SourceLocator
from eidos.dataset.sources import SourceMessage, SourceRecord


MAX_CHUNK_TOKENS = 4096
_CONTEXT_SEPARATOR = "\n"
_ALLOWED_ROLES = frozenset({"user", "assistant", "system", "developer", "tool"})


@dataclass(frozen=True, slots=True)
class ChunkSpan:
    """Exact source text and locator for a primary or context-only span."""

    evidence: SourceEvidence
    text: str
    locale: str | None
    context_only: bool


@dataclass(frozen=True, slots=True)
class SourceChunk:
    """One bounded primary source span with optional adjacent user context."""

    source_record_id: str
    conversation_group_id: str
    chunk_index: int
    primary: ChunkSpan
    context: tuple[ChunkSpan, ...]
    token_count: int

    @property
    def rendered_text(self) -> str:
        """Return source text in conversation order, separated without rewriting it."""
        parts = sorted((*self.context, self.primary), key=lambda part: part.evidence.locator.message_ordinal)
        return _CONTEXT_SEPARATOR.join(part.text for part in parts)


def chunk_source_record(
    record: SourceRecord,
    token_counter: Callable[[str], int],
    *,
    max_tokens: int = MAX_CHUNK_TOKENS,
) -> tuple[SourceChunk, ...]:
    """Split each message into exact code-point spans and attach fitting user context.

    ``token_counter`` must be deterministic and prefix-monotone: appending text
    must not reduce the reported token count. This lets the splitter find the
    largest fitting source prefix without assuming a tokenizer implementation.
    The combined rendered text, including context and separators, never exceeds
    ``max_tokens``. Adjacent user messages are context only and never primary
    evidence for another message's chunk.
    """
    if not isinstance(record, SourceRecord):
        raise ValueError("SOURCE_RECORD_REQUIRED")
    if not callable(token_counter):
        raise ValueError("TOKEN_COUNTER_REQUIRED")
    if (
        not isinstance(max_tokens, int)
        or isinstance(max_tokens, bool)
        or not 1 <= max_tokens <= MAX_CHUNK_TOKENS
    ):
        raise ValueError("TOKEN_LIMIT_INVALID")
    _validate_record(record)

    chunks: list[SourceChunk] = []
    for message in record.messages:
        text = message.text
        if not text:
            raise ValueError("SOURCE_MESSAGE_TEXT_EMPTY")
        start = 0
        while start < len(text):
            context = _fitting_adjacent_user_context(
                record, message, text[start], token_counter, max_tokens,
            )
            end = _largest_fitting_end(
                text, start, message.message_ordinal, context, token_counter, max_tokens,
            )
            primary = _make_span(record, message, start, end, context_only=False)
            rendered_text = _render_spans(primary, context)
            chunks.append(SourceChunk(
                source_record_id=record.source_record_id,
                conversation_group_id=record.conversation_group_id,
                chunk_index=len(chunks),
                primary=primary,
                context=context,
                token_count=_count_tokens(token_counter, rendered_text),
            ))
            start = end
    return tuple(chunks)


def _validate_record(record: SourceRecord) -> None:
    if (
        not isinstance(record.source_record_id, str)
        or not record.source_record_id
        or not isinstance(record.conversation_group_id, str)
        or not record.conversation_group_id
        or not isinstance(record.messages, tuple)
        or not record.messages
    ):
        raise ValueError("SOURCE_RECORD_INVALID")
    for ordinal, message in enumerate(record.messages):
        if (
            not isinstance(message, SourceMessage)
            or not isinstance(message.message_ordinal, int)
            or isinstance(message.message_ordinal, bool)
            or message.message_ordinal != ordinal
            or not isinstance(message.text, str)
            or message.role not in _ALLOWED_ROLES
            or not isinstance(message.message_id, str)
            or not message.message_id
            or not isinstance(message.content_part_id, str)
            or not message.content_part_id
            or (message.locale is not None and not isinstance(message.locale, str))
            or (message.source_time is not None and not isinstance(message.source_time, str))
        ):
            raise ValueError("SOURCE_MESSAGE_INVALID")


def _largest_fitting_end(
    text: str,
    start: int,
    message_ordinal: int,
    context: tuple[ChunkSpan, ...],
    token_counter: Callable[[str], int],
    max_tokens: int,
) -> int:
    if _count_tokens(
        token_counter, _render_text(text[start:], message_ordinal, context),
    ) <= max_tokens:
        return len(text)
    low, high = start + 1, len(text)
    best = start
    while low <= high:
        middle = (low + high) // 2
        rendered = _render_text(text[start:middle], message_ordinal, context)
        if _count_tokens(token_counter, rendered) <= max_tokens:
            best = middle
            low = middle + 1
        else:
            high = middle - 1
    if best == start:
        raise ValueError("TOKEN_LIMIT_TOO_SMALL_FOR_SOURCE_CODEPOINT")
    return best


def _fitting_adjacent_user_context(
    record: SourceRecord,
    message: SourceMessage,
    first_primary_codepoint: str,
    token_counter: Callable[[str], int],
    max_tokens: int,
) -> tuple[ChunkSpan, ...]:
    neighbors = [
        candidate for candidate in record.messages
        if candidate.role == "user"
        and candidate.message_id != message.message_id
        and candidate.text
        and (
            candidate.message_ordinal < message.message_ordinal
            or candidate.message_ordinal > message.message_ordinal
        )
    ]
    if not neighbors:
        return ()
    previous = [item for item in neighbors if item.message_ordinal < message.message_ordinal]
    following = [item for item in neighbors if item.message_ordinal > message.message_ordinal]
    adjacent = []
    if previous:
        adjacent.append(previous[-1])
    if following:
        adjacent.append(following[0])
    adjacent.sort(key=lambda item: item.message_ordinal)

    selected: list[ChunkSpan] = []
    for neighbor in adjacent:
        context_span = _make_span(record, neighbor, 0, len(neighbor.text), context_only=True)
        candidate_context = tuple(sorted(
            (*selected, context_span), key=lambda item: item.evidence.locator.message_ordinal,
        ))
        if _count_tokens(
            token_counter,
            _render_text(first_primary_codepoint, message.message_ordinal, candidate_context),
        ) <= max_tokens:
            selected.append(context_span)
    return tuple(sorted(selected, key=lambda item: item.evidence.locator.message_ordinal))


def _make_span(
    record: SourceRecord,
    message: SourceMessage,
    start: int,
    end: int,
    *,
    context_only: bool,
) -> ChunkSpan:
    text = message.text[start:end]
    context_only = context_only or message.role != "user"
    evidence = SourceEvidence(
        locator=SourceLocator(
            source_record_id=record.source_record_id,
            conversation_group_id=record.conversation_group_id,
            message_id=message.message_id,
            content_part_id=message.content_part_id,
            message_ordinal=message.message_ordinal,
            role=message.role,
            source_time=message.source_time,
        ),
        start_offset=start,
        end_offset=end,
        source_text_sha256=_sha256(message.text),
        span_sha256=_sha256(text),
        purpose=EvidencePurpose.CONTEXT_ONLY if context_only else EvidencePurpose.SUPPORTING,
    )
    return ChunkSpan(
        evidence=evidence,
        text=text,
        locale=message.locale,
        context_only=context_only,
    )


def _render_spans(primary: ChunkSpan, context: tuple[ChunkSpan, ...]) -> str:
    return _render_text(primary.text, primary.evidence.locator.message_ordinal, context)


def _render_text(primary_text: str, primary_ordinal: int, context: tuple[ChunkSpan, ...]) -> str:
    parts = [
        (part.evidence.locator.message_ordinal, part.text)
        for part in context
    ]
    parts.append((primary_ordinal, primary_text))
    parts.sort(key=lambda item: item[0])
    return _CONTEXT_SEPARATOR.join(text for _ordinal, text in parts)


def _count_tokens(token_counter: Callable[[str], int], text: str) -> int:
    try:
        count = token_counter(text)
    except Exception:
        raise ValueError("TOKEN_COUNT_FAILED") from None
    if not isinstance(count, int) or isinstance(count, bool) or count < 0:
        raise ValueError("TOKEN_COUNT_INVALID")
    return count


def _sha256(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()
