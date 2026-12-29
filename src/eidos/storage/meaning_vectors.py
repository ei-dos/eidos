"""Versioned PostgreSQL storage for the approved global PDM meaning catalog."""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from hashlib import sha256

from sqlalchemy import Engine, text

from eidos.hlm.embedding import (
    MODEL_REVISION,
    LocalQwenEmbedding,
    validated_embedding,
)
from eidos.paths import ONTOLOGY_CATALOG_ROOT
from eidos.pdm.meaning_catalog import (
    APPROVED_CANDIDATE_VERSION,
    APPROVED_MAP_VERSION,
    ASSIGNMENT_RULES,
    ApprovedCatalog,
    ApprovedMeaning,
    load_approved_catalog,
)

_SHA256 = re.compile(r"^[0-9a-f]{64}$")
_MIN_APPROVED_COSINE_SIMILARITY = 0.60


@dataclass(frozen=True, slots=True)
class MeaningVectorSyncResult:
    written_count: int
    reused_count: int
    meaning_ids: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class MeaningVectorSearchHit:
    meaning_id: str
    cosine_similarity: float


@dataclass(frozen=True, slots=True)
class _MeaningDefinition:
    meaning_id: str
    map_version: str
    definition: str
    definition_sha256: str


def _contract_digest() -> str:
    payload = {"map_version": APPROVED_MAP_VERSION, "assignment_rules": ASSIGNMENT_RULES}
    raw = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return sha256(raw).hexdigest()


def _validated_approved_catalog(catalog: ApprovedCatalog) -> tuple[ApprovedMeaning, ...]:
    if not isinstance(catalog, ApprovedCatalog):
        raise ValueError("only an approved meaning catalog may be indexed")
    if (catalog.candidate_version != APPROVED_CANDIDATE_VERSION
            or catalog.map_version != APPROVED_MAP_VERSION
            or catalog.map_contract_sha256 != _contract_digest()
            or catalog.approved_count != 10_800
            or len(catalog.meanings) != catalog.approved_count
            or catalog.screen_connected_count != 0):
        raise ValueError("approved meaning catalog identity is mismatched")
    seen: set[str] = set()
    for meaning in catalog.meanings:
        if (not isinstance(meaning, ApprovedMeaning)
                or meaning.map_version != catalog.map_version
                or not meaning.production_id.startswith("pdm:v0.7-m4/")
                or meaning.production_id in seen
                or not isinstance(meaning.definition, str) or not meaning.definition.strip()
                or not isinstance(meaning.definition_sha256, str)
                or not _SHA256.fullmatch(meaning.definition_sha256)
                or sha256(meaning.definition.encode("utf-8")).hexdigest() != meaning.definition_sha256
                or not isinstance(meaning.rule_sha256, str)
                or not _SHA256.fullmatch(meaning.rule_sha256)):
            raise ValueError("approved meaning identity or definition hash is mismatched")
        seen.add(meaning.production_id)
    return catalog.meanings


def sync_approved_meaning_vectors(
    engine: Engine,
    catalog: ApprovedCatalog,
    embedder: LocalQwenEmbedding,
    *,
    meaning_ids: Iterable[str] | None = None,
) -> MeaningVectorSyncResult:
    """Embed and persist selected approved definitions, recomputing only changes.

    The caller supplies the catalog object and an already configured pinned
    local model. Catalog data is reloaded from the repository's canonical
    approved path and compared in full before any inference.
    Existing hashes are read in a short connection; changed definitions are
    embedded after that connection closes. Only then does a guarded bulk write
    begin, so model loading and inference never run under database locks.
    """
    trusted_catalog_root = ONTOLOGY_CATALOG_ROOT
    trusted_catalog = load_approved_catalog(trusted_catalog_root)
    if catalog != trusted_catalog:
        raise ValueError("meaning catalog differs from the trusted PM-approved catalog")
    approved = _validated_approved_catalog(catalog)
    if (not isinstance(embedder, LocalQwenEmbedding)
            or embedder.snapshot_dir.name != MODEL_REVISION):
        raise TypeError("meaning vectors require a verified pinned LocalQwenEmbedding")
    approved_by_id = {meaning.production_id: meaning for meaning in approved}
    requested = tuple(approved_by_id) if meaning_ids is None else tuple(meaning_ids)
    if (any(not isinstance(item, str) for item in requested)
            or len(requested) != len(set(requested))
            or any(item not in approved_by_id for item in requested)):
        raise ValueError("meaning_ids must be unique IDs from the approved catalog")
    if not requested:
        return MeaningVectorSyncResult(0, 0, ())

    definitions = tuple(_MeaningDefinition(
        meaning_id=item.production_id,
        map_version=item.map_version,
        definition=item.definition,
        definition_sha256=item.definition_sha256,
    ) for item in (approved_by_id[meaning_id] for meaning_id in requested))
    return _sync_meaning_definitions(
        engine, catalog.map_version, MODEL_REVISION, definitions, embedder.embed,
        embed_many=embedder.embed_many,
    )


