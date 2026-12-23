from __future__ import annotations

import os
from dataclasses import replace
from hashlib import sha256
from pathlib import Path
import sys

import pytest
from sqlalchemy import event
from sqlalchemy import create_engine, text

from eidos.hlm.embedding import DIMENSIONS, MODEL_REVISION
from eidos.pdm.meaning_catalog import load_approved_catalog, review_draft_catalogs
from eidos.storage.meaning_vectors import (
    _MeaningDefinition,
    _sync_meaning_definitions,
    sync_approved_meaning_vectors,
)
from eidos.storage import meaning_vectors as meaning_vector_storage


ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests/environment"))
from db_guard import read_env_file, validate_config  # noqa: E402


@pytest.fixture(scope="session")
def engine():
    values = read_env_file(ROOT / ".env")
    validate_config(values)
    url = os.environ.get("DATABASE_URL", values["EIDOS_DATABASE_URL"])
    validate_config({**values, "EIDOS_DATABASE_URL": url})
    created = create_engine(url, pool_pre_ping=True)
    yield created
    created.dispose()


def test_public_sync_requires_verified_pinned_local_model():
    catalog = load_approved_catalog(ROOT / "docs/ontology/base-meanings")
    with pytest.raises(TypeError, match="verified pinned LocalQwenEmbedding"):
        sync_approved_meaning_vectors(None, catalog, lambda _definition: [1.0] + [0.0] * (DIMENSIONS - 1))


def test_unapproved_or_mismatched_catalog_is_rejected_before_embedding(engine):
    catalog = load_approved_catalog(ROOT / "docs/ontology/base-meanings")
    draft = review_draft_catalogs(ROOT / "docs/ontology/base-meanings")
    embed_calls: list[str] = []
    untrusted_model = lambda definition: embed_calls.append(definition) or [1.0] + [0.0] * (DIMENSIONS - 1)

    with pytest.raises(ValueError, match="trusted PM-approved catalog"):
        sync_approved_meaning_vectors(
            engine, draft, untrusted_model,
        )
    definition = "forged definition under an approved production ID"
    forged = replace(
        catalog,
        meanings=(replace(catalog.meanings[0], definition=definition,
                          definition_sha256=sha256(definition.encode()).hexdigest()),
                  *catalog.meanings[1:]),
    )
    with pytest.raises(ValueError, match="trusted PM-approved catalog"):
        sync_approved_meaning_vectors(
            engine, forged, untrusted_model,
        )
    assert embed_calls == []
    with pytest.raises(TypeError, match="verified pinned LocalQwenEmbedding"):
        sync_approved_meaning_vectors(engine, catalog, untrusted_model)
    assert embed_calls == []


def test_synthetic_approved_definition_change_recomputes_only_changed_meaning(engine):
    map_version = "pdm-map:e90-test-approved:changed-definition-v1"
    with engine.begin() as connection:
        connection.execute(text(
            "DELETE FROM eidos_meaning_vectors WHERE map_version=:map AND model_revision=:model"
        ), {"map": map_version, "model": MODEL_REVISION})
    first_text, second_text = "synthetic approved definition one", "synthetic approved definition two"
    first = _MeaningDefinition("e90-test/meaning-1", map_version, first_text, sha256(first_text.encode()).hexdigest())
    second = _MeaningDefinition("e90-test/meaning-2", map_version, second_text, sha256(second_text.encode()).hexdigest())
    calls: list[str] = []

    def embed(definition: str):
        assert engine.pool.checkedout() == 0
        calls.append(definition)
        axis = 0 if definition.startswith("synthetic approved definition one") else 1
        return [1.0 if index == axis else 0.0 for index in range(DIMENSIONS)]

    initial = _sync_meaning_definitions(
        engine, map_version, MODEL_REVISION, (first, second), embed,
    )
    unchanged = _sync_meaning_definitions(
        engine, map_version, MODEL_REVISION, (first, second), embed,
    )
    changed_text = "synthetic approved definition one revised"
    changed_first = replace(first, definition=changed_text, definition_sha256=sha256(changed_text.encode()).hexdigest())
    recomputed = _sync_meaning_definitions(
        engine, map_version, MODEL_REVISION, (changed_first, second), embed,
    )

    assert (initial.written_count, initial.reused_count) == (2, 0)
    assert (unchanged.written_count, unchanged.reused_count) == (0, 2)
    assert (recomputed.written_count, recomputed.reused_count) == (1, 1)
    assert calls == [first_text, second_text, changed_text]
    with engine.begin() as connection:
        rows = connection.execute(text(
            "SELECT meaning_id,definition_sha256,embedding::text AS embedding_text "
            "FROM eidos_meaning_vectors WHERE map_version=:map ORDER BY meaning_id"
        ), {"map": map_version}).mappings().all()
    assert [row["meaning_id"] for row in rows] == [first.meaning_id, second.meaning_id]
    assert rows[0]["definition_sha256"] == changed_first.definition_sha256
    assert rows[1]["definition_sha256"] == second.definition_sha256
    first_components = [float(row["embedding_text"].strip("[]").split(",")[0]) for row in rows]
    assert first_components == [1.0, 0.0]


