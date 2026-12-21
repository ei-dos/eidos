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
from eidos.ingestion.parser import parse_document
from eidos.storage.repository import PostgresRepository


ROOT = Path(__file__).resolve().parents[2]
RIGHTS_PATH = ROOT / "tests/storage/fixtures/native_span_rights_v2.json"
RIGHTS_SHA256 = "07f49690b72d3878e2d0eead3262e0a8fc4bd4950012fb63e5a9e45110f8c31e"
sys.path.insert(0, str(ROOT / "tests/environment"))
from db_guard import read_env_file, validate_config  # noqa: E402

_TENANTS: set[str] = set()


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


@pytest.fixture(autouse=True)
def cleanup_test_tenants(engine):
    yield
    for tenant in tuple(_TENANTS):
        with engine.begin() as connection:
            connection.execute(text("SELECT set_config('eidos.tenant_id',:tenant,true)"), {"tenant": tenant})
            for table in (
                "eidos_native_span_index", "eidos_native_span_rights", "eidos_active_import_selection_refs",
                "eidos_import_request_items", "eidos_import_requests", "eidos_parser_quarantine_records",
                "eidos_imports", "eidos_source_identity_fences", "eidos_active_import_selections",
            ):
                connection.execute(text(f"DELETE FROM {table} WHERE tenant_id=:tenant"), {"tenant": tenant})
    _TENANTS.clear()


def _authorized_native_import(repo: PostgresRepository) -> tuple[str, str, dict, int, str]:
    manifest_bytes = RIGHTS_PATH.read_bytes()
    assert hashlib.sha256(manifest_bytes).hexdigest() == RIGHTS_SHA256
    rights = json.loads(manifest_bytes)
    assert set(rights["operations"]) == {
        "local_read", "transform", "embed", "index", "query", "rebuild", "delete",
    }
    source = next(item for item in rights["sources"] if item["path"].endswith("native_m1_music.json"))
    source_bytes = (ROOT / source["path"]).read_bytes()
    assert hashlib.sha256(source_bytes).hexdigest() == source["sha256"]
    batch = parse_native_exports(
        [(source["path"], source_bytes)], export_namespace="eidos-m1-span-rights-v1",
        import_intent="eidos-m1-span-index-test-v1",
    )
    conversation = batch.conversations[0]
    baseline_binding = next(item for item in rights["sources"] if item["path"] == "tests/fixtures/m1_synthetic.json")
    baseline_bytes = (ROOT / baseline_binding["path"]).read_bytes()
    assert hashlib.sha256(baseline_bytes).hexdigest() == baseline_binding["sha256"]
    baseline_conversation = parse_document(baseline_bytes)
    baseline_span = next(span for span in baseline_conversation.evidence_spans if span.text == "음악을 좋아해.")
    native_span = conversation.evidence_spans[0]
    assert (native_span.source_message_id, native_span.start, native_span.end,
            native_span.text, native_span.sha256_utf8) == (
        baseline_span.source_message_id, baseline_span.start, baseline_span.end,
        baseline_span.text, baseline_span.sha256_utf8,
    )
    tenant, request_id = f"span-index-{uuid4()}", f"span-index-{uuid4()}"
    _TENANTS.add(tenant)
    repo.prepare_native_request(tenant, request_id, batch.conversations)
    repo.process_native_request(tenant, request_id, batch.conversations)
    selection = repo.set_active_import_selection(tenant, [(request_id, 0)])
    stored = repo.get_request_import(tenant, request_id, 0)
    assert stored is not None
    evidence = repo.get_request_evidence(tenant, request_id, 0)[0]
    assert evidence["exact_text"] == "음악을 좋아해."
    evidence["import_id"] = stored["import"]["import_id"]
    return tenant, request_id, evidence, selection.generation, stored["request_provenance"]["source_sha256"]


def test_versioned_span_index_rebuild_reverse_lookup_and_stale_fences(repo, engine) -> None:
    tenant, request_id, evidence, generation, _source_sha256 = _authorized_native_import(repo)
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
    assert matches[0].source_message_id == "M1"
    assert matches[0].text_sha256 == hashlib.sha256("음악을 좋아해.".encode("utf-8")).hexdigest()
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


def test_rights_withdrawal_tombstone_blocks_old_manifest_and_never_regrants(repo, engine) -> None:
    tenant, request_id, evidence, _generation, source_sha256 = _authorized_native_import(repo)
    other_tenant, other_request, other_evidence, _other_generation, other_source_sha = _authorized_native_import(repo)
    assert source_sha256 == other_source_sha
    rights_bytes = RIGHTS_PATH.read_bytes()
    vector = [0.125, -0.25, 0.5, 0.75]
    repo.index_evidence_span(
        tenant, request_id, 0, evidence["evidence_id"], embedding_version="synthetic-sha-v1",
        vector=vector, rights_manifest_bytes=rights_bytes,
    )
    repo.index_evidence_span(
        other_tenant, other_request, 0, other_evidence["evidence_id"], embedding_version="synthetic-sha-v1",
        vector=vector, rights_manifest_bytes=rights_bytes,
    )
    assert repo.search_indexed_spans(
        tenant, vector, embedding_version="synthetic-sha-v1", rights_manifest_bytes=rights_bytes,
    )

    revoked = repo.withdraw_native_span_rights(
        tenant, source_sha256, rights_manifest_bytes=rights_bytes,
    )
    assert revoked.withdrawn and revoked.source_sha256 == source_sha256
    assert repo.search_indexed_spans(
        tenant, vector, embedding_version="synthetic-sha-v1", rights_manifest_bytes=rights_bytes,
    ) == []
    assert repo.search_indexed_spans(
        other_tenant, vector, embedding_version="synthetic-sha-v1", rights_manifest_bytes=rights_bytes,
    )

    assert repo.process_native_request(
        tenant, request_id, parse_native_exports(
            [("tests/storage/fixtures/native_m1_music.json", (ROOT / "tests/storage/fixtures/native_m1_music.json").read_bytes())],
            export_namespace="eidos-m1-span-rights-v1", import_intent="eidos-m1-span-index-test-v1",
        ).conversations,
    ).replayed
    with pytest.raises(ValueError, match="withdrawn"):
        repo.index_evidence_span(
            tenant, request_id, 0, evidence["evidence_id"], embedding_version="synthetic-sha-v1",
            vector=vector, rights_manifest_bytes=rights_bytes,
        )
    assert repo.search_indexed_spans(
        tenant, vector, embedding_version="synthetic-sha-v1", rights_manifest_bytes=rights_bytes,
    ) == []
    with engine.begin() as connection:
        connection.execute(text("SELECT set_config('eidos.tenant_id',:tenant,true)"), {"tenant": tenant})
        state = connection.execute(text(
            "SELECT state FROM eidos_native_span_rights WHERE tenant_id=:tenant "
            "AND source_sha256=:source AND rights_manifest_sha256=:rights"
        ), {"tenant": tenant, "source": source_sha256, "rights": RIGHTS_SHA256}).scalar_one()
        assert state == "withdrawn"