class ApprovedMeaningVectorSearcher:
    """Reuse one byte-verified approved public catalog for a bounded projection."""
    def __init__(self, engine: Engine):
        self.engine = engine
        catalog = load_approved_catalog(ONTOLOGY_CATALOG_ROOT)
        meanings = _validated_approved_catalog(catalog)
        self._meanings = meanings
        self._axis_params = {}
        self._params = {"meaning_ids": [m.production_id for m in meanings],
                        "definition_hashes": [m.definition_sha256 for m in meanings],
                        "map_version": catalog.map_version, "model_revision": MODEL_REVISION,
                        "min_similarity": _MIN_APPROVED_COSINE_SIMILARITY}

    def search(self, query_vector: Sequence[float], *, top_k: int = 10,
               allowed_axes: frozenset[str] | None = None, min_similarity: float = _MIN_APPROVED_COSINE_SIMILARITY) -> tuple[MeaningVectorSearchHit, ...]:
        if isinstance(top_k, bool) or not isinstance(top_k, int) or not 1 <= top_k <= 100:
            raise ValueError("top_k must be an integer from 1 through 100")
        query = validated_embedding(query_vector)
        if not isinstance(min_similarity,(float,int)) or isinstance(min_similarity,bool) or not 0 <= min_similarity <= 1:
            raise ValueError("invalid similarity threshold")
        params = self._params
        if allowed_axes is not None:
            axes = frozenset(allowed_axes)
            if not axes or not axes <= {m.production_id.split("/")[1] for m in self._meanings}:
                raise ValueError("unknown approved axes")
            if axes not in self._axis_params:
                scope = tuple(m for m in self._meanings if m.production_id.split("/")[1] in axes)
                self._axis_params[axes] = dict(params,meaning_ids=[m.production_id for m in scope],definition_hashes=[m.definition_sha256 for m in scope])
            params=self._axis_params[axes]
        with self.engine.connect() as connection:
            result = connection.execute(text(
                "WITH approved(meaning_id,definition_sha256) AS ("
                "SELECT * FROM unnest(CAST(:meaning_ids AS text[]),CAST(:definition_hashes AS text[]))"
                ") SELECT v.meaning_id,1.0-(v.embedding <=> CAST(:query_vector AS vector(1024))) "
                "AS cosine_similarity FROM eidos_meaning_vectors AS v "
                "JOIN approved AS a ON a.meaning_id=v.meaning_id "
                "AND a.definition_sha256=v.definition_sha256 "
                "WHERE v.map_version=:map_version AND v.model_revision=:model_revision "
                "AND 1.0-(v.embedding <=> CAST(:query_vector AS vector(1024))) >= :min_similarity "
                "ORDER BY cosine_similarity DESC,v.meaning_id ASC LIMIT :top_k"
            ), dict(params, query_vector="["+",".join(format(v,".17g") for v in query)+"]",top_k=top_k,min_similarity=min_similarity)).mappings().all()
        return tuple(MeaningVectorSearchHit(meaning_id=r["meaning_id"],cosine_similarity=float(r["cosine_similarity"])) for r in result)


