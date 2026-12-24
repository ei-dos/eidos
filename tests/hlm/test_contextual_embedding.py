"""Bounded synthetic EIDOS-88 contract tests; no real-user quality claim."""

from __future__ import annotations

import math
import os
from pathlib import Path

import pytest

from eidos.hlm.embedding import (
    DIMENSIONS,
    EMBEDDING_VERSION,
    MODEL_REVISION,
    LocalQwenEmbedding,
    cosine_similarity,
    validated_embedding,
)
from eidos.hlm.resolver import (
    CONTEXTUAL_RESOLVER_VERSION,
    MUSIC_PREFERENCE,
    EvidenceContext,
    HLMResolution,
    resolve_contextual_candidate,
)


class MaxSimilarityEmbedding:
    """A deliberately misleading retrieval signal for context boundary tests."""

    def embed(self, text):
        if "데이터 엔지니어" in text:
            return (0.0, 1.0) + (0.0,) * (DIMENSIONS - 2)
        return (1.0,) + (0.0,) * (DIMENSIONS - 1)


@pytest.mark.parametrize(
    ("utterance", "context", "expected", "reason"),
    [
        ("저는 음악을 좋아해요.", EvidenceContext("user", "direct_user"), "mapped", "direct_support"),
        ("음악이 좋아요.", EvidenceContext("user", "direct_user", source_time_utc=None), "mapped", "direct_support"),
        ('"음악을 좋아해."', EvidenceContext("user", "direct_user", attributed_speaker="other", user_adopted=True, adoption_context="explicitly adopted"), "mapped", "direct_support"),
        ("저는 축구를 좋아해요.", EvidenceContext("user", "direct_user"), "abstain", "unsupported"),
        ("음악을 좋아하지 않아.", EvidenceContext("user", "direct_user"), "abstain", "negated"),
        ('"음악을 좋아해."라고 말했다.', EvidenceContext("user", "quoted_context", attributed_speaker="other"), "abstain", "quoted"),
        ("음악을 좋아해.", EvidenceContext("user", "direct_user", uncertain=True), "abstain", "ambiguous"),
        ("음악을 좋아해.", EvidenceContext("user", "direct_user", conflicting=True), "abstain", "conflicting"),
    ],
)
def test_similarity_alone_cannot_establish_context_or_pdm_support(utterance, context, expected, reason):
    result = resolve_contextual_candidate("synthetic-evidence", utterance, context, MaxSimilarityEmbedding())
    assert isinstance(result, HLMResolution)
    assert result.decision == expected
    assert result.reason_code == reason
    assert result.resolver_version == CONTEXTUAL_RESOLVER_VERSION
    assert result.concept_id == (MUSIC_PREFERENCE if expected == "mapped" else None)




def test_explicit_support_with_dissimilar_vector_still_abstains():
    class DissimilarEmbedding:
        def embed(self, text):
            index = 0 if text == "음악을 좋아해." else 1
            return tuple(1.0 if i == index else 0.0 for i in range(DIMENSIONS))

    result = resolve_contextual_candidate(
        "synthetic", "저는 음악을 좋아해요.",
        EvidenceContext("user", "direct_user"), DissimilarEmbedding(),
    )
    assert result.decision == "abstain"
    assert result.reason_code == "dissimilar"


def test_non_user_source_is_excluded_before_embedding():
    class FailIfEmbedded:
        def embed(self, text):
            raise AssertionError("non-user source reached the model")

    result = resolve_contextual_candidate(
        "synthetic", "음악을 좋아해.", EvidenceContext("assistant", "direct_user"),
        FailIfEmbedded(),
    )
    assert result.reason_code == "non_user_authored"


def test_vector_contract_rejects_wrong_dimension_nonfinite_and_nonunit():
    unit = (1.0,) + (0.0,) * (DIMENSIONS - 1)
    assert validated_embedding(unit) == unit
    assert cosine_similarity(unit, unit) == 1.0
    for bad in ((1.0,), (math.nan,) + unit[1:], (0.5,) + unit[1:]):
        with pytest.raises(ValueError):
            validated_embedding(bad)


def test_pinned_snapshot_only_and_shared_pgvector_repository_contract(tmp_path):
    with pytest.raises(ValueError, match="pinned revision"):
        LocalQwenEmbedding(tmp_path)
    calls = []

    class Repo:
        def index_evidence_span(self, *args, **kwargs):
            assert load_calls == ["loaded"]
            assert callable(kwargs["vector"])
            assert len(kwargs["vector"]()) == DIMENSIONS
            calls.append(("index", args, kwargs))
            return "indexed"

        def search_indexed_spans(self, *args, **kwargs):
            calls.append(("search", args, kwargs))
            return ["hit"]

    # Exercise the same public pgvector adapter while avoiding model load here.
    adapter = object.__new__(LocalQwenEmbedding)
    load_calls = []
    adapter.load = lambda: load_calls.append("loaded")
    adapter.embed = MaxSimilarityEmbedding().embed
    assert adapter.index_evidence(Repo(), "tenant", "request", 0, "E1", "music", rights_manifest_bytes=b"rights") == "indexed"
    assert adapter.search_evidence(Repo(), "tenant", "music", rights_manifest_bytes=b"rights", request_id="request", item_order=0) == ["hit"]
    assert [call[0] for call in calls] == ["index", "search"]
    assert all(call[2]["embedding_version"] == EMBEDDING_VERSION for call in calls)
    assert len(calls[1][1][1]) == DIMENSIONS


def test_pinned_model_korean_examples_locally(monkeypatch):
    path = os.environ.get("EIDOS_QWEN_SNAPSHOT")
    if not path:
        pytest.skip("local pinned model snapshot not configured")
    monkeypatch.setenv("HF_HUB_OFFLINE", "1")
    monkeypatch.setenv("TRANSFORMERS_OFFLINE", "1")
    assert Path(path).name == MODEL_REVISION
    model = LocalQwenEmbedding(path)
    anchor = model.embed("음악을 좋아해.")
    batched = model.embed_many(("음악을 좋아해.", "저는 음악을 좋아해요."))
    assert len(batched) == 2
    assert cosine_similarity(anchor, batched[0]) > 0.9999
    assert cosine_similarity(model.embed("저는 음악을 좋아해요."), batched[1]) > 0.9999
    for text in ("저는 음악을 좋아해요.", "음악이 좋아요.", "음악을 즐긴다."):
        result = resolve_contextual_candidate("synthetic", text, EvidenceContext("user", "direct_user"), model)
        assert result.decision == "mapped"
    for text in ("저는 축구를 좋아해요.", "음악을 좋아하지 않아.", '"음악을 좋아해."라고 말했다.'):
        result = resolve_contextual_candidate("synthetic", text, EvidenceContext("user", "direct_user"), model)
        assert result.decision == "abstain"
