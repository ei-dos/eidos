from __future__ import annotations

import os
from dataclasses import replace
from hashlib import sha256
from pathlib import Path
import sys

import pytest
from sqlalchemy import create_engine, text

from eidos.hlm.embedding import DIMENSIONS, MODEL_REVISION
from eidos.pdm.meaning_catalog import load_approved_catalog, review_draft_catalogs
from eidos.storage.meaning_vectors import (
    _MeaningDefinition,
    _sync_meaning_definitions,
    sync_approved_meaning_vectors,
)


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
