"""Pure matching regression: separation must not change existing fusion behavior."""
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from hashlib import sha256
from uuid import UUID

from eidos.hlm.embedding import EMBEDDING_VERSION
from eidos.search import (
    LOCAL_LEXICAL_HASH_VERSION,
    EvidenceSearchResult,
    SpanIndexMatch,
    fuse_keyword_vector_evidence,
)


def test_fusion_keeps_direct_and_semantic_candidates_scoped_to_the_same_evidence():
    tenant, request = "synthetic-tenant", "synthetic-request"
    import_id = UUID(int=1)
    source_id, source_revision, source_sha256 = "synthetic:source", "1", "a" * 64
    text = "I enjoy music."
    digest = sha256(text.encode()).hexdigest()
    day = datetime(2026, 1, 1, tzinfo=timezone.utc)
    row = {"evidence_id": "E1", "source_message_id": "M1", "content_part_id": "P1",
           "start_offset": 0, "end_offset": len(text), "text_sha256": digest,
           "exact_text": text, "source_id": source_id, "source_revision": source_revision}
    hit = SpanIndexMatch(
        tenant, UUID(int=2), request, 0, import_id, "E1", "M1", "P1",
        0, len(text), digest, source_sha256, "fixture#/0", "b" * 64,
        LOCAL_LEXICAL_HASH_VERSION, "whole-validated-span-v1", 1, 0.2,
    )
    supported = EvidenceSearchResult("supported", None, (row,), (), None, "synthetic")
    args = dict(
        tenant_id=tenant, request_id=request, item_order=0, source_id=source_id,
        source_revision=source_revision, source_sha256=source_sha256,
        query_text="I enjoy music.", embedding_version=LOCAL_LEXICAL_HASH_VERSION,
        start_utc=day, end_utc=day + timedelta(days=1), keyword=supported,
        keyword_rows=(row,), vector_hits=(hit,), request_evidence=(row,),
        stored_import={"messages": [{"source_message_id": "M1", "source_time_state": "known",
                                     "source_time_utc": day}]}, import_id=import_id,
    )
    direct = fuse_keyword_vector_evidence(**args)
    assert direct.decision == "direct"
    assert len(direct.matches) == 1 and direct.matches[0].evidence_id == "E1"
    assert direct.matches[0].slot_id == "pdm:slot:fixture:preferences:music"
    assert direct.matches[0].brightness == 80
    paraphrase = fuse_keyword_vector_evidence(**{
        **args,
        "query_text": "I like listening to songs",
    })
    assert paraphrase.decision == "candidate"
    assert len(paraphrase.matches) == 1 and not paraphrase.matches[0].direct_match
    assert paraphrase.matches[0].slot_id is None
    qwen_hit = replace(hit, embedding_version=EMBEDDING_VERSION, distance=1.0 - 0.3919)
    qwen_quasar = fuse_keyword_vector_evidence(**{
        **args,
        "query_text": "quasar",
        "embedding_version": EMBEDDING_VERSION,
        "keyword": None,
        "keyword_rows": (),
        "vector_hits": (qwen_hit,),
    })
    assert qwen_quasar.decision == "abstain" and qwen_quasar.matches == ()
    qwen_low_direct = fuse_keyword_vector_evidence(**{
        **args,
        "embedding_version": EMBEDDING_VERSION,
        "vector_hits": (qwen_hit,),
    })
    assert qwen_low_direct.decision == "direct"
    assert qwen_low_direct.matches[0].brightness == 39
    qwen_songs = fuse_keyword_vector_evidence(**{
        **args,
        "query_text": "I like listening to songs",
        "embedding_version": EMBEDDING_VERSION,
        "keyword": None,
        "keyword_rows": (),
        "vector_hits": (replace(qwen_hit, distance=1.0 - 0.8947),),
    })
    assert qwen_songs.decision == "candidate"
    assert qwen_songs.matches[0].similarity == 0.8947
    assert qwen_songs.matches[0].brightness == 89
    assert qwen_songs.matches[0].slot_id is None
    qwen_direct = fuse_keyword_vector_evidence(**{
        **args,
        "embedding_version": EMBEDDING_VERSION,
        "vector_hits": (replace(qwen_hit, distance=1.0 - 0.9203),),
    })
    assert qwen_direct.decision == "direct"
    assert qwen_direct.matches[0].slot_id == "pdm:slot:fixture:preferences:music"
    assert qwen_direct.matches[0].brightness == 92
    lexical_quasar = fuse_keyword_vector_evidence(**{
        **args,
        "query_text": "quasar",
        "keyword": None,
        "keyword_rows": (),
        "vector_hits": (qwen_hit,),
    })
    assert lexical_quasar.decision == "candidate"
    assert lexical_quasar.matches[0].brightness == 39
    candidate = fuse_keyword_vector_evidence(**{**args, "keyword": None, "keyword_rows": ()})
    assert candidate.decision == "candidate" and not candidate.matches[0].direct_match
    assert fuse_keyword_vector_evidence(**{**args, "keyword": None, "keyword_rows": (),
        "vector_hits": (replace(hit, tenant_id="wrong-tenant"),)}).matches == ()
    assert fuse_keyword_vector_evidence(**{**args, "start_utc": day - timedelta(days=1),
        "end_utc": day}).matches == ()