def search_approved_meaning_vectors(engine: Engine, query_vector: Sequence[float], *, top_k: int = 10) -> tuple[MeaningVectorSearchHit, ...]:
    """One-shot exact approved catalog search; batch callers reuse the searcher."""
    return ApprovedMeaningVectorSearcher(engine).search(query_vector, top_k=top_k)


def _sync_meaning_definitions(
    engine: Engine,
    map_version: str,
    model_revision: str,
    meanings: Sequence[_MeaningDefinition],
    embed: Callable[[str], Sequence[float]],
    *,
    embed_many: Callable[[Sequence[str]], Sequence[Sequence[float]]] | None = None,
) -> MeaningVectorSyncResult:
    """Shared persistence primitive; caller validates its production/test catalog."""
    if not meanings:
        return MeaningVectorSyncResult(0, 0, ())
    if model_revision != MODEL_REVISION or not map_version:
        raise ValueError("meaning vector version identity is invalid")
    requested = tuple(item.meaning_id for item in meanings)
    if (len(requested) != len(set(requested))
            or any(item.map_version != map_version
                   or not isinstance(item.definition, str) or not item.definition.strip()
                   or not isinstance(item.definition_sha256, str)
                   or not _SHA256.fullmatch(item.definition_sha256)
                   or sha256(item.definition.encode("utf-8")).hexdigest() != item.definition_sha256
                   for item in meanings)):
        raise ValueError("meaning vector definition or map identity is mismatched")
    current = {}
    with engine.connect() as connection:
        with connection.begin():
            existing = connection.execute(text(
                "SELECT meaning_id,definition_sha256 FROM eidos_meaning_vectors "
                "WHERE map_version=:map_version AND model_revision=:model_revision "
                "AND meaning_id=ANY(:meaning_ids)"
            ), {"map_version": map_version,
                "model_revision": model_revision, "meaning_ids": list(requested)}).mappings().all()
            current = {row["meaning_id"]: row["definition_sha256"] for row in existing}
    changed = [item for item in meanings if current.get(item.meaning_id) != item.definition_sha256]
    updates, inserts = [], []
    if embed_many is None:
        vectors = tuple(validated_embedding(embed(item.definition)) for item in changed)
    elif changed:
        vectors = tuple(validated_embedding(vector) for vector in embed_many(
            tuple(item.definition for item in changed)
        ))
        if len(vectors) != len(changed):
            raise ValueError("embedding batch count differs from changed meanings")
    else:
        vectors = ()
    for item, vector in zip(changed, vectors, strict=True):
        params = {
            "meaning_id": item.meaning_id,
            "map_version": map_version,
            "model_revision": model_revision,
            "definition_sha256": item.definition_sha256,
            "expected_definition_sha256": current.get(item.meaning_id),
            "embedding": "[" + ",".join(format(value, ".17g") for value in vector) + "]",
        }
        (updates if item.meaning_id in current else inserts).append(params)
    if updates or inserts:
        with engine.begin() as connection:
            updated = connection.execute(text(
                "UPDATE eidos_meaning_vectors SET definition_sha256=:definition_sha256,"
                "embedding=CAST(:embedding AS vector(1024)),updated_at=now() "
                "WHERE meaning_id=:meaning_id AND map_version=:map_version "
                "AND model_revision=:model_revision AND definition_sha256=:expected_definition_sha256"
            ), updates) if updates else None
            inserted = connection.execute(text(
                "INSERT INTO eidos_meaning_vectors "
                "(meaning_id,map_version,model_revision,definition_sha256,embedding) "
                "VALUES (:meaning_id,:map_version,:model_revision,:definition_sha256,"
                "CAST(:embedding AS vector(1024))) ON CONFLICT (meaning_id,map_version,model_revision) "
                "DO NOTHING"
            ), inserts) if inserts else None
            if ((updated is not None and updated.rowcount != len(updates))
                    or (inserted is not None and inserted.rowcount != len(inserts))):
                raise RuntimeError("meaning vector changed concurrently; retry against the current approved catalog")
    return MeaningVectorSyncResult(len(changed), len(requested) - len(changed), requested)
