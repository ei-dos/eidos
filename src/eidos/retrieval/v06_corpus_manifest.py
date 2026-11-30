"""Deterministic manifests for conditional synthetic v0.6 corpus candidates."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
import hashlib
import json
from typing import Literal

from eidos.dataset.contracts import SourceLocator
from eidos.retrieval.v06_corpus import (
    CORPUS_RECORD_SCHEMA_VERSION,
    CorpusRecord,
    CorpusSourceSpan,
)


CORPUS_MANIFEST_SCHEMA_VERSION = "eidos.v06.corpus-manifest.v1"
CorpusManifestStatus = Literal["synthetic_conditional"]


class CorpusManifestError(ValueError):
    """Content-free manifest construction or rebuild failure."""

    def __init__(self, code: str) -> None:
        self.code = code
        super().__init__(code)


@dataclass(frozen=True, slots=True)
class CorpusManifestEntry:
    """Content-free lineage and digest record for one source message."""

    corpus_record_id: str
    corpus_record_schema_version: str
    candidate_status: str
    source_record_id: str
    conversation_group_id: str
    message_id: str
    content_part_id: str
    message_ordinal: int
    role: str
    source_time: str | None
    source_time_status: str
    start_offset: int
    end_offset: int
    source_text_sha256: str
    source_span_sha256: str


@dataclass(frozen=True, slots=True)
class SyntheticCorpusManifest:
    """Canonical manifest bytes and digest for a conditional synthetic corpus."""

    schema_version: str
    status: CorpusManifestStatus
    entries: tuple[CorpusManifestEntry, ...]
    canonical_bytes: bytes
    sha256: str


@dataclass(frozen=True, slots=True)
class CorpusManifestRebuild:
    """Rebuilt manifest and whether its canonical content changed."""

    manifest: SyntheticCorpusManifest
    changed: bool
    previous_sha256: str


def _entry(record: CorpusRecord) -> CorpusManifestEntry:
    if not isinstance(record, CorpusRecord):
        raise CorpusManifestError("CORPUS_RECORD_REQUIRED")
    if not _nonempty_utf8(record.corpus_record_id):
        raise CorpusManifestError("CORPUS_RECORD_ID_INVALID")
    if (
        record.schema_version != CORPUS_RECORD_SCHEMA_VERSION
        or record.candidate_status != "synthetic_conditional"
        or not isinstance(record.source_time_status, str)
        or record.source_time_status not in {"provided", "unknown"}
    ):
        raise CorpusManifestError("CORPUS_RECORD_NOT_CONDITIONAL_SYNTHETIC")
    if not isinstance(record.source_locator, SourceLocator):
        raise CorpusManifestError("CORPUS_LOCATOR_INVALID")

    locator = record.source_locator
    if any(
        not _nonempty_utf8(value)
        for value in (
            locator.source_record_id,
            locator.conversation_group_id,
            locator.message_id,
            locator.content_part_id,
            locator.role,
        )
    ):
        raise CorpusManifestError("CORPUS_LOCATOR_INVALID")
    if (
        not isinstance(locator.message_ordinal, int)
        or isinstance(locator.message_ordinal, bool)
        or locator.message_ordinal < 0
        or (locator.source_time is not None and not _utf8_string(locator.source_time))
    ):
        raise CorpusManifestError("CORPUS_LOCATOR_INVALID")
    if (record.source_time_status == "unknown") != (locator.source_time is None):
        raise CorpusManifestError("CORPUS_RECORD_NOT_CONDITIONAL_SYNTHETIC")
    if not _utf8_string(record.text):
        raise CorpusManifestError("CORPUS_SOURCE_TEXT_INVALID")
    if not isinstance(record.source_span, CorpusSourceSpan):
        raise CorpusManifestError("CORPUS_SOURCE_SPAN_INVALID")

    source_text_bytes = record.text.encode("utf-8")
    source_text_sha256 = hashlib.sha256(source_text_bytes).hexdigest()
    span = record.source_span
    if (
        not isinstance(span.start_offset, int)
        or isinstance(span.start_offset, bool)
        or not isinstance(span.end_offset, int)
        or isinstance(span.end_offset, bool)
        or span.start_offset < 0
        or span.end_offset < span.start_offset
        or span.end_offset > len(record.text)
        or span.text_sha256 != source_text_sha256
    ):
        raise CorpusManifestError("CORPUS_SOURCE_SPAN_INVALID")
    span_text = record.text[span.start_offset:span.end_offset]
    source_span_sha256 = hashlib.sha256(span_text.encode("utf-8")).hexdigest()
    return CorpusManifestEntry(
        corpus_record_id=record.corpus_record_id,
        corpus_record_schema_version=record.schema_version,
        candidate_status=record.candidate_status,
        source_record_id=locator.source_record_id,
        conversation_group_id=locator.conversation_group_id,
        message_id=locator.message_id,
        content_part_id=locator.content_part_id,
        message_ordinal=locator.message_ordinal,
        role=locator.role,
        source_time=locator.source_time,
        source_time_status=record.source_time_status,
        start_offset=span.start_offset,
        end_offset=span.end_offset,
        source_text_sha256=source_text_sha256,
        source_span_sha256=source_span_sha256,
    )


def _utf8_string(value: object) -> bool:
    if not isinstance(value, str):
        return False
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        return False
    return True


def _nonempty_utf8(value: object) -> bool:
    return _utf8_string(value) and bool(value)


def _entry_payload(entry: CorpusManifestEntry) -> dict[str, object]:
    return {
        "candidate_status": entry.candidate_status,
        "content_part_id": entry.content_part_id,
        "conversation_group_id": entry.conversation_group_id,
        "corpus_record_id": entry.corpus_record_id,
        "corpus_record_schema_version": entry.corpus_record_schema_version,
        "message_id": entry.message_id,
        "message_ordinal": entry.message_ordinal,
        "role": entry.role,
        "source_record_id": entry.source_record_id,
        "source_span": {
            "end_offset": entry.end_offset,
            "sha256": entry.source_span_sha256,
            "start_offset": entry.start_offset,
        },
        "source_text_sha256": entry.source_text_sha256,
        "source_time": entry.source_time,
        "source_time_status": entry.source_time_status,
    }


def build_synthetic_corpus_manifest(
    records: Iterable[CorpusRecord],
) -> SyntheticCorpusManifest:
    """Build canonical manifest bytes without retaining source text.

    Entries are ordered by source locator, with message order retained by
    ``message_ordinal``. The only accepted status remains conditional; an M6
    eligibility or quality decision is not inferred here.
    """
    try:
        entries = tuple(_entry(record) for record in records)
    except CorpusManifestError:
        raise
    except (AttributeError, TypeError, UnicodeError):
        raise CorpusManifestError("CORPUS_RECORDS_INVALID") from None
    if not entries:
        raise CorpusManifestError("CORPUS_RECORDS_REQUIRED")

    entries = tuple(sorted(
        entries,
        key=lambda item: (
            item.source_record_id,
            item.conversation_group_id,
            item.message_ordinal,
            item.message_id,
            item.content_part_id,
        ),
    ))
    record_ids = [entry.corpus_record_id for entry in entries]
    if len(record_ids) != len(set(record_ids)):
        raise CorpusManifestError("CORPUS_RECORD_ID_DUPLICATE")

    payload = {
        "entries": [_entry_payload(entry) for entry in entries],
        "schema_version": CORPUS_MANIFEST_SCHEMA_VERSION,
        "status": "synthetic_conditional",
    }
    canonical_bytes = json.dumps(
        payload,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return SyntheticCorpusManifest(
        schema_version=CORPUS_MANIFEST_SCHEMA_VERSION,
        status="synthetic_conditional",
        entries=entries,
        canonical_bytes=canonical_bytes,
        sha256=hashlib.sha256(canonical_bytes).hexdigest(),
    )


def rebuild_synthetic_corpus_manifest(
    previous: SyntheticCorpusManifest,
    records: Iterable[CorpusRecord],
) -> CorpusManifestRebuild:
    """Rebuild a manifest and detect any canonical-input change."""
    if (
        not isinstance(previous, SyntheticCorpusManifest)
        or hashlib.sha256(previous.canonical_bytes).hexdigest() != previous.sha256
    ):
        raise CorpusManifestError("PREVIOUS_CORPUS_MANIFEST_INVALID")
    manifest = build_synthetic_corpus_manifest(records)
    return CorpusManifestRebuild(
        manifest=manifest,
        changed=manifest.sha256 != previous.sha256,
        previous_sha256=previous.sha256,
    )
