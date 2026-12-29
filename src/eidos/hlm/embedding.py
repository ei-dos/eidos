"""One local, versioned embedding contract for HLM/PDM evidence and pgvector.

The caller supplies an already downloaded snapshot at the pinned revision. This
module never downloads model files or sends text to a service. Both indexed
evidence and queries use the same unmodified UTF-8 text, last-token pooling,
L2 normalization, and cosine similarity. Similarity is candidate evidence only.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from hashlib import sha256
from pathlib import Path
from threading import Lock
from typing import Protocol

MODEL_ID = "Qwen/Qwen3-Embedding-0.6B"
MODEL_REVISION = "97b0c614be4d77ee51c0cef4e5f07c00f9eb65b3"
EMBEDDING_VERSION = f"qwen3-embedding-0.6b:{MODEL_REVISION}:last-token-l2-512-v1"
DIMENSIONS = 1024
MAX_TOKENS = 512
MAX_CHARS = 4096
MODEL_FILE_SHA256 = {
    "config.json": "b5bf1f51fc45be473a54718cef92448d90a1be001bf9b9a44b8c7f10a19feaa9",
    "tokenizer.json": "def76fb086971c7867b829c23a26261e38d9d74e02139253b38aeb9df8b4b50a",
    "tokenizer_config.json": "253153d0738ceb4c668d2eff957714dd2bea0b56de772a9fdccd96cbf517e6a0",
    "vocab.json": "ca10d7e9fb3ed18575dd1e277a2579c16d108e32f27439684afa0e10b1440910",
    "merges.txt": "8831e4f1a044471340f7c0a83d7bd71306a5b867e95fd870f74d0c5308a904d5",
    "model.safetensors": "0437e45c94563b09e13cb7a64478fc406947a93cb34a7e05870fc8dcd48e23fd",
}


def validated_embedding(vector: Sequence[float]) -> tuple[float, ...]:
    """Require a finite, unit-length vector under the pinned 1024-d contract."""
    if isinstance(vector, (str, bytes)) or len(vector) != DIMENSIONS:
        raise ValueError("Qwen embedding must have 1024 dimensions")
    if any(isinstance(value, bool) for value in vector):
        raise ValueError("Qwen embedding values must be numbers")
    values = tuple(float(value) for value in vector)
    if not all(math.isfinite(value) for value in values):
        raise ValueError("Qwen embedding must be finite")
    if not math.isclose(math.sqrt(math.fsum(v * v for v in values)), 1.0, abs_tol=1e-4):
        raise ValueError("Qwen embedding must be L2 normalized")
    return values


def cosine_similarity(left: Sequence[float], right: Sequence[float]) -> float:
    """Cosine for validated normalized vectors; never an assignment decision."""
    a, b = validated_embedding(left), validated_embedding(right)
    return max(-1.0, min(1.0, math.fsum(x * y for x, y in zip(a, b, strict=True))))


class SpanVectorRepository(Protocol):
    def index_evidence_span(self, tenant_id, request_id, item_order, evidence_id, *, embedding_version, vector, rights_manifest_bytes): ...
    def search_indexed_spans(self, tenant_id, query_vector, *, embedding_version, rights_manifest_bytes, limit, request_id, item_order): ...


class EmbeddingModel(Protocol):
    def embed(self, text: str) -> tuple[float, ...]: ...


class LocalQwenEmbedding:
    """CPU-only local model, shared by HLM interpretation and PDM evidence lookup.

    No remote model ID is passed to Transformers. Callers must first acquire the
    pinned snapshot separately and supply its local path. The model is loaded
    once per instance. CPU keeps the bounded runtime measurement reproducible.
    """

    def __init__(self, snapshot_dir: Path | str) -> None:
        snapshot = Path(snapshot_dir)
        if snapshot.name != MODEL_REVISION or not snapshot.is_dir():
            raise ValueError("model snapshot must be a local directory at the pinned revision")
        for name, expected_sha in MODEL_FILE_SHA256.items():
            file_path = snapshot / name
            if not file_path.is_file():
                raise ValueError(f"pinned model snapshot is missing {name}")
            digest = sha256()
            with file_path.open("rb") as handle:
                for chunk in iter(lambda: handle.read(1024 * 1024), b""):
                    digest.update(chunk)
            if digest.hexdigest() != expected_sha:
                raise ValueError(f"pinned model snapshot has altered {name}")
        self.snapshot_dir = snapshot
        self._tokenizer = None
        self._model = None
        self._load_lock = Lock()

    def load(self) -> None:
        # FastAPI's synchronous routes can enter the same model concurrently.
        # Publish both fully initialized objects once; failed loads remain retryable.
        if self._model is not None:
            return
        with self._load_lock:
            if self._model is not None:
                return
            from transformers import AutoModel, AutoTokenizer

            tokenizer = AutoTokenizer.from_pretrained(
                str(self.snapshot_dir), local_files_only=True, trust_remote_code=False
            )
            model = AutoModel.from_pretrained(
                str(self.snapshot_dir), local_files_only=True, trust_remote_code=False
            ).to("cpu").eval()
            if model.config.hidden_size != DIMENSIONS:
                raise ValueError("pinned model hidden size differs from 1024")
            self._tokenizer, self._model = tokenizer, model

    def embed(self, text: str) -> tuple[float, ...]:
        return self.embed_many((text,))[0]

    def embed_many(self, texts: Sequence[str]) -> tuple[tuple[float, ...], ...]:
        """Encode bounded local batches with the same pooling contract as embed."""
        if isinstance(texts, (str, bytes)) or any(
            not isinstance(text, str) or not text.strip() or len(text) > MAX_CHARS
            for text in texts
        ):
            raise ValueError("embedding input must be nonempty local text within 4096 characters")
        if not texts:
            return ()
        self.load()
        import torch

        vectors: list[tuple[float, ...]] = []
        for start in range(0, len(texts), 16):
            inputs = self._tokenizer(
                list(texts[start:start + 16]), padding=True, truncation=True,
                max_length=MAX_TOKENS, return_tensors="pt",
            )
            with torch.inference_mode():
                output = self._model(**inputs)
                last_index = inputs["attention_mask"].sum(dim=1) - 1
                pooled = output.last_hidden_state[
                    torch.arange(last_index.shape[0]), last_index
                ]
                normalized = torch.nn.functional.normalize(pooled.float(), p=2, dim=1)
            vectors.extend(validated_embedding(row.tolist()) for row in normalized)
        return tuple(vectors)

    def index_evidence(self, repo: SpanVectorRepository, tenant_id: str, request_id: str,
                       item_order: int, evidence_id: str, text: str, *, rights_manifest_bytes: bytes):
        """Use the existing rights/lineage-gated PostgreSQL pgvector write path."""
        # Model loading handles no evidence text and must not hold a database
        # transaction open. Only the inference callback runs after the exact
        # rights, source, withdrawal and active-selection checks inside the repo.
        self.load()
        return repo.index_evidence_span(
            tenant_id, request_id, item_order, evidence_id,
            embedding_version=EMBEDDING_VERSION, vector=lambda: self.embed(text),
            rights_manifest_bytes=rights_manifest_bytes,
        )

    def search_evidence(self, repo: SpanVectorRepository, tenant_id: str, query_text: str,
                        *, rights_manifest_bytes: bytes, request_id: str, item_order: int,
                        limit: int = 10):
        """Use the same vector contract through the existing pgvector read path."""
        return repo.search_indexed_spans(
            tenant_id, self.embed(query_text), embedding_version=EMBEDDING_VERSION,
            rights_manifest_bytes=rights_manifest_bytes, request_id=request_id,
            item_order=item_order, limit=limit,
        )
