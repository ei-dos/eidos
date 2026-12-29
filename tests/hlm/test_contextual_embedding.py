"""Local embedding interface and vector contract regressions."""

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
class MaxSimilarityEmbedding:
    """A deliberately misleading retrieval signal for context boundary tests."""

    def embed(self, text):
        if "데이터 엔지니어" in text:
            return (0.0, 1.0) + (0.0,) * (DIMENSIONS - 2)
        return (1.0,) + (0.0,) * (DIMENSIONS - 1)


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


def test_concurrent_first_inference_loads_only_one_local_model(monkeypatch, tmp_path):
    import sys
    import threading
    import time
    from concurrent.futures import ThreadPoolExecutor
    from types import SimpleNamespace
    calls={"tokenizer":0,"model":0}
    class Model:
        config=SimpleNamespace(hidden_size=DIMENSIONS)
        def to(self, device):
            assert device == "cpu"
            return self
        def eval(self): return self
    class TokenizerFactory:
        @staticmethod
        def from_pretrained(*_args, **kwargs):
            assert kwargs["local_files_only"] and not kwargs["trust_remote_code"]
            calls["tokenizer"]+=1
            return object()
    class ModelFactory:
        @staticmethod
        def from_pretrained(*_args, **kwargs):
            assert kwargs["local_files_only"] and not kwargs["trust_remote_code"]
            calls["model"]+=1
            time.sleep(.04)
            return Model()
    monkeypatch.setitem(sys.modules,"transformers",SimpleNamespace(AutoModel=ModelFactory,AutoTokenizer=TokenizerFactory))
    adapter=object.__new__(LocalQwenEmbedding)
    adapter.snapshot_dir=tmp_path
    adapter._model=adapter._tokenizer=None
    adapter._load_lock=threading.Lock()
    simultaneous=threading.Barrier(2)
    def load():
        simultaneous.wait(timeout=2)
        adapter.load()
        return adapter._model
    with ThreadPoolExecutor(max_workers=2) as pool:
        first,second=pool.submit(load),pool.submit(load)
        assert first.result(timeout=3) is second.result(timeout=3)
    assert calls=={"tokenizer":1,"model":1}