def test_search_uses_only_exact_approved_vectors_with_raw_cosine_and_stable_ties(engine):
    catalog = load_approved_catalog(ROOT / "docs/ontology/base-meanings")
    approved = sorted(catalog.meanings, key=lambda item: item.production_id)[:9]
    map_version = catalog.map_version
    model_revision = MODEL_REVISION

    def vector(cosine: float) -> str:
        values = [cosine, (1.0 - cosine * cosine) ** 0.5] + [0.0] * (DIMENSIONS - 2)
        return "[" + ",".join(format(value, ".17g") for value in values) + "]"

    seeds = [
        (approved[0], map_version, model_revision, approved[0].definition_sha256, vector(1.0)),
        (approved[1], map_version, model_revision, approved[1].definition_sha256, vector(0.8)),
        (approved[2], map_version, model_revision, approved[2].definition_sha256, vector(0.8)),
        (approved[3], map_version, model_revision, approved[3].definition_sha256, vector(0.6)),
        (approved[4], map_version, model_revision, approved[4].definition_sha256, vector(0.599)),
        (approved[5], map_version, model_revision, "f" * 64, vector(0.99)),
        (approved[6], "pdm-map:e92-wrong", model_revision, approved[6].definition_sha256, vector(0.98)),
        (approved[7], map_version, "qwen3-e92-wrong", approved[7].definition_sha256, vector(0.97)),
    ]
    draft_id = "e92-draft/not-approved"
    draft_text = "draft meaning excluded from approved vector results"
    with engine.begin() as connection:
        connection.execute(text(
            "DELETE FROM eidos_meaning_vectors WHERE meaning_id=ANY(:meaning_ids)"
        ), {"meaning_ids": [item.production_id for item in approved] + [draft_id]})
        for meaning, row_map, revision, definition_hash, embedding in seeds:
            connection.execute(text(
                "INSERT INTO eidos_meaning_vectors "
                "(meaning_id,map_version,model_revision,definition_sha256,embedding) "
                "VALUES (:meaning_id,:map_version,:model_revision,:definition_sha256,"
                "CAST(:embedding AS vector(1024)))"
            ), {"meaning_id": meaning.production_id, "map_version": row_map,
                "model_revision": revision, "definition_sha256": definition_hash, "embedding": embedding})
        connection.execute(text(
            "INSERT INTO eidos_meaning_vectors "
            "(meaning_id,map_version,model_revision,definition_sha256,embedding) "
            "VALUES (:meaning_id,:map_version,:model_revision,:definition_sha256,CAST(:embedding AS vector(1024)))"
        ), {"meaning_id": draft_id, "map_version": map_version, "model_revision": model_revision,
            "definition_sha256": sha256(draft_text.encode()).hexdigest(), "embedding": vector(0.995)})

    statements: list[str] = []

    def record_sql(_connection, _cursor, statement, _parameters, _context, _executemany):
        statements.append(statement)

    event.listen(engine, "before_cursor_execute", record_sql)
    try:
        hits = meaning_vector_storage.search_approved_meaning_vectors(
            engine, [1.0] + [0.0] * (DIMENSIONS - 1), top_k=10, min_similarity=0.60,
        )
        top_two = meaning_vector_storage.search_approved_meaning_vectors(
            engine, [1.0] + [0.0] * (DIMENSIONS - 1), top_k=2, min_similarity=0.60,
        )
    finally:
        event.remove(engine, "before_cursor_execute", record_sql)

    expected = [approved[index].production_id for index in (0, 1, 2, 3)]
    assert [hit.meaning_id for hit in hits] == expected
    assert [hit.cosine_similarity for hit in hits] == pytest.approx([1.0, 0.8, 0.8, 0.6], abs=1e-6)
    assert [hit.meaning_id for hit in top_two] == expected[:2]
    kinds = [statement.lstrip().split(maxsplit=1)[0].upper() for statement in statements]
    assert set(kinds) <= {"SELECT", "WITH", "BEGIN", "COMMIT", "ROLLBACK"}
    reads = [statement for statement, kind in zip(statements, kinds, strict=True)
             if kind in {"SELECT", "WITH"}]
    assert reads and all("eidos_meaning_vectors" in statement for statement in reads)
    assert all("eidos_source" not in statement and "eidos_pdm" not in statement for statement in reads)


def test_batch_embedding_receives_only_changed_definitions(engine):
    map_version = "pdm-map:e90-test-approved:batch-v1"
    with engine.begin() as connection:
        connection.execute(text("DELETE FROM eidos_meaning_vectors WHERE map_version=:map"),
                           {"map": map_version})
    first = _MeaningDefinition("e90-test/batch-1", map_version, "first synthetic meaning",
                               sha256(b"first synthetic meaning").hexdigest())
    second = _MeaningDefinition("e90-test/batch-2", map_version, "second synthetic meaning",
                                sha256(b"second synthetic meaning").hexdigest())
    batches = []

    def embed_many(texts):
        batches.append(tuple(texts))
        return tuple((1.0,) + (0.0,) * (DIMENSIONS - 1) for _ in texts)

    def no_single_embed(_text):
        raise AssertionError("batch path called single-text embedding")

    first_result = _sync_meaning_definitions(
        engine, map_version, MODEL_REVISION, (first, second), no_single_embed, embed_many=embed_many,
    )
    replay = _sync_meaning_definitions(
        engine, map_version, MODEL_REVISION, (first, second), no_single_embed, embed_many=embed_many,
    )
    assert (first_result.written_count, replay.reused_count) == (2, 2)
    assert batches == [(first.definition, second.definition)]
