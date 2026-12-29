"""Pure evidence-search matching policy; PostgreSQL owns retrieval and authorization."""
from __future__ import annotations

import math
import re
import unicodedata
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from hashlib import sha256
from typing import Any, Literal
from uuid import UUID

from eidos.hlm.embedding import EMBEDDING_VERSION as QWEN_EMBEDDING_VERSION
from eidos.pdm.crosswalk import MUSIC_PREFERENCE_SLOT
from eidos.moonphase.display import display_brightness

LOCAL_LEXICAL_HASH_VERSION = "local-lexical-hash-v1"
LOCAL_LEXICAL_HASH_DIMENSIONS = 64
KEYWORD_VECTOR_MIN_SIMILARITY = 0.35
QWEN_FUSION_MIN_SIMILARITY = 0.50
_LEXICAL_STOP_WORDS = frozenset({
    "a", "an", "and", "are", "as", "at", "be", "been", "but", "by", "can",
    "could", "did", "do", "does", "for", "from", "he", "her", "how", "i",
    "if", "in", "is", "it", "me", "my", "of", "on", "or", "our", "please",
    "she", "should", "tell", "that", "the", "their", "them", "they", "this",
    "those", "to", "us", "was", "we", "were", "what", "when", "where", "which",
    "who", "why", "will", "with", "would", "you", "your",
})


@dataclass(frozen=True)
class SpanIndexMatch:
    tenant_id: str
    index_id: UUID
    request_id: str
    item_order: int
    import_id: UUID
    evidence_id: str
    source_message_id: str
    content_part_id: str
    start_offset: int
    end_offset: int
    text_sha256: str
    source_sha256: str
    source_locator: str
    rights_manifest_sha256: str
    embedding_version: str
    span_transform_version: str
    selection_generation: int
    distance: float


@dataclass(frozen=True)
class FusedSpanMatch:
    tenant_id: str
    request_id: str
    item_order: int
    import_id: UUID
    slot_id: str | None
    evidence_id: str
    source_message_id: str
    content_part_id: str
    start_offset: int
    end_offset: int
    text_sha256: str
    exact_text: str
    direct_match: bool
    similarity: float
    brightness: int
    embedding_version: str


@dataclass(frozen=True)
class KeywordVectorFusionResult:
    decision: Literal["direct", "candidate", "abstain"]
    matches: tuple[FusedSpanMatch, ...]


@dataclass(frozen=True)
class EvidenceSearchResult:
    """Grounded result for the fixed synthetic music-preference search."""

    decision: Literal["supported", "abstain"]
    claim: str | None
    evidence: tuple[dict[str, Any], ...]
    unknown_time_evidence: tuple[dict[str, Any], ...]
    reason: Literal["insufficient", "unknown_time_only", "ambiguous", "unsupported"] | None
    result_id: str


def _local_lexical_hash_vector(value: str, version: str) -> tuple[float, ...] | None:
    if not isinstance(value, str):
        raise ValueError("local lexical hash input must be text")
    if version != LOCAL_LEXICAL_HASH_VERSION:
        raise ValueError("unsupported local lexical hash version")
    if unicodedata.unidata_version != "16.0.0":
        raise RuntimeError("local lexical hash requires Unicode database 16.0.0")
    normalized = unicodedata.normalize("NFKC", value).casefold()
    tokens = re.findall(r"[^\W_]+", normalized, flags=re.UNICODE)
    if not tokens:
        return None
    counts = [0.0] * LOCAL_LEXICAL_HASH_DIMENSIONS
    for token in tokens:
        digest = sha256(version.encode("utf-8") + b"\0" + token.encode("utf-8")).digest()
        bucket = int.from_bytes(digest[:8], "big") % LOCAL_LEXICAL_HASH_DIMENSIONS
        counts[bucket] += 1.0 if digest[8] & 1 == 0 else -1.0
    norm = math.sqrt(sum(count * count for count in counts))
    if not math.isfinite(norm) or norm <= 0:
        return None
    return tuple(count / norm for count in counts)


def _query_lexical_terms(value: str) -> tuple[str, ...]:
    """Return exact content tokens used to prioritize already-indexed spans."""
    normalized = unicodedata.normalize("NFKC", value).casefold()
    return tuple(dict.fromkeys(
        token for token in re.findall(r"[^\W_]+", normalized, flags=re.UNICODE)
        if token not in _LEXICAL_STOP_WORDS
    ))


