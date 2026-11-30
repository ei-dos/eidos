"""Conditional PostgreSQL lexical candidate retrieval over synthetic M4 rows.

This is a local software-correctness path, not an evaluated search system. It
returns source-bound evidence metadata or a content-free abstention; it never
produces a semantic answer.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
import hashlib
import json
from typing import Any

from eidos.retrieval.v06_corpus import CORPUS_RECORD_SCHEMA_VERSION, CorpusRecord


LEXICAL_CANDIDATE_SCHEMA_VERSION = "eidos.v06.postgres-lexical-candidate.v1"
LEXICAL_QUERY_CONFIG_REF_ID = "postgres-simple-fts-no-rank-v1"
LEXICAL_QUERY_CONFIG = json.dumps(
    {
        "candidate_policy": "all_source_bound_hits_no_ranking",
        "postgres_text_search_config": "simple",
        "query_parser": "plainto_tsquery",
        "source_span": "corpus_record_span_only",
    },
    sort_keys=True,
    separators=(",", ":"),
).encode("ascii")
LEXICAL_QUERY_CONFIG_SHA256 = hashlib.sha256(LEXICAL_QUERY_CONFIG).hexdigest()
_SUPPORTED_FILTERS = frozenset({"source_record_id", "message_id", "source_time"})
_LOOKUP_MATCH_FIELDS = frozenset({
    "corpus_record_id", "source_record_id", "conversation_group_id", "message_id",
    "content_part_id", "role", "message_ordinal", "start_offset", "end_offset",
    "source_text_sha256", "span_sha256", "source_time", "source_time_status",
})


def retrieve_postgres_lexical_candidates(
    storage: Any,
    user_id: str,
    index_ref_id: str,
    records: Sequence[CorpusRecord],
    *,
    query: str,
    query_ref_id: str,
    source_import_id: str | None = None,
    filters: Mapping[str, str] | None = None,
    requires_source_time: bool = False,
) -> dict[str, Any]:
    """Return conditional candidates from a tenant-scoped PostgreSQL smoke.

    Supported filters are exact source-record, message, and source-time values.
    Event-time and dimension filters are not inferred from absent corpus fields;
    any unknown filter abstains before storage access. Query text is sent only to
    PostgreSQL for this call and represented in the output by a SHA-256 digest.
    """
    if not isinstance(query, str):
        raise TypeError("LEXICAL_QUERY_MUST_BE_STRING")
    if not isinstance(query_ref_id, str) or not query_ref_id.strip():
        raise ValueError("LEXICAL_QUERY_REFERENCE_REQUIRED")
    if source_import_id is None:
        return _abstained(
            "SOURCE_IMPORT_BINDING_REQUIRED", query, query_ref_id, index_ref_id,
            {}, None,
        )
    if not isinstance(source_import_id, str) or not source_import_id.strip():
        raise ValueError("SOURCE_IMPORT_ID_INVALID")
    if not isinstance(requires_source_time, bool):
        raise TypeError("SOURCE_TIME_REQUIREMENT_MUST_BE_BOOLEAN")
    if not isinstance(records, Sequence) or isinstance(records, (str, bytes, bytearray)):
        raise TypeError("SYNTHETIC_CORPUS_RECORDS_REQUIRED")
    if any(not isinstance(record, CorpusRecord) for record in records):
        raise TypeError("SYNTHETIC_CORPUS_RECORD_REQUIRED")
    if filters is None:
        filters = {}
    if not isinstance(filters, Mapping):
        raise TypeError("LEXICAL_FILTERS_MUST_BE_MAPPING")
    if set(filters) - _SUPPORTED_FILTERS:
        return _abstained(
            "UNSUPPORTED_FILTER", query, query_ref_id, index_ref_id, filters, None,
            source_import_id=source_import_id,
        )
    if any(not isinstance(value, str) or not value for value in filters.values()):
        raise ValueError("LEXICAL_FILTER_VALUE_INVALID")
    query_sha256 = hashlib.sha256(query.encode("utf-8")).hexdigest()
    filter_payload = dict(sorted(filters.items()))
    filter_sha256 = _sha256_json(filter_payload)
    lookup = storage.lookup_v06_synthetic_index_lexical(
        user_id,
        index_ref_id,
        records,
        query,
        source_import_id=source_import_id,
        source_record_id=filters.get("source_record_id"),
        message_id=filters.get("message_id"),
        source_time=filters.get("source_time"),
    )
    identity = _identity(
        query_ref_id=query_ref_id,
        query_sha256=query_sha256,
        index_ref_id=index_ref_id,
        source_import_id=source_import_id,
        index_identity_id=lookup.get("index_identity_id"),
        index_config_ref_id=lookup.get("index_config_ref_id"),
        index_manifest_sha256=lookup.get("manifest_sha256"),
        corpus_manifest_sha256=lookup.get("corpus_manifest_sha256"),
        lineage_manifest_sha256=lookup.get("lineage_manifest_sha256"),
        source_release_ref_id=lookup.get("source_release_ref_id"),
        index_config_sha256=lookup.get("index_config_sha256"),
        filter_sha256=filter_sha256,
        requires_source_time=requires_source_time,
    )
    if lookup.get("lookup_status") == "ABSTAIN":
        if (
            filters.get("source_time") is not None
            and lookup.get("abstention_reason") == "NO_LEXICAL_HIT"
            and _has_unknown_time_candidate(
                storage,
                user_id,
                index_ref_id,
                records,
                source_import_id,
                query,
                filters,
                lookup,
                query_sha256,
            )
        ):
            return _abstained(
                "UNKNOWN_SOURCE_TIME",
                query,
                query_ref_id,
                index_ref_id,
                filters,
                lookup,
                identity=identity,
                requires_source_time=requires_source_time,
                source_import_id=source_import_id,
            )
        return _abstained(
            lookup.get("abstention_reason", "SOURCE_BINDING_FAILED"),
            query,
            query_ref_id,
            index_ref_id,
            filters,
            lookup,
            identity=identity,
            requires_source_time=requires_source_time,
            source_import_id=source_import_id,
        )
    if (
        lookup.get("lookup_status") != "LEXICAL_HIT"
        or lookup.get("lookup_scope") != "LOCAL_SYNTHETIC_POSTGRES_BASELINE"
        or lookup.get("evaluation_status") != "NOT_EVALUATED"
        or lookup.get("index_preparation_status") != "PREPARATION_ONLY"
        or lookup.get("query_sha256") != query_sha256
        or not isinstance(lookup.get("matches"), list)
        or not lookup["matches"]
    ):
        return _abstained(
            "SOURCE_BINDING_FAILED", query, query_ref_id, index_ref_id, filters,
            lookup, identity=identity, requires_source_time=requires_source_time,
            source_import_id=source_import_id,
        )

    bound = _bind_matches(lookup["matches"], records)
    if bound is None or not bound:
        return _abstained(
            "SOURCE_BINDING_FAILED", query, query_ref_id, index_ref_id, filters,
            lookup, identity=identity, requires_source_time=requires_source_time,
            source_import_id=source_import_id,
        )
    if requires_source_time and any(
        candidate["source_time_status"] == "unknown" for candidate in bound
    ):
        return _abstained(
            "UNKNOWN_SOURCE_TIME", query, query_ref_id, index_ref_id, filters,
            lookup, identity=identity, requires_source_time=requires_source_time,
            source_import_id=source_import_id,
        )

    return {
        "schema_version": LEXICAL_CANDIDATE_SCHEMA_VERSION,
        "status": "candidate_evidence",
        "candidate_status": "synthetic_conditional",
        "lookup_scope": "LOCAL_SYNTHETIC_POSTGRES_BASELINE",
        "evaluation_status": "NOT_EVALUATED",
        "semantic_support": "NOT_EVALUATED",
        "final_answer_produced": False,
        "index_provenance_status": "NOT_VERIFIED_BY_ADAPTER",
        "identity": identity,
        "source_release_ref_id": lookup.get("source_release_ref_id"),
        "corpus_manifest_sha256": lookup.get("corpus_manifest_sha256"),
        "lineage_manifest_sha256": lookup.get("lineage_manifest_sha256"),
        "index_manifest_sha256": lookup.get("manifest_sha256"),
        "index_preparation_status": "PREPARATION_ONLY",
        "runnable": False,
        "candidates": bound,
        "abstention_reason": None,
    }


def _has_unknown_time_candidate(
    storage: Any,
    user_id: str,
    index_ref_id: str,
    records: Sequence[CorpusRecord],
    source_import_id: str,
    query: str,
    filters: Mapping[str, str],
    filtered_lookup: Mapping[str, Any],
    query_sha256: str,
) -> bool:
    """Diagnose only a time-filtered no-hit against the same index generation."""
    if (
        filtered_lookup.get("lookup_status") != "ABSTAIN"
        or filtered_lookup.get("abstention_reason") != "NO_LEXICAL_HIT"
        or filtered_lookup.get("lookup_scope") != "LOCAL_SYNTHETIC_POSTGRES_BASELINE"
        or filtered_lookup.get("evaluation_status") != "NOT_EVALUATED"
        or filtered_lookup.get("index_preparation_status") != "PREPARATION_ONLY"
        or filtered_lookup.get("query_sha256") != query_sha256
        or filtered_lookup.get("matches") != []
    ):
        return False
    unfiltered_lookup = storage.lookup_v06_synthetic_index_lexical(
        user_id,
        index_ref_id,
        records,
        query,
        source_import_id=source_import_id,
        source_record_id=filters.get("source_record_id"),
        message_id=filters.get("message_id"),
        source_time=None,
    )
    provenance_fields = (
        "index_identity_id", "index_config_ref_id", "index_config_sha256",
        "manifest_sha256", "corpus_manifest_sha256", "lineage_manifest_sha256",
        "source_release_ref_id",
    )
    if any(
        filtered_lookup.get(field) is None
        or unfiltered_lookup.get(field) != filtered_lookup.get(field)
        for field in provenance_fields
    ):
        return False
    if (
        unfiltered_lookup.get("lookup_status") != "LEXICAL_HIT"
        or unfiltered_lookup.get("lookup_scope") != "LOCAL_SYNTHETIC_POSTGRES_BASELINE"
        or unfiltered_lookup.get("evaluation_status") != "NOT_EVALUATED"
        or unfiltered_lookup.get("index_preparation_status") != "PREPARATION_ONLY"
        or unfiltered_lookup.get("query_sha256") != query_sha256
        or not isinstance(unfiltered_lookup.get("matches"), list)
        or not unfiltered_lookup["matches"]
    ):
        return False
    bound = _bind_matches(unfiltered_lookup["matches"], records)
    return bound is not None and any(
        candidate["source_time_status"] == "unknown" for candidate in bound
    )


def _bind_matches(
    matches: list[Any], records: Sequence[CorpusRecord]
) -> list[dict[str, Any]] | None:
    by_id = {record.corpus_record_id: record for record in records}
    if len(by_id) != len(records):
        return None
    candidates: list[dict[str, Any]] = []
    seen: set[str] = set()
    for match in matches:
        if not isinstance(match, Mapping) or set(match) != _LOOKUP_MATCH_FIELDS:
            return None
        corpus_record_id = match.get("corpus_record_id")
        if not isinstance(corpus_record_id, str) or corpus_record_id in seen:
            return None
        seen.add(corpus_record_id)
        record = by_id.get(corpus_record_id)
        if record is None or not _match_binds_record(match, record):
            return None
        if record.source_locator.role != "user":
            continue
        candidates.append({
            "corpus_record_id": record.corpus_record_id,
            "source_record_id": record.source_locator.source_record_id,
            "conversation_group_id": record.source_locator.conversation_group_id,
            "message_id": record.source_locator.message_id,
            "content_part_id": record.source_locator.content_part_id,
            "role": record.source_locator.role,
            "message_ordinal": record.source_locator.message_ordinal,
            "start_offset": record.source_span.start_offset,
            "end_offset": record.source_span.end_offset,
            "source_text_sha256": record.source_span.text_sha256,
            "source_span_sha256": match["span_sha256"],
            "source_time": record.source_locator.source_time,
            "source_time_status": record.source_time_status,
            "source_binding": "VERIFIED_AGAINST_PROVIDED_CORPUS_RECORD_BYTES",
            "corpus_record_provenance_status": "CALLER_SUPPLIED_NOT_AUTHENTICATED",
        })
    return candidates


def _match_binds_record(match: Mapping[str, Any], record: CorpusRecord) -> bool:
    locator = record.source_locator
    span = record.source_span
    if not isinstance(record.text, str):
        return False
    if any(
        not isinstance(value, int) or isinstance(value, bool)
        for value in (
            span.start_offset,
            span.end_offset,
            match.get("start_offset"),
            match.get("end_offset"),
            match.get("message_ordinal"),
        )
    ):
        return False
    if (
        span.start_offset < 0
        or span.end_offset <= span.start_offset
        or span.end_offset > len(record.text)
    ):
        return False
    source_sha256 = hashlib.sha256(record.text.encode("utf-8")).hexdigest()
    exact_span = record.text[span.start_offset:span.end_offset]
    span_sha256 = hashlib.sha256(exact_span.encode("utf-8")).hexdigest()
    return (
        record.schema_version == CORPUS_RECORD_SCHEMA_VERSION
        and record.candidate_status == "synthetic_conditional"
        and record.source_time_status in {"provided", "unknown"}
        and (record.source_time_status == "unknown") == (locator.source_time is None)
        and span.start_offset >= 0
        and span.end_offset > span.start_offset
        and span.end_offset <= len(record.text)
        and span.text_sha256 == source_sha256
        and match["source_record_id"] == locator.source_record_id
        and match["conversation_group_id"] == locator.conversation_group_id
        and match["message_id"] == locator.message_id
        and match["content_part_id"] == locator.content_part_id
        and match["role"] == locator.role
        and match["message_ordinal"] == locator.message_ordinal
        and match["start_offset"] == span.start_offset
        and match["end_offset"] == span.end_offset
        and match["source_text_sha256"] == source_sha256
        and match["span_sha256"] == span_sha256
        and match["source_time"] == locator.source_time
        and match["source_time_status"] == record.source_time_status
    )


def _abstained(
    reason: str,
    query: str,
    query_ref_id: str,
    index_ref_id: str,
    filters: Mapping[str, Any],
    lookup: Mapping[str, Any] | None,
    *,
    identity: dict[str, Any] | None = None,
    requires_source_time: bool = False,
    source_import_id: str | None = None,
) -> dict[str, Any]:
    query_sha256 = hashlib.sha256(query.encode("utf-8")).hexdigest()
    filter_sha256 = _sha256_json({str(key): value for key, value in sorted(filters.items())})
    if identity is None:
        identity = _identity(
            query_ref_id=query_ref_id,
            query_sha256=query_sha256,
            index_ref_id=index_ref_id,
            source_import_id=source_import_id,
            index_identity_id=None if lookup is None else lookup.get("index_identity_id"),
            index_config_ref_id=None if lookup is None else lookup.get("index_config_ref_id"),
            index_manifest_sha256=None if lookup is None else lookup.get("manifest_sha256"),
            corpus_manifest_sha256=None if lookup is None else lookup.get("corpus_manifest_sha256"),
            lineage_manifest_sha256=None if lookup is None else lookup.get("lineage_manifest_sha256"),
            source_release_ref_id=None if lookup is None else lookup.get("source_release_ref_id"),
            index_config_sha256=None if lookup is None else lookup.get("index_config_sha256"),
            filter_sha256=filter_sha256,
            requires_source_time=requires_source_time,
        )
    return {
        "schema_version": LEXICAL_CANDIDATE_SCHEMA_VERSION,
        "status": "abstained",
        "candidate_status": "synthetic_conditional",
        "lookup_scope": "LOCAL_SYNTHETIC_POSTGRES_BASELINE",
        "evaluation_status": "NOT_EVALUATED",
        "semantic_support": "NOT_EVALUATED",
        "final_answer_produced": False,
        "index_provenance_status": "NOT_VERIFIED_BY_ADAPTER",
        "identity": identity,
        "source_release_ref_id": None if lookup is None else lookup.get("source_release_ref_id"),
        "corpus_manifest_sha256": None if lookup is None else lookup.get("corpus_manifest_sha256"),
        "lineage_manifest_sha256": None if lookup is None else lookup.get("lineage_manifest_sha256"),
        "index_manifest_sha256": None if lookup is None else lookup.get("manifest_sha256"),
        "index_preparation_status": "PREPARATION_ONLY",
        "runnable": False,
        "candidates": [],
        "abstention_reason": reason,
    }


def _identity(
    *,
    query_ref_id: str,
    query_sha256: str,
    index_ref_id: str,
    source_import_id: str | None,
    index_identity_id: Any,
    index_config_ref_id: Any,
    index_manifest_sha256: Any,
    corpus_manifest_sha256: Any,
    lineage_manifest_sha256: Any,
    source_release_ref_id: Any,
    index_config_sha256: Any,
    filter_sha256: str,
    requires_source_time: bool,
) -> dict[str, Any]:
    payload = {
        "query_config_ref_id": LEXICAL_QUERY_CONFIG_REF_ID,
        "query_config_sha256": LEXICAL_QUERY_CONFIG_SHA256,
        "corpus_manifest_sha256": corpus_manifest_sha256,
        "index_config_ref_id": index_config_ref_id,
        "filter_sha256": filter_sha256,
        "index_config_sha256": index_config_sha256,
        "index_identity_id": index_identity_id,
        "index_manifest_sha256": index_manifest_sha256,
        "index_ref_id": index_ref_id,
        "lineage_manifest_sha256": lineage_manifest_sha256,
        "query_ref_id": query_ref_id,
        "query_sha256": query_sha256,
        "requires_source_time": requires_source_time,
        "schema_version": LEXICAL_CANDIDATE_SCHEMA_VERSION,
        "source_release_ref_id": source_release_ref_id,
    }
    digest_payload = dict(payload)
    if source_import_id is not None:
        digest_payload["source_import_scope_sha256"] = hashlib.sha256(
            source_import_id.encode("utf-8")
        ).hexdigest()
    return {**payload, "run_identity_sha256": _sha256_json(digest_payload)}


def _sha256_json(value: Any) -> str:
    return hashlib.sha256(json.dumps(
        value,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=True,
        allow_nan=False,
    ).encode("ascii")).hexdigest()
