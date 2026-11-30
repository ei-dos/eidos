"""Pure mapping from the approved synthetic source shape to v0.6 corpus records.

These records are conditional synthetic candidates. They are not retrieval
results, evaluation evidence, or an M6 quality claim.
"""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
from typing import Literal

from eidos.dataset.contracts import SourceLocator
from eidos.dataset.sources import SourceMessage, SourceRecord


CORPUS_RECORD_SCHEMA_VERSION = "eidos.v06.corpus-record.v1"
CorpusCandidateStatus = Literal["synthetic_conditional"]
CorpusSourceTimeStatus = Literal["provided", "unknown"]


@dataclass(frozen=True, slots=True)
class CorpusSourceSpan:
    """A half-open code-point span over the exact, unmodified source text."""

    start_offset: int
    end_offset: int
    text_sha256: str


@dataclass(frozen=True, slots=True)
class CorpusRecord:
    """One source message represented as a conditional synthetic corpus row."""

    corpus_record_id: str
    schema_version: str
    candidate_status: CorpusCandidateStatus
    source_locator: SourceLocator
    source_time_status: CorpusSourceTimeStatus
    text: str
    source_span: CorpusSourceSpan


def _record_id(source_record: SourceRecord, message: SourceMessage, text_sha256: str) -> str:
    identity = json.dumps(
        [
            CORPUS_RECORD_SCHEMA_VERSION,
            source_record.source_record_id,
            source_record.conversation_group_id,
            message.message_id,
            message.content_part_id,
            text_sha256,
        ],
        ensure_ascii=False,
        separators=(",", ":"),
    ).encode("utf-8")
    return "v06c_" + hashlib.sha256(identity).hexdigest()


def map_synthetic_source_record(source_record: SourceRecord) -> tuple[CorpusRecord, ...]:
    """Map every message to one full-message record without altering its text.

    The mapper preserves message order, role, source locator, and nullable
    source time. Offsets count Unicode code points and cover the full message.
    It performs no retrieval, filtering, labeling, or quality evaluation.
    """
    if not isinstance(source_record, SourceRecord):
        raise ValueError("SOURCE_RECORD_REQUIRED")
    if not source_record.messages:
        raise ValueError("SOURCE_MESSAGES_REQUIRED")

    records: list[CorpusRecord] = []
    for expected_ordinal, message in enumerate(source_record.messages):
        if (
            not isinstance(message, SourceMessage)
            or message.message_ordinal != expected_ordinal
            or not isinstance(message.text, str)
        ):
            raise ValueError("SOURCE_MESSAGE_INVALID")

        locator = SourceLocator(
            source_record_id=source_record.source_record_id,
            conversation_group_id=source_record.conversation_group_id,
            message_id=message.message_id,
            content_part_id=message.content_part_id,
            message_ordinal=message.message_ordinal,
            role=message.role,
            source_time=message.source_time,
        )
        text_bytes = message.text.encode("utf-8")
        text_sha256 = hashlib.sha256(text_bytes).hexdigest()
        records.append(CorpusRecord(
            corpus_record_id=_record_id(source_record, message, text_sha256),
            schema_version=CORPUS_RECORD_SCHEMA_VERSION,
            candidate_status="synthetic_conditional",
            source_locator=locator,
            source_time_status="provided" if message.source_time is not None else "unknown",
            text=message.text,
            source_span=CorpusSourceSpan(
                start_offset=0,
                end_offset=len(message.text),
                text_sha256=text_sha256,
            ),
        ))
    return tuple(records)
