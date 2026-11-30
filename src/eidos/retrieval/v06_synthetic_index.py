"""In-memory exact-term postings for conditional synthetic corpus subspans."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
import hashlib
import json
from typing import Literal

from eidos.retrieval.v06_corpus import (
    CORPUS_RECORD_SCHEMA_VERSION,
    CorpusRecord,
)
from eidos.retrieval.v06_corpus_manifest import (
    CorpusManifestError,
    SyntheticCorpusManifest,
    build_synthetic_corpus_manifest,
)
from eidos.retrieval.v06_index_lineage import (
    IndexLineageError,
    IndexLineageManifest,
    IndexLineageSpec,
    build_index_lineage_manifest,
)


SYNTHETIC_INDEX_SCHEMA_VERSION = "eidos.v06.synthetic-index.v1"
IndexPreparationStatus = Literal["PREPARATION_ONLY"]


class SyntheticIndexError(ValueError):
    """Content-free mismatch or validation failure for synthetic postings."""

    def __init__(self, code: str) -> None:
        self.code = code
        super().__init__(code)


@dataclass(frozen=True, slots=True)
class ExactTermPostingSource:
    """Source locator for one exact supplied subspan posting."""

    corpus_record_id: str
    source_record_id: str
    conversation_group_id: str
    message_id: str
    content_part_id: str
    role: str
    message_ordinal: int
    start_offset: int
    end_offset: int
    source_text_sha256: str
    span_sha256: str
    source_time: str | None
    source_time_status: str


@dataclass(frozen=True, slots=True)
class ExactTermPosting:
    """In-memory exact term and its deterministic source posting list."""

    term: str
    term_sha256: str
    sources: tuple[ExactTermPostingSource, ...]


@dataclass(frozen=True, slots=True)
class SyntheticIndexBuild:
    """Non-runnable posting build bound to exact corpus and lineage manifests."""

    schema_version: str
    preparation_status: IndexPreparationStatus
    runnable: Literal[False]
    non_runnable_reason: str
    candidate_status: str
    index_identity_id: str
    index_identity_sha256: str
    corpus_manifest_sha256: str
    lineage_manifest_sha256: str
    source_release_ref_id: str
    index_ref_id: str
    index_config_ref_id: str
    index_config_sha256: str
    locale_filter: str | None
    filters_executed: Literal[False]
    filter_ref_ids: tuple[str, ...]
    postings: tuple[ExactTermPosting, ...]
    canonical_bytes: bytes
    manifest_sha256: str


@dataclass(frozen=True, slots=True)
class SyntheticIndexRebuild:
    """In-memory rebuild comparison; no index is persisted or queried."""

    index: SyntheticIndexBuild
    changed: bool
    previous_index_identity_id: str


def _canonical_bytes(value: object) -> bytes:
    return json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    ).encode("utf-8")


def _posting_source(record: CorpusRecord) -> ExactTermPostingSource:
    if (
        not isinstance(record, CorpusRecord)
        or record.schema_version != CORPUS_RECORD_SCHEMA_VERSION
        or record.candidate_status != "synthetic_conditional"
        or record.source_time_status not in {"provided", "unknown"}
        or (record.source_time_status == "unknown") != (record.source_locator.source_time is None)
        or not isinstance(record.text, str)
    ):
        raise SyntheticIndexError("CORPUS_RECORD_NOT_CONDITIONAL_SYNTHETIC")

    span = record.source_span
    if (
        not isinstance(span.start_offset, int)
        or isinstance(span.start_offset, bool)
        or not isinstance(span.end_offset, int)
        or isinstance(span.end_offset, bool)
        or span.start_offset < 0
        or span.end_offset <= span.start_offset
        or span.end_offset > len(record.text)
    ):
        raise SyntheticIndexError("CORPUS_SUBSPAN_INVALID")

    source_digest = hashlib.sha256(record.text.encode("utf-8")).hexdigest()
    if span.text_sha256 != source_digest:
        raise SyntheticIndexError("CORPUS_SOURCE_DIGEST_MISMATCH")
    exact_term = record.text[span.start_offset:span.end_offset]
    if not exact_term:
        raise SyntheticIndexError("CORPUS_SUBSPAN_EMPTY")
    span_digest = hashlib.sha256(exact_term.encode("utf-8")).hexdigest()
    locator = record.source_locator
    return ExactTermPostingSource(
        corpus_record_id=record.corpus_record_id,
        source_record_id=locator.source_record_id,
        conversation_group_id=locator.conversation_group_id,
        message_id=locator.message_id,
        content_part_id=locator.content_part_id,
        role=locator.role,
        message_ordinal=locator.message_ordinal,
        start_offset=span.start_offset,
        end_offset=span.end_offset,
        source_text_sha256=source_digest,
        span_sha256=span_digest,
        source_time=locator.source_time,
        source_time_status=record.source_time_status,
    )


def _verify_corpus_and_lineage(
    records: tuple[CorpusRecord, ...],
    corpus_manifest: SyntheticCorpusManifest,
    lineage_manifest: IndexLineageManifest,
) -> None:
    try:
        expected_corpus = build_synthetic_corpus_manifest(records)
    except CorpusManifestError:
        raise SyntheticIndexError("CORPUS_RECORDS_INVALID") from None
    if not isinstance(corpus_manifest, SyntheticCorpusManifest) or (
        corpus_manifest != expected_corpus
    ):
        raise SyntheticIndexError("CORPUS_MANIFEST_MISMATCH")

    if not isinstance(lineage_manifest, IndexLineageManifest):
        raise SyntheticIndexError("M4_INDEX_LINEAGE_REQUIRED")
    lineage_spec = IndexLineageSpec(
        source_release_ref_id=lineage_manifest.source_release_ref_id,
        corpus_manifest_sha256=lineage_manifest.corpus_manifest_sha256,
        index_ref_id=lineage_manifest.index_ref_id,
        index_config_ref_id=lineage_manifest.index_config_ref_id,
        index_config_sha256=lineage_manifest.index_config_sha256,
        locale_filter=lineage_manifest.locale_filter,
        filter_ref_ids=lineage_manifest.filter_ref_ids,
    )
    try:
        expected_lineage = build_index_lineage_manifest(records, lineage_spec)
    except IndexLineageError:
        raise SyntheticIndexError("STALE_M4_INDEX_LINEAGE") from None
    if lineage_manifest != expected_lineage:
        raise SyntheticIndexError("STALE_M4_INDEX_LINEAGE")


def _source_payload(source: ExactTermPostingSource) -> dict[str, object]:
    return {
        "content_part_id": source.content_part_id,
        "conversation_group_id": source.conversation_group_id,
        "corpus_record_id": source.corpus_record_id,
        "end_offset": source.end_offset,
        "message_id": source.message_id,
        "message_ordinal": source.message_ordinal,
        "role": source.role,
        "source_record_id": source.source_record_id,
        "source_span_sha256": source.span_sha256,
        "source_text_sha256": source.source_text_sha256,
        "source_time": source.source_time,
        "source_time_status": source.source_time_status,
        "start_offset": source.start_offset,
    }


def _posting_payload(posting: ExactTermPosting) -> dict[str, object]:
    if not isinstance(posting, ExactTermPosting) or not isinstance(posting.term, str):
        raise SyntheticIndexError("PREVIOUS_SYNTHETIC_INDEX_INVALID")
    expected_term_sha256 = hashlib.sha256(posting.term.encode("utf-8")).hexdigest()
    if posting.term_sha256 != expected_term_sha256:
        raise SyntheticIndexError("PREVIOUS_SYNTHETIC_INDEX_INVALID")
    return {
        "sources": [_source_payload(source) for source in posting.sources],
        "term_sha256": posting.term_sha256,
    }


def _identity_payload(
    *,
    candidate_status: str,
    corpus_manifest_sha256: str,
    index_config_ref_id: str,
    index_config_sha256: str,
    index_lineage_manifest_sha256: str,
    index_ref_id: str,
    source_release_ref_id: str,
    locale_filter: str | None,
    filter_ref_ids: tuple[str, ...],
    postings: tuple[ExactTermPosting, ...],
) -> dict[str, object]:
    return {
        "candidate_status": candidate_status,
        "corpus_manifest_sha256": corpus_manifest_sha256,
        "index_config_ref_id": index_config_ref_id,
        "index_config_sha256": index_config_sha256,
        "index_lineage_manifest_sha256": index_lineage_manifest_sha256,
        "index_ref_id": index_ref_id,
        "source_release_ref_id": source_release_ref_id,
        "locale_filter": locale_filter,
        "filters_executed": False,
        "filter_ref_ids": list(filter_ref_ids),
        "postings": [_posting_payload(posting) for posting in postings],
        "schema_version": SYNTHETIC_INDEX_SCHEMA_VERSION,
    }


def _manifest_payload(
    identity_payload: dict[str, object],
    identity_id: str,
    identity_sha256: str,
) -> dict[str, object]:
    return {
        **identity_payload,
        "index_identity_id": identity_id,
        "index_identity_sha256": identity_sha256,
        "non_runnable_reason": "INDEX_EXECUTION_OUT_OF_SCOPE",
        "preparation_status": "PREPARATION_ONLY",
        "runnable": False,
    }


def _validate_previous_index(previous: SyntheticIndexBuild) -> None:
    if not isinstance(previous, SyntheticIndexBuild):
        raise SyntheticIndexError("PREVIOUS_SYNTHETIC_INDEX_INVALID")
    try:
        identity_payload = _identity_payload(
            candidate_status=previous.candidate_status,
            corpus_manifest_sha256=previous.corpus_manifest_sha256,
            index_config_ref_id=previous.index_config_ref_id,
            index_config_sha256=previous.index_config_sha256,
            index_lineage_manifest_sha256=previous.lineage_manifest_sha256,
            index_ref_id=previous.index_ref_id,
            source_release_ref_id=previous.source_release_ref_id,
            locale_filter=previous.locale_filter,
            filter_ref_ids=previous.filter_ref_ids,
            postings=previous.postings,
        )
        identity_sha256 = hashlib.sha256(_canonical_bytes(identity_payload)).hexdigest()
        identity_id = "v06si_" + identity_sha256
        canonical_bytes = _canonical_bytes(
            _manifest_payload(identity_payload, identity_id, identity_sha256)
        )
    except (AttributeError, TypeError, ValueError):
        raise SyntheticIndexError("PREVIOUS_SYNTHETIC_INDEX_INVALID") from None
    if (
        previous.schema_version != SYNTHETIC_INDEX_SCHEMA_VERSION
        or previous.preparation_status != "PREPARATION_ONLY"
        or previous.runnable is not False
        or previous.non_runnable_reason != "INDEX_EXECUTION_OUT_OF_SCOPE"
        or previous.filters_executed is not False
        or previous.candidate_status != "synthetic_conditional"
        or previous.index_identity_id != identity_id
        or previous.index_identity_sha256 != identity_sha256
        or previous.canonical_bytes != canonical_bytes
        or hashlib.sha256(canonical_bytes).hexdigest() != previous.manifest_sha256
    ):
        raise SyntheticIndexError("PREVIOUS_SYNTHETIC_INDEX_INVALID")


def build_synthetic_index(
    records: Iterable[CorpusRecord],
    corpus_manifest: SyntheticCorpusManifest,
    lineage_manifest: IndexLineageManifest,
) -> SyntheticIndexBuild:
    """Build exact-term postings from supplied record spans only.

    A whole supplied source span is one exact term: no splitting, stemming,
    case folding, locale inference, or tokenizer is applied. Canonical bytes
    contain only term digests and lineage metadata, never source text.
    """
    try:
        records_value = tuple(records)
    except TypeError:
        raise SyntheticIndexError("CORPUS_RECORDS_INVALID") from None
    if not records_value:
        raise SyntheticIndexError("CORPUS_RECORDS_REQUIRED")
    _verify_corpus_and_lineage(records_value, corpus_manifest, lineage_manifest)

    lineage_by_record = {
        entry.corpus_record_id: entry
        for entry in lineage_manifest.entries
    }
    terms: dict[str, list[ExactTermPostingSource]] = {}
    for record in records_value:
        source = _posting_source(record)
        if source.corpus_record_id not in lineage_by_record:
            raise SyntheticIndexError("STALE_M4_INDEX_LINEAGE")
        exact_term = record.text[record.source_span.start_offset:record.source_span.end_offset]
        terms.setdefault(exact_term, []).append(source)

    postings = tuple(
        ExactTermPosting(
            term=term,
            term_sha256=hashlib.sha256(term.encode("utf-8")).hexdigest(),
            sources=tuple(sorted(
                sources,
                key=lambda source: (
                    source.source_record_id,
                    source.conversation_group_id,
                    source.message_ordinal,
                    source.start_offset,
                    source.end_offset,
                    source.corpus_record_id,
                ),
            )),
        )
        for term, sources in sorted(
            terms.items(),
            key=lambda item: (hashlib.sha256(item[0].encode("utf-8")).hexdigest(), item[0]),
        )
    )

    identity_payload = _identity_payload(
        candidate_status="synthetic_conditional",
        corpus_manifest_sha256=corpus_manifest.sha256,
        index_config_ref_id=lineage_manifest.index_config_ref_id,
        index_config_sha256=lineage_manifest.index_config_sha256,
        index_lineage_manifest_sha256=lineage_manifest.manifest_sha256,
        index_ref_id=lineage_manifest.index_ref_id,
        source_release_ref_id=lineage_manifest.source_release_ref_id,
        locale_filter=lineage_manifest.locale_filter,
        filter_ref_ids=lineage_manifest.filter_ref_ids,
        postings=postings,
    )
    identity_sha256 = hashlib.sha256(_canonical_bytes(identity_payload)).hexdigest()
    identity_id = "v06si_" + identity_sha256
    manifest_payload = _manifest_payload(identity_payload, identity_id, identity_sha256)
    canonical_bytes = _canonical_bytes(manifest_payload)
    return SyntheticIndexBuild(
        schema_version=SYNTHETIC_INDEX_SCHEMA_VERSION,
        preparation_status="PREPARATION_ONLY",
        runnable=False,
        non_runnable_reason="INDEX_EXECUTION_OUT_OF_SCOPE",
        candidate_status="synthetic_conditional",
        index_identity_id=identity_id,
        index_identity_sha256=identity_sha256,
        corpus_manifest_sha256=corpus_manifest.sha256,
        lineage_manifest_sha256=lineage_manifest.manifest_sha256,
        source_release_ref_id=lineage_manifest.source_release_ref_id,
        index_ref_id=lineage_manifest.index_ref_id,
        index_config_ref_id=lineage_manifest.index_config_ref_id,
        index_config_sha256=lineage_manifest.index_config_sha256,
        locale_filter=lineage_manifest.locale_filter,
        filters_executed=False,
        filter_ref_ids=lineage_manifest.filter_ref_ids,
        postings=postings,
        canonical_bytes=canonical_bytes,
        manifest_sha256=hashlib.sha256(canonical_bytes).hexdigest(),
    )


def rebuild_synthetic_index(
    previous: SyntheticIndexBuild,
    records: Iterable[CorpusRecord],
    corpus_manifest: SyntheticCorpusManifest,
    lineage_manifest: IndexLineageManifest,
) -> SyntheticIndexRebuild:
    """Rebuild in memory and detect changed input, lineage, or configuration."""
    _validate_previous_index(previous)
    index = build_synthetic_index(records, corpus_manifest, lineage_manifest)
    return SyntheticIndexRebuild(
        index=index,
        changed=index.index_identity_id != previous.index_identity_id,
        previous_index_identity_id=previous.index_identity_id,
    )
