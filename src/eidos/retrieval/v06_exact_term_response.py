"""Adapt local exact-term hits to conditional candidate-evidence envelopes.

This adapter never produces a semantic answer or an M2 ``answered`` response.
It binds lookup postings to supplied synthetic source records and otherwise
abstains. Semantic support remains explicitly unevaluated.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
import hashlib
from typing import Any, Literal

from eidos.retrieval.v06_corpus import CORPUS_RECORD_SCHEMA_VERSION, CorpusRecord


EXACT_TERM_CANDIDATE_SCHEMA_VERSION = "eidos.v06.exact-term-candidate-envelope.v1"
_LOOKUP_FIELDS = frozenset({
    "corpus_record_id",
    "source_record_id",
    "conversation_group_id",
    "message_id",
    "content_part_id",
    "role",
    "message_ordinal",
    "start_offset",
    "end_offset",
    "source_text_sha256",
    "span_sha256",
    "source_time",
    "source_time_status",
})

AbstentionReason = Literal[
    "NO_ACTIVE_INDEX",
    "NO_EXACT_HIT",
    "NO_USER_SOURCE_HIT",
    "SOURCE_BINDING_FAILED",
]


def adapt_exact_term_lookup(
    exact_term: str,
    lookup_result: Mapping[str, Any],
    records: Sequence[CorpusRecord],
) -> dict[str, Any]:
    """Return source-bound exact-term candidates or a content-free abstention.

    ``records`` must contain the same checked-in synthetic ``CorpusRecord``
    objects used to prepare the index. Lookup references are checked against
    those source bytes, locators, roles, offsets, hashes, and nullable times.
    No query interpretation, tokenization, ranking, or answer generation is
    performed. The returned ``candidate_evidence`` status is not an M2 answer.
    """
    if not isinstance(exact_term, str):
        raise TypeError("EXACT_TERM_MUST_BE_STRING")
    if not isinstance(lookup_result, Mapping):
        raise TypeError("LOOKUP_RESULT_MUST_BE_MAPPING")
    if not isinstance(records, Sequence) or isinstance(records, (str, bytes)):
        raise TypeError("CORPUS_RECORDS_MUST_BE_SEQUENCE")
    if any(not isinstance(record, CorpusRecord) for record in records):
        raise TypeError("CORPUS_RECORD_REQUIRED")

    term_digest = hashlib.sha256(exact_term.encode("utf-8")).hexdigest()
    if (
        lookup_result.get("lookup_scope") != "LOCAL_SYNTHETIC_BASELINE"
        or lookup_result.get("evaluation_status") != "NOT_EVALUATED"
        or lookup_result.get("index_preparation_status") != "PREPARATION_ONLY"
    ):
        return _abstained("SOURCE_BINDING_FAILED", term_digest)
    lookup_status = lookup_result.get("lookup_status")
    if lookup_status == "ABSTAIN":
        reason = lookup_result.get("abstention_reason")
        if reason in {"NO_ACTIVE_INDEX", "NO_EXACT_HIT"}:
            return _abstained(reason, term_digest)
        return _abstained("SOURCE_BINDING_FAILED", term_digest)

    if (
        lookup_status != "EXACT_HIT"
        or lookup_result.get("lookup_scope") != "LOCAL_SYNTHETIC_BASELINE"
        or lookup_result.get("evaluation_status") != "NOT_EVALUATED"
        or lookup_result.get("index_preparation_status") != "PREPARATION_ONLY"
        or lookup_result.get("term_sha256") != term_digest
        or not _nonempty_string(lookup_result.get("index_identity_id"))
        or not _nonempty_string(lookup_result.get("source_release_ref_id"))
        or not _is_sha256(lookup_result.get("corpus_manifest_sha256"))
        or not _is_sha256(lookup_result.get("lineage_manifest_sha256"))
        or not _is_sha256(lookup_result.get("manifest_sha256"))
        or not isinstance(lookup_result.get("matches"), list)
        or not lookup_result["matches"]
    ):
        return _abstained("SOURCE_BINDING_FAILED", term_digest)

    bound: list[dict[str, Any]] = []
    for match in lookup_result["matches"]:
        if not isinstance(match, Mapping) or set(match) != _LOOKUP_FIELDS:
            return _abstained("SOURCE_BINDING_FAILED", term_digest)
        records_for_match = [
            record for record in records
            if record.corpus_record_id == match["corpus_record_id"]
        ]
        if len(records_for_match) != 1:
            return _abstained("SOURCE_BINDING_FAILED", term_digest)
        record = records_for_match[0]
        if not _posting_binds_record(match, record, exact_term, term_digest):
            return _abstained("SOURCE_BINDING_FAILED", term_digest)
        if record.source_locator.role == "user":
            bound.append(_candidate(match, exact_term, record))

    if not bound:
        return _abstained("NO_USER_SOURCE_HIT", term_digest)

    return {
        "schema_version": EXACT_TERM_CANDIDATE_SCHEMA_VERSION,
        "status": "candidate_evidence",
        "candidate_status": "synthetic_conditional",
        "lookup_scope": "LOCAL_SYNTHETIC_BASELINE",
        "evaluation_status": "NOT_EVALUATED",
        "index_provenance_status": "NOT_VERIFIED_BY_ADAPTER",
        "semantic_support": "NOT_EVALUATED",
        "final_answer_produced": False,
        "exact_term_sha256": term_digest,
        "index_identity_id": lookup_result.get("index_identity_id"),
        "source_release_ref_id": lookup_result.get("source_release_ref_id"),
        "corpus_manifest_sha256": lookup_result.get("corpus_manifest_sha256"),
        "lineage_manifest_sha256": lookup_result.get("lineage_manifest_sha256"),
        "manifest_sha256": lookup_result.get("manifest_sha256"),
        "candidates": bound,
        "abstention_reason": None,
    }


def _posting_binds_record(
    match: Mapping[str, Any],
    record: CorpusRecord,
    exact_term: str,
    term_digest: str,
) -> bool:
    locator = record.source_locator
    span = record.source_span
    if (
        record.schema_version != CORPUS_RECORD_SCHEMA_VERSION
        or record.candidate_status != "synthetic_conditional"
        or not isinstance(record.text, str)
        or record.source_time_status not in {"provided", "unknown"}
        or (record.source_time_status == "unknown") != (locator.source_time is None)
        or (
            record.source_time_status == "provided"
            and (not isinstance(locator.source_time, str) or not locator.source_time.strip())
        )
    ):
        return False
    source_digest = hashlib.sha256(record.text.encode("utf-8")).hexdigest()
    try:
        start = match["start_offset"]
        end = match["end_offset"]
        message_ordinal = match["message_ordinal"]
        source_span_start = span.start_offset
        source_span_end = span.end_offset
    except (AttributeError, TypeError):
        return False
    if any(
        not isinstance(value, int) or isinstance(value, bool)
        for value in (start, end, message_ordinal, source_span_start, source_span_end)
    ):
        return False
    if (
        source_span_start < 0
        or source_span_end < source_span_start
        or source_span_end > len(record.text)
        or span.text_sha256 != source_digest
        or match["source_text_sha256"] != source_digest
        or match["span_sha256"] != term_digest
        or match["start_offset"] < source_span_start
        or match["end_offset"] <= match["start_offset"]
        or match["end_offset"] > source_span_end
        or match["end_offset"] > len(record.text)
        or record.text[match["start_offset"]:match["end_offset"]] != exact_term
        or match["source_record_id"] != locator.source_record_id
        or match["conversation_group_id"] != locator.conversation_group_id
        or match["message_id"] != locator.message_id
        or match["content_part_id"] != locator.content_part_id
        or match["role"] != locator.role
        or message_ordinal != locator.message_ordinal
        or match["source_time"] != locator.source_time
        or match["source_time_status"] != record.source_time_status
    ):
        return False
    return True


def _candidate(match: Mapping[str, Any], exact_term: str, record: CorpusRecord) -> dict[str, Any]:
    locator = record.source_locator
    return {
        "corpus_record_id": record.corpus_record_id,
        "source_record_id": locator.source_record_id,
        "conversation_group_id": locator.conversation_group_id,
        "message_id": locator.message_id,
        "content_part_id": locator.content_part_id,
        "role": locator.role,
        "message_ordinal": locator.message_ordinal,
        "start_offset": match["start_offset"],
        "end_offset": match["end_offset"],
        "exact_text": exact_term,
        "source_time": locator.source_time,
        "source_time_status": record.source_time_status,
        "source_binding": "VERIFIED_AGAINST_PROVIDED_CORPUS_RECORD_BYTES",
        "corpus_record_provenance_status": "CALLER_SUPPLIED_NOT_AUTHENTICATED",
        "semantic_support": "NOT_EVALUATED",
    }


def _abstained(reason: AbstentionReason, term_digest: str) -> dict[str, Any]:
    return {
        "schema_version": EXACT_TERM_CANDIDATE_SCHEMA_VERSION,
        "status": "abstained",
        "candidate_status": "synthetic_conditional",
        "lookup_scope": "LOCAL_SYNTHETIC_BASELINE",
        "evaluation_status": "NOT_EVALUATED",
        "index_provenance_status": "NOT_VERIFIED_BY_ADAPTER",
        "semantic_support": "NOT_EVALUATED",
        "final_answer_produced": False,
        "exact_term_sha256": term_digest,
        "candidates": [],
        "abstention_reason": reason,
    }


def _nonempty_string(value: object) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _is_sha256(value: object) -> bool:
    return (
        isinstance(value, str)
        and len(value) == 64
        and all(character in "0123456789abcdef" for character in value)
    )
