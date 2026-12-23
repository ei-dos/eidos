from __future__ import annotations

import os
from dataclasses import replace
from hashlib import sha256
from pathlib import Path
import sys
from uuid import uuid4

import pytest
from sqlalchemy import create_engine, text

from eidos.hlm.embedding import DIMENSIONS, MODEL_REVISION, validated_embedding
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


@pytest.fixture
def tenant_id(engine):
    tenant = f"meaning-vector-{uuid4()}"
    yield tenant
    with engine.begin() as connection:
        connection.execute(text("SELECT set_config('eidos.tenant_id',:tenant,true)"), {"tenant": tenant})
        connection.execute(text("DELETE FROM eidos_meaning_vectors WHERE tenant_id=:tenant"), {"tenant": tenant})


def test_approved_meaning_vector_is_bound_and_unchanged_replay_skips_embedding(engine, tenant_id):
    tenant = tenant_id
    catalog = load_approved_catalog(ROOT / "docs/ontology/base-meanings")
    meaning = catalog.meanings[0]
    calls: list[str] = []
    vector = validated_embedding([1.0] + [0.0] * (DIMENSIONS - 1))

    def embed(definition: str):
        assert engine.pool.checkedout() == 0
        calls.append(definition)
        return vector

    first = sync_approved_meaning_vectors(
        engine, tenant, catalog, embed, model_revision=MODEL_REVISION,
        meaning_ids=(meaning.production_id,),
    )
    replay = sync_approved_meaning_vectors(
        engine, tenant, catalog, embed, model_revision=MODEL_REVISION,
        meaning_ids=(meaning.production_id,),
    )

    assert first.written_count == 1 and first.reused_count == 0
    assert replay.written_count == 0 and replay.reused_count == 1
    assert calls == [meaning.definition]
    with engine.begin() as connection:
        connection.execute(text("SELECT set_config('eidos.tenant_id',:tenant,true)"), {"tenant": tenant})
        row = connection.execute(text(
            "SELECT meaning_id,map_version,model_revision,definition_sha256,vector_dims(embedding) AS dimensions "
            "FROM eidos_meaning_vectors WHERE tenant_id=:tenant AND meaning_id=:meaning"
        ), {"tenant": tenant, "meaning": meaning.production_id}).mappings().one()
    assert (row["meaning_id"], row["map_version"], row["model_revision"], row["definition_sha256"],
            row["dimensions"]) == (
        meaning.production_id, catalog.map_version, MODEL_REVISION, meaning.definition_sha256, DIMENSIONS,
    )
    with engine.begin() as connection:
        connection.execute(text("SELECT set_config('eidos.tenant_id',:tenant,true)"), {"tenant": f"{tenant}-other"})
        assert connection.execute(text(
            "SELECT count(*) FROM eidos_meaning_vectors WHERE tenant_id=:tenant"
        ), {"tenant": tenant}).scalar_one() == 0


def test_unapproved_or_mismatched_catalog_is_rejected_before_embedding(engine):
    catalog = load_approved_catalog(ROOT / "docs/ontology/base-meanings")
    draft = review_draft_catalogs(ROOT / "docs/ontology/base-meanings")
    tenant = f"meaning-vector-invalid-{uuid4()}"
    embed_calls: list[str] = []
    embed = lambda definition: embed_calls.append(definition) or [1.0] + [0.0] * (DIMENSIONS - 1)

    with pytest.raises(ValueError, match="approved meaning catalog"):
        sync_approved_meaning_vectors(
            engine, tenant, draft, embed, meaning_ids=(catalog.meanings[0].production_id,),
        )
    mismatch = replace(
        catalog,
        meanings=(replace(catalog.meanings[0], map_version="pdm-map:wrong"), *catalog.meanings[1:]),
    )
    with pytest.raises(ValueError, match="identity or definition hash"):
        sync_approved_meaning_vectors(
            engine, tenant, mismatch, embed,
            meaning_ids=(catalog.meanings[0].production_id,),
        )
    assert embed_calls == []
    with pytest.raises(ValueError, match="L2 normalized"):
        sync_approved_meaning_vectors(
            engine, tenant, catalog, lambda _definition: [0.0] * DIMENSIONS,
            meaning_ids=(catalog.meanings[0].production_id,),
        )


def test_synthetic_approved_definition_change_recomputes_only_changed_meaning(engine, tenant_id):
    tenant = tenant_id
    map_version = "pdm-map:e90-test-approved:changed-definition-v1"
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
        engine, tenant, map_version, MODEL_REVISION, (first, second), embed,
    )
    unchanged = _sync_meaning_definitions(
        engine, tenant, map_version, MODEL_REVISION, (first, second), embed,
    )
    changed_text = "synthetic approved definition one revised"
    changed_first = replace(first, definition=changed_text, definition_sha256=sha256(changed_text.encode()).hexdigest())
    recomputed = _sync_meaning_definitions(
        engine, tenant, map_version, MODEL_REVISION, (changed_first, second), embed,
    )

    assert (initial.written_count, initial.reused_count) == (2, 0)
    assert (unchanged.written_count, unchanged.reused_count) == (0, 2)
    assert (recomputed.written_count, recomputed.reused_count) == (1, 1)
    assert calls == [first_text, second_text, changed_text]
    with engine.begin() as connection:
        connection.execute(text("SELECT set_config('eidos.tenant_id',:tenant,true)"), {"tenant": tenant})
        rows = connection.execute(text(
            "SELECT meaning_id,definition_sha256,embedding::text AS embedding_text "
            "FROM eidos_meaning_vectors WHERE tenant_id=:tenant AND map_version=:map ORDER BY meaning_id"
        ), {"tenant": tenant, "map": map_version}).mappings().all()
    assert [row["meaning_id"] for row in rows] == [first.meaning_id, second.meaning_id]
    assert rows[0]["definition_sha256"] == changed_first.definition_sha256
    assert rows[1]["definition_sha256"] == second.definition_sha256
    first_components = [float(row["embedding_text"].strip("[]").split(",")[0]) for row in rows]
    assert first_components == [1.0, 0.0]
