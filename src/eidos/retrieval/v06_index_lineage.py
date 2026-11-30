"""Metadata-only, non-runnable lineage for conditional synthetic index inputs."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
import hashlib
import json
import re
from typing import Literal

from eidos.retrieval.v06_corpus import (
    CORPUS_RECORD_SCHEMA_VERSION,
    CorpusRecord,
)
from eidos.retrieval.v06_corpus_manifest import (
    CorpusManifestError,
    build_synthetic_corpus_manifest,
)


INDEX_LINEAGE_SCHEMA_VERSION = "eidos.v06.index-lineage.v1"
IndexPreparationStatus = Literal["PREPARATION_ONLY"]
_SHA256_PATTERN = re.compile(r"[0-9a-f]{64}\Z")


class IndexLineageError(ValueError):
    """Content-free validation error for synthetic index lineage metadata."""

    def __init__(self, code: str) -> None:
        self.code = code
        super().__init__(code)


@dataclass(frozen=True, slots=True)
class IndexLineageSpec:
    """Opaque release/index references and explicit filter metadata."""

    source_release_ref_id: str
    corpus_manifest_sha256: str
    index_ref_id: str
    index_config_ref_id: str
    index_config_sha256: str
    locale_filter: str | None
    filter_ref_ids: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class IndexLineageEntry:
    """Exact source locator and span digests, without source text."""

    corpus_record_id: str
    corpus_record_schema_version: str
    candidate_status: str
    source_record_id: str
    conversation_group_id: str
    message_id: str
    content_part_id: str
    role: str
    message_ordinal: int
    source_time: str | None
    source_time_status: str
    start_offset: int
    end_offset: int
    source_text_sha256: str
    span_sha256: str


@dataclass(frozen=True, slots=True)
class IndexLineageManifest:
    """Deterministic metadata manifest that cannot authorize index execution."""

    schema_version: str
    preparation_status: IndexPreparationStatus
    runnable: Literal[False]
    non_runnable_reason: str
    candidate_status: str
    index_identity_id: str
    index_identity_sha256: str
    source_release_ref_id: str
    corpus_manifest_sha256: str
    index_ref_id: str
    index_config_ref_id: str
    index_config_sha256: str
    locale_filter: str | None
    filter_ref_ids: tuple[str, ...]
    entries: tuple[IndexLineageEntry, ...]
    canonical_bytes: bytes
    manifest_sha256: str


def _require_ref(value: str, error_code: str) -> None:
    if not isinstance(value, str) or not value:
        raise IndexLineageError(error_code)


def _require_sha256(value: str, error_code: str) -> None:
    if not isinstance(value, str) or _SHA256_PATTERN.fullmatch(value) is None:
        raise IndexLineageError(error_code)


def _validate_spec(spec: IndexLineageSpec) -> None:
    if not isinstance(spec, IndexLineageSpec):
        raise IndexLineageError("INDEX_LINEAGE_SPEC_REQUIRED")
    _require_ref(spec.source_release_ref_id, "SOURCE_RELEASE_REF_INVALID")
    _require_sha256(spec.corpus_manifest_sha256, "CORPUS_MANIFEST_SHA256_INVALID")
    _require_ref(spec.index_ref_id, "INDEX_REF_INVALID")
    _require_ref(spec.index_config_ref_id, "INDEX_CONFIG_REF_INVALID")
    _require_sha256(spec.index_config_sha256, "INDEX_CONFIG_SHA256_INVALID")
    if spec.locale_filter is not None and (
        not isinstance(spec.locale_filter, str) or not spec.locale_filter.strip()
    ):
        raise IndexLineageError("LOCALE_FILTER_INVALID")
    if (
        not isinstance(spec.filter_ref_ids, tuple)
        or any(not isinstance(value, str) or not value for value in spec.filter_ref_ids)
        or len(spec.filter_ref_ids) != len(set(spec.filter_ref_ids))
    ):
        raise IndexLineageError("FILTER_REFS_INVALID")


def _entry(record: CorpusRecord) -> IndexLineageEntry:
    if not isinstance(record, CorpusRecord):
        raise IndexLineageError("CORPUS_RECORD_REQUIRED")
    if (
        record.schema_version != CORPUS_RECORD_SCHEMA_VERSION
        or record.candidate_status != "synthetic_conditional"
        or record.source_time_status not in {"provided", "unknown"}
        or (record.source_time_status == "unknown") != (record.source_locator.source_time is None)
        or not isinstance(record.text, str)
    ):
        raise IndexLineageError("CORPUS_RECORD_NOT_CONDITIONAL_SYNTHETIC")

    span = record.source_span
    if (
        not isinstance(span.start_offset, int)
        or isinstance(span.start_offset, bool)
        or not isinstance(span.end_offset, int)
        or isinstance(span.end_offset, bool)
        or span.start_offset < 0
        or span.end_offset < span.start_offset
        or span.end_offset > len(record.text)
    ):
        raise IndexLineageError("CORPUS_SOURCE_SPAN_INVALID")

    text_digest = hashlib.sha256(record.text.encode("utf-8")).hexdigest()
    if span.text_sha256 != text_digest:
        raise IndexLineageError("CORPUS_SOURCE_DIGEST_MISMATCH")
    span_text = record.text[span.start_offset:span.end_offset]
    span_digest = hashlib.sha256(span_text.encode("utf-8")).hexdigest()
    locator = record.source_locator
    return IndexLineageEntry(
        corpus_record_id=record.corpus_record_id,
        corpus_record_schema_version=record.schema_version,
        candidate_status=record.candidate_status,
        source_record_id=locator.source_record_id,
        conversation_group_id=locator.conversation_group_id,
        message_id=locator.message_id,
        content_part_id=locator.content_part_id,
        role=locator.role,
        message_ordinal=locator.message_ordinal,
        source_time=locator.source_time,
        source_time_status=record.source_time_status,
        start_offset=span.start_offset,
        end_offset=span.end_offset,
        source_text_sha256=text_digest,
        span_sha256=span_digest,
    )


def _entry_payload(entry: IndexLineageEntry) -> dict[str, object]:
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
            "sha256": entry.span_sha256,
            "start_offset": entry.start_offset,
        },
        "source_text_sha256": entry.source_text_sha256,
        "source_time": entry.source_time,
        "source_time_status": entry.source_time_status,
    }


def _canonical_bytes(value: object) -> bytes:
    return json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    ).encode("utf-8")


def build_index_lineage_manifest(
    records: Iterable[CorpusRecord],
    spec: IndexLineageSpec,
) -> IndexLineageManifest:
    """Build source-span lineage metadata without retaining text or running an index.

    ``locale_filter`` is copied exactly from the caller. The builder does not
    infer a locale from message text or claim that any filter was executed.
    """
    _validate_spec(spec)
    try:
        records_value = tuple(records)
    except TypeError:
        raise IndexLineageError("CORPUS_RECORDS_INVALID") from None
    try:
        corpus_manifest = build_synthetic_corpus_manifest(records_value)
    except CorpusManifestError:
        raise IndexLineageError("CORPUS_MANIFEST_INPUT_INVALID") from None
    if corpus_manifest.sha256 != spec.corpus_manifest_sha256:
        raise IndexLineageError("CORPUS_MANIFEST_SHA256_MISMATCH")
    entries = tuple(_entry(record) for record in records_value)
    if not entries:
        raise IndexLineageError("CORPUS_RECORDS_REQUIRED")

    entries = tuple(sorted(
        entries,
        key=lambda entry: (
            entry.source_record_id,
            entry.conversation_group_id,
            entry.message_ordinal,
            entry.start_offset,
            entry.end_offset,
            entry.corpus_record_id,
        ),
    ))
    if len({entry.corpus_record_id for entry in entries}) != len(entries):
        raise IndexLineageError("CORPUS_RECORD_ID_DUPLICATE")

    identity_payload = {
        "candidate_status": "synthetic_conditional",
        "corpus_manifest_sha256": spec.corpus_manifest_sha256,
        "entries": [_entry_payload(entry) for entry in entries],
        "filter_ref_ids": list(spec.filter_ref_ids),
        "index_config_ref_id": spec.index_config_ref_id,
        "index_config_sha256": spec.index_config_sha256,
        "index_ref_id": spec.index_ref_id,
        "locale_filter": spec.locale_filter,
        "schema_version": INDEX_LINEAGE_SCHEMA_VERSION,
        "source_release_ref_id": spec.source_release_ref_id,
    }
    identity_sha256 = hashlib.sha256(_canonical_bytes(identity_payload)).hexdigest()
    identity_id = "v06idx_" + identity_sha256
    manifest_payload = {
        **identity_payload,
        "index_identity_id": identity_id,
        "index_identity_sha256": identity_sha256,
        "non_runnable_reason": "INDEX_EXECUTION_OUT_OF_SCOPE",
        "preparation_status": "PREPARATION_ONLY",
        "runnable": False,
    }
    canonical_bytes = _canonical_bytes(manifest_payload)
    return IndexLineageManifest(
        schema_version=INDEX_LINEAGE_SCHEMA_VERSION,
        preparation_status="PREPARATION_ONLY",
        runnable=False,
        non_runnable_reason="INDEX_EXECUTION_OUT_OF_SCOPE",
        candidate_status="synthetic_conditional",
        index_identity_id=identity_id,
        index_identity_sha256=identity_sha256,
        source_release_ref_id=spec.source_release_ref_id,
        corpus_manifest_sha256=spec.corpus_manifest_sha256,
        index_ref_id=spec.index_ref_id,
        index_config_ref_id=spec.index_config_ref_id,
        index_config_sha256=spec.index_config_sha256,
        locale_filter=spec.locale_filter,
        filter_ref_ids=spec.filter_ref_ids,
        entries=entries,
        canonical_bytes=canonical_bytes,
        manifest_sha256=hashlib.sha256(canonical_bytes).hexdigest(),
    )
