from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import sys
from uuid import uuid4

import pytest
from sqlalchemy import create_engine, text

from eidos.ingestion.native import parse_native_exports
from eidos.storage.repository import PostgresRepository


ROOT = Path(__file__).resolve().parents[2]
RIGHTS_PATH = ROOT / "tests/storage/fixtures/native_span_rights.json"
RIGHTS_SHA256 = "64f041c7fa0046f2d4f10575c58033b41d82992d832b9fad05709bcda122ab2b"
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
def repo(engine):
    return PostgresRepository(engine)


def _authorized_native_import(repo: PostgresRepository) -> tuple[str, str, dict, int]:
    manifest_bytes = RIGHTS_PATH.read_bytes()
    assert hashlib.sha256(manifest_bytes).hexdigest() == RIGHTS_SHA256
    rights = json.loads(manifest_bytes)
    assert set(rights["operations"]) == {
        "local_read", "transform", "embed", "index", "query", "rebuild", "delete",
    }
    source = rights["sources"][0]
    source_bytes = (ROOT / source["path"]).read_bytes()
    assert hashlib.sha256(source_bytes).hexdigest() == source["sha256"]
    batch = parse_native_exports(
        [(source["path"], source_bytes)], export_namespace="eidos-m1-span-rights-v1",
        import_intent="eidos-m1-span-index-test-v1",
    )
    conversation = batch.conversations[0]
    tenant, request_id = f"span-index-{uuid4()}", f"span-index-{uuid4()}"
    repo.prepare_native_request(tenant, request_id, batch.conversations)
    repo.process_native_request(tenant, request_id, batch.conversations)
    selection = repo.set_active_import_selection(tenant, [(request_id, 0)])
    stored = repo.get_request_import(tenant, request_id, 0)
    assert stored is not None
    evidence = repo.get_request_evidence(tenant, request_id, 0)[0]
    evidence["import_id"] = stored["import"]["import_id"]
    return tenant, request_id, evidence, selection.generation


def test_versioned_span_index_rebuild_reverse_lookup_and_stale_fences(repo, engine) -> None:
    tenant, request_id, evidence, generation = _authorized_native_import(repo)
    import_id = evidence["import_id"]
    rights_bytes = RIGHTS_PATH.read_bytes()
    vector = [0.125, -0.25, 0.5, 0.75]
    indexed = repo.index_evidence_span(
        tenant, request_id, 0, evidence["evidence_id"], embedding_version="synthetic-sha-v1",
        vector=vector, rights_manifest_bytes=rights_bytes,
    )
    repeated = repo.index_evidence_span(
        tenant, request_id, 0, evidence["evidence_id"], embedding_version="synthetic-sha-v1",
        vector=vector, rights_manifest_bytes=rights_bytes,
    )
    assert repeated.index_id == indexed.index_id and repeated.replayed
    with pytest.raises(ValueError, match="conflicts"):
        repo.index_evidence_span(
            tenant, request_id, 0, evidence["evidence_id"], embedding_version="synthetic-sha-v1",
            vector=[0.25, -0.25, 0.5, 0.75], rights_manifest_bytes=rights_bytes,
        )

    matches = repo.search_indexed_spans(
        tenant, vector, embedding_version="synthetic-sha-v1",
        rights_manifest_bytes=rights_bytes,
    )
    assert len(matches) == 1
    assert (matches[0].tenant_id, matches[0].import_id, matches[0].evidence_id) == (
        tenant, import_id, evidence["evidence_id"],
    )
    assert matches[0].source_message_id == evidence["source_message_id"]
    assert matches[0].content_part_id == evidence["content_part_id"]
    assert (matches[0].start_offset, matches[0].end_offset, matches[0].text_sha256) == (
        evidence["start_offset"], evidence["end_offset"], evidence["text_sha256"],
    )
    assert matches[0].selection_generation == generation
    with pytest.raises(ValueError, match="dimension"):
        repo.search_indexed_spans(
            tenant, [0.1, 0.2], embedding_version="synthetic-sha-v1",
            rights_manifest_bytes=rights_bytes,
        )
    assert repo.search_indexed_spans(
        f"other-{tenant}", vector, embedding_version="synthetic-sha-v1",
        rights_manifest_bytes=rights_bytes,
    ) == []

    with pytest.raises(ValueError, match="frozen approved version"):
        repo.search_indexed_spans(
            tenant, vector, embedding_version="synthetic-sha-v1",
            rights_manifest_bytes=rights_bytes + b" ",
        )
    with pytest.raises(ValueError, match="frozen approved version"):
        repo.index_evidence_span(
            tenant, request_id, 0, evidence["evidence_id"], embedding_version="synthetic-sha-v1",
            vector=vector, rights_manifest_bytes=rights_bytes + b" ",
        )

    other_version = repo.index_evidence_span(
        tenant, request_id, 0, evidence["evidence_id"], embedding_version="synthetic-sha-v2",
        vector=[-0.5, 0.25, 0.125, 0.0], rights_manifest_bytes=rights_bytes,
    )
    assert other_version.index_id != indexed.index_id
    assert repo.search_indexed_spans(
        tenant, vector, embedding_version="synthetic-sha-v2",
        rights_manifest_bytes=rights_bytes,
    )[0].embedding_version == "synthetic-sha-v2"

    changed_selection = repo.set_active_import_selection(tenant, [])
    assert changed_selection.generation > generation
    assert repo.search_indexed_spans(
        tenant, vector, embedding_version="synthetic-sha-v1",
        rights_manifest_bytes=rights_bytes,
    ) == []
    with pytest.raises(ValueError, match="currently selected"):
        repo.index_evidence_span(
            tenant, request_id, 0, evidence["evidence_id"], embedding_version="synthetic-sha-v1",
            vector=vector, rights_manifest_bytes=rights_bytes,
        )
    renewed_selection = repo.set_active_import_selection(tenant, [(request_id, 0)])
    renewed = repo.index_evidence_span(
        tenant, request_id, 0, evidence["evidence_id"], embedding_version="synthetic-sha-v1",
        vector=vector, rights_manifest_bytes=rights_bytes,
    )
    assert renewed.index_id != indexed.index_id and not renewed.replayed
    current = repo.search_indexed_spans(
        tenant, vector, embedding_version="synthetic-sha-v1",
        rights_manifest_bytes=rights_bytes,
    )
    assert len(current) == 1 and current[0].selection_generation == renewed_selection.generation
    assert repo.delete_request(tenant, request_id)
    assert repo.search_indexed_spans(
        tenant, vector, embedding_version="synthetic-sha-v1",
        rights_manifest_bytes=rights_bytes,
    ) == []
    with engine.begin() as connection:
        connection.execute(text("SELECT set_config('eidos.tenant_id',:tenant,true)"), {"tenant": tenant})
        assert connection.execute(text(
            "SELECT count(*) FROM eidos_native_span_index WHERE tenant_id=:tenant"
        ), {"tenant": tenant}).scalar_one() == 0