def fuse_keyword_vector_evidence(
    *, tenant_id: str, request_id: str, item_order: int, source_id: str,
    source_revision: str, source_sha256: str, query_text: str,
    embedding_version: str, start_utc: datetime | None, end_utc: datetime | None,
    keyword: EvidenceSearchResult | None, keyword_rows: Sequence[Mapping[str, Any]],
    vector_hits: Sequence[SpanIndexMatch], request_evidence: Sequence[Mapping[str, Any]],
    stored_import: Mapping[str, Any], import_id: UUID,
) -> KeywordVectorFusionResult:
    """Combine already-authorized SQL results; no I/O or permission grants."""
    keyword_by_id = {
        row["evidence_id"]: {**row, "import_id": str(import_id)} for row in keyword_rows
    }
    evidence_by_id = {
        row["evidence_id"]: {**row, "import_id": str(import_id)} for row in request_evidence
    }
    message_times = {
        row["source_message_id"]: (row["source_time_state"], row["source_time_utc"])
        for row in stored_import["messages"]
    }
    normalized_query = unicodedata.normalize("NFKC", query_text).casefold()
    query_terms = set(_query_lexical_terms(query_text))
    has_music_term = bool(query_terms & {"music", "musical", "음악"})
    positive_context = bool(query_terms & {"enjoy", "like", "love", "prefer", "즐기", "좋아"})
    conflicting_context = bool(
        query_terms & {"hate", "dislike", "detest", "싫어", "not", "never", "no", "않", "안"}
        or re.search(r"\bdon['’]?t\b", normalized_query)
    )
    deduplicated: dict[tuple[str, int, UUID, str, str], FusedSpanMatch] = {}
    hits_by_id = {
        hit.evidence_id: hit for hit in vector_hits
        if hit.tenant_id == tenant_id and hit.request_id == request_id
        and hit.item_order == item_order and hit.source_sha256 == source_sha256
    }
    for evidence_id in dict.fromkeys((*keyword_by_id, *hits_by_id)):
        vector_hit = hits_by_id.get(evidence_id)
        keyword_span = keyword_by_id.get(evidence_id)
        span = keyword_span or evidence_by_id.get(evidence_id)
        if span is None:
            continue
        message_time_state, message_time_utc = message_times.get(span["source_message_id"], (None, None))
        if start_utc is not None:
            if (message_time_state != "known" or message_time_utc is None
                    or not start_utc <= message_time_utc < end_utc):
                continue
        if vector_hit is None and evidence_id not in keyword_by_id:
            continue
        if (span.get("source_id", source_id) != source_id
                or span.get("source_revision", source_revision) != source_revision):
            continue
        if vector_hit is not None and (
            vector_hit.tenant_id != tenant_id or vector_hit.request_id != request_id
            or vector_hit.item_order != item_order or vector_hit.source_sha256 != source_sha256
            or str(vector_hit.import_id) != span.get("import_id", str(vector_hit.import_id))
            or vector_hit.source_message_id != span.get("source_message_id")
            or vector_hit.content_part_id != span.get("content_part_id")
            or vector_hit.start_offset != span.get("start_offset")
            or vector_hit.end_offset != span.get("end_offset")
            or vector_hit.text_sha256 != span.get("text_sha256")
        ):
            continue
        similarity = 0.0 if vector_hit is None else 1.0 - vector_hit.distance
        finite_similarity = (vector_hit is not None and math.isfinite(similarity)
            and -1.0 <= similarity <= 1.0)
        minimum_similarity = (
            QWEN_FUSION_MIN_SIMILARITY
            if embedding_version == QWEN_EMBEDDING_VERSION
            else KEYWORD_VECTOR_MIN_SIMILARITY
        )
        valid_similarity = finite_similarity and similarity >= minimum_similarity
        span_terms = set(_query_lexical_terms(span["exact_text"]))
        exact_lexical_match = bool(
            embedding_version == QWEN_EMBEDDING_VERSION
            and query_terms and query_terms.issubset(span_terms)
        )
        music_direct = bool(
            keyword is not None and keyword.decision == "supported"
            and keyword_span is not None and has_music_term and bool(query_terms & span_terms)
            and positive_context and not conflicting_context
        )
        direct = music_direct or exact_lexical_match
        brightness = display_brightness(similarity) if valid_similarity else 0
        if (vector_hit is None and not direct) or (vector_hit is not None and not valid_similarity and not direct):
            continue
        import_id = vector_hit.import_id if vector_hit is not None else UUID(str(span["import_id"]))
        key = (request_id, item_order, import_id, MUSIC_PREFERENCE_SLOT, evidence_id)
        deduplicated.setdefault(key, FusedSpanMatch(
            tenant_id=tenant_id, request_id=request_id, item_order=item_order,
            import_id=import_id,
            slot_id=MUSIC_PREFERENCE_SLOT if music_direct else None,
            evidence_id=evidence_id, source_message_id=span["source_message_id"],
            content_part_id=span["content_part_id"], start_offset=span["start_offset"],
            end_offset=span["end_offset"], text_sha256=span["text_sha256"],
            exact_text=span["exact_text"], direct_match=direct,
            similarity=similarity if finite_similarity else 0.0, brightness=brightness,
            embedding_version=embedding_version,
        ))
    matches = tuple(deduplicated.values())
    return KeywordVectorFusionResult(
        "direct" if any(hit.direct_match for hit in matches) else "candidate" if matches else "abstain",
        matches,
    )
