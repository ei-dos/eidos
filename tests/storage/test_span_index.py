from __future__ import annotations

import hashlib
import json
import math
import os
import re
import sys
import unicodedata
from pathlib import Path
from uuid import uuid4

import pytest
from sqlalchemy import create_engine, text

from eidos.hlm.embedding import DIMENSIONS, EMBEDDING_VERSION, LocalQwenEmbedding
from eidos.ingestion.native import parse_native_exports
from eidos.storage.repository import LOCAL_LEXICAL_HASH_VERSION, PostgresRepository

ROOT = Path(__file__).resolve().parents[2]
RIGHTS_PATH = ROOT / "tests/storage/fixtures/native_span_rights_v2.json"
RIGHTS_SHA256 = "e6c23c54c561f9dc5122f0ba8e188abf53043775fd3e43ec6ef7f5582f93e8ca"
UNICODE_SOURCE_PATH = ROOT / "tests/storage/fixtures/native_unicode_music.json"
UNICODE_RIGHTS_PATH = ROOT / "tests/storage/fixtures/native_unicode_span_rights_v1.json"
UNICODE_RIGHTS_SHA256 = "cd3933e08cc040fa220aee7bc022f42d5d0f2110b8730749553639b3816efb72"
sys.path.insert(0, str(ROOT / "tests/environment"))
from db_guard import read_env_file, validate_config  # noqa: E402

_TENANTS: set[str] = set()


def test_shared_local_qwen_vector_uses_existing_rights_gated_pgvector_index(repo, engine, monkeypatch):
    snapshot = os.environ.get("EIDOS_QWEN_SNAPSHOT")
    if not snapshot:
        pytest.skip("local pinned model snapshot not configured")
    tenant, request_id, evidence, _generation, source_sha = _authorized_native_import(repo)
    model = LocalQwenEmbedding(snapshot)
    rights = RIGHTS_PATH.read_bytes()

    written = model.index_evidence(
        repo, tenant, request_id, 0, evidence["evidence_id"], evidence["exact_text"],
        rights_manifest_bytes=rights,
    )
    replayed = model.index_evidence(
        repo, tenant, request_id, 0, evidence["evidence_id"], evidence["exact_text"],
        rights_manifest_bytes=rights,
    )
    matches = model.search_evidence(
        repo, tenant, evidence["exact_text"], rights_manifest_bytes=rights,
        request_id=request_id, item_order=0,
    )

    assert written.replayed is False
    assert replayed.index_id == written.index_id and replayed.replayed is True
    assert [match.evidence_id for match in matches] == [evidence["evidence_id"]]
    assert matches[0].embedding_version == EMBEDDING_VERSION
    assert matches[0].distance < 1e-5
    with engine.begin() as connection:
        connection.execute(text("SELECT set_config('eidos.tenant_id',:tenant,true)"), {"tenant": tenant})
        dimension = connection.execute(text(
            "SELECT vector_dims(embedding) FROM eidos_native_span_index "
            "WHERE tenant_id=:tenant AND index_id=:index_id"
        ), {"tenant": tenant, "index_id": written.index_id}).scalar_one()
    assert dimension == DIMENSIONS
    assert repo.withdraw_native_span_rights(
        tenant, source_sha, rights_manifest_bytes=rights,
    ).withdrawn
    embed_calls = []
    monkeypatch.setattr(model, "embed", lambda _text: embed_calls.append("called") or (1.0,))
    with pytest.raises(ValueError, match="withdrawn"):
        model.index_evidence(
            repo, tenant, request_id, 0, evidence["evidence_id"], evidence["exact_text"],
            rights_manifest_bytes=rights,
        )
    assert embed_calls == []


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
def cleanup_test_tenants(request):
    if "engine" not in request.fixturenames:
        yield
        return
    engine = request.getfixturevalue("engine")
    yield
    for tenant in tuple(_TENANTS):
        with engine.begin() as connection:
            connection.execute(text("SELECT set_config('eidos.tenant_id',:tenant,true)"), {"tenant": tenant})
            for table in (
                "eidos_moonphase_snapshots", "eidos_active_import_selection_refs",
                "eidos_native_span_index", "eidos_native_span_rights", "eidos_active_import_selections",
                "eidos_import_request_items", "eidos_import_requests", "eidos_parser_quarantine_records",
                "eidos_imports", "eidos_source_identity_fences",
            ):
                connection.execute(text(f"DELETE FROM {table} WHERE tenant_id=:tenant"), {"tenant": tenant})
    _TENANTS.clear()


@pytest.fixture
def owner_rights_repo(tmp_path):
    from v08_pilot import validate_values

    values = read_env_file(ROOT / "tests" / "environment" / ".env.v08.example")
    validate_values(values)
    owner_engine = create_engine(values["EIDOS_V08_DATABASE_URL"], pool_pre_ping=True)
    try:
        with owner_engine.connect() as connection:
            actual = connection.execute(text(
                "SELECT current_database(),current_user,"
                "(SELECT rolsuper FROM pg_roles WHERE rolname=current_user),"
                "(SELECT extversion FROM pg_extension WHERE extname='vector')"
            )).one()
        if actual != ("eidos_v08_synthetic_test", "eidos_v08_synthetic_app", False, "0.8.7"):
            pytest.skip("the isolated v0.8 synthetic PostgreSQL target is unavailable")
    except Exception as error:
        pytest.skip(
            "the isolated v0.8 synthetic PostgreSQL target is unavailable: "
            f"{type(error).__name__}"
        )
    try:
        yield PostgresRepository(owner_engine), owner_engine, tmp_path
    finally:
        owner_engine.dispose()


def _cleanup_owner_tenant(engine, tenant_id: str) -> None:
    with engine.begin() as connection:
        connection.execute(text("SELECT set_config('eidos.tenant_id',:tenant,true)"),
                           {"tenant": tenant_id})
        for table in (
            "eidos_moonphase_snapshots", "eidos_active_import_selection_refs",
            "eidos_native_span_index", "eidos_native_span_rights",
            "eidos_active_import_selections", "eidos_import_request_items",
            "eidos_import_requests", "eidos_parser_quarantine_records", "eidos_imports",
            "eidos_source_identity_fences",
        ):
            connection.execute(text(f"DELETE FROM {table} WHERE tenant_id=:tenant"),
                               {"tenant": tenant_id})


def test_owner_local_index_and_read_are_exact_tenant_source_and_current_grant(
    owner_rights_repo,
) -> None:
    import hashlib
    import json

    from e101_source import authored_two_file_export
    from eidos.application.owner_local_rights import (
        OwnerLocalRightsConfig,
        load_current_owner_local_grant,
        owner_local_grant_provider,
    )

    repo, owner_engine, tmp_path = owner_rights_repo
    tenant_a, tenant_b = f"e101-owner-a-{uuid4()}", f"e101-owner-b-{uuid4()}"
    request_a, request_b = f"eidos-v08-admin-{uuid4().hex}", f"eidos-v08-admin-{uuid4().hex}"
    try:
        files, _synthetic_fixture_manifest = authored_two_file_export()
        for tenant, request_id in ((tenant_a, request_a), (tenant_b, request_b)):
            batch = parse_native_exports(
                files, export_namespace=request_id,
                import_intent="eidos-101-owner-local-rights-synthetic-v1",
            )
            selected_conversations = (batch.conversations[0], batch.conversations[2])
            repo.prepare_native_request(tenant, request_id, selected_conversations)
            repo.process_native_request(tenant, request_id, selected_conversations)
            repo.set_active_import_selection(tenant, [(request_id, 0), (request_id, 1)])

        metadata = repo.get_request(tenant_a, request_a)
        source_pairs = sorted({
            (item["source_sha256"], item["source_locator"].split("#/", 1)[0])
            for item in metadata["items"]
        })
        assert len(source_pairs) == 2
        grant_bytes = json.dumps({
            "grant_version": "eidos-owner-local-rights-v1",
            "grant_id": "synthetic-owner-local-pg-test",
            "status": "active",
            "purpose": "owner_local_pilot",
            "scope": "local_only",
            "operations": ["project", "index", "read"],
            "request_namespace": request_a,
            "sources": [
                {"source_sha256": source_sha256, "file_locator": file_locator}
                for source_sha256, file_locator in source_pairs
            ],
        }, sort_keys=True, separators=(",", ":")).encode("utf-8")
        grant_sha256 = hashlib.sha256(grant_bytes).hexdigest()
        grant_path = tmp_path / "synthetic-owner-grant.json"
        grant_path.write_bytes(grant_bytes)
        grant_path.chmod(0o600)
        provider = owner_local_grant_provider(OwnerLocalRightsConfig(
            grant_path, grant_sha256, tenant_a,
        ))
        assert provider is not None and provider() is not None

        # The real account entry no longer reads full imports or text to derive
        # dates and choice numbers. Observe only the synthetic SQL statements.
        from dataclasses import replace
        from sqlalchemy import event
        from datetime import timezone
        statements = []
        def record_statement(conn, cursor, statement, parameters, context, executemany):
            statements.append(statement)
        event.listen(owner_engine, "before_cursor_execute", record_statement)
        try:
            bulk = repo.read_owner_selection_metadata(tenant_a, owner_local_rights_provider=provider, include_days=True)
        finally:
            event.remove(owner_engine, "before_cursor_execute", record_statement)
        expected = repo.get_active_import_selection(tenant_a)
        assert bulk.generation == expected.generation and bulk.selected_count == 2
        assert [(a.request_id,a.item_order,a.import_id) for a in bulk.aliases] == list(expected.aliases)
        assert len(statements) <= 6
        assert all("eidos_content_parts" not in st and "eidos_evidence_spans" not in st for st in statements)
        for alias in bulk.aliases:
            prior = repo.get_request_import(tenant_a, alias.request_id, alias.item_order)
            days = sorted({row["source_time_utc"].astimezone(timezone.utc).date() for row in prior["messages"] if row["source_time_utc"] is not None})
            assert alias.known_utc_days == tuple(days)
        current = provider()
        restricted = replace(current, source_pairs=tuple(pair for pair in current.source_pairs if pair[0] == metadata["items"][1]["source_sha256"]))
        narrowed = repo.read_owner_selection_metadata(tenant_a, owner_local_rights_provider=lambda: restricted)
        assert [a.choice for a in narrowed.aliases] == [2]
        assert repo.read_owner_selection_metadata(tenant_b, owner_local_rights_provider=provider).aliases == ()
        rights_checks = iter((current, None))
        assert repo.read_owner_selection_metadata(tenant_a, owner_local_rights_provider=lambda: next(rights_checks), include_days=True).aliases == ()

        from fastapi import FastAPI
        from fastapi.testclient import TestClient
        from eidos.api.auth import Principal, current_principal
        from eidos.api.routes.search import register_search_routes
        options_app = FastAPI()
        options_app.state.repository = repo
        options_app.state.owner_local_rights_config = OwnerLocalRightsConfig(grant_path, grant_sha256, tenant_a)
        options_app.dependency_overrides[current_principal] = lambda: Principal(tenant_a, pilot_user_session=True)
        register_search_routes(options_app, "unused", enable_legacy_fixture=False)
        with TestClient(options_app) as client:
            response = client.get("/v1/evidence/options")
            assert response.status_code == 200
            assert response.json()["selection_generation"] == bulk.generation
            assert [row["choice"] for row in response.json()["conversations"]] == [1, 2]
            assert all(row["time_options"][-1]["label"] == "Any time" for row in response.json()["conversations"])
            grant_path.write_bytes(grant_bytes + b" ")
            assert client.get("/v1/evidence/options").json()["conversations"] == []
            grant_path.write_bytes(grant_bytes)

        item_a = metadata["items"][0]
        evidence_a = repo.get_request_evidence(tenant_a, request_a, item_a["item_order"])[0]
        vector = [1.0] + [0.0] * 63
        written = repo.index_evidence_span(
            tenant_a, request_a, item_a["item_order"], evidence_a["evidence_id"],
            embedding_version="eidos-101-synthetic-vector-v1", vector=vector,
            rights_manifest_bytes=None, owner_local_rights_provider=provider,
        )
        matches_a = repo.search_indexed_spans(
            tenant_a, vector, embedding_version="eidos-101-synthetic-vector-v1",
            rights_manifest_bytes=None, request_id=request_a,
            item_order=item_a["item_order"], owner_local_rights_provider=provider,
        )
        assert not written.replayed
        assert [match.evidence_id for match in matches_a] == [evidence_a["evidence_id"]]

        provider_calls = 0

        def revoke_before_fusion_returns():
            nonlocal provider_calls
            provider_calls += 1
            return None if provider_calls == 4 else provider()

        fused = repo.search_keyword_vector_fusion(
            tenant_a, request_a, item_a["item_order"],
            source_id=item_a["source_id"], source_revision=item_a["source_revision"],
            source_sha256=item_a["source_sha256"], query_text="synthetic music query",
            query_vector=vector, embedding_version="eidos-101-synthetic-vector-v1",
            rights_manifest_bytes=None, owner_local_rights_provider=revoke_before_fusion_returns,
        )
        assert provider_calls == 4
        assert fused.matches == ()

        item_b = repo.get_request(tenant_b, request_b)["items"][0]
        evidence_b = repo.get_request_evidence(tenant_b, request_b, item_b["item_order"])[0]
        with pytest.raises(ValueError, match="not authorized"):
            repo.index_evidence_span(
                tenant_b, request_b, item_b["item_order"], evidence_b["evidence_id"],
                embedding_version="eidos-101-synthetic-vector-v1", vector=vector,
                rights_manifest_bytes=None, owner_local_rights_provider=provider,
            )
        assert repo.search_indexed_spans(
            tenant_b, vector, embedding_version="eidos-101-synthetic-vector-v1",
            rights_manifest_bytes=None, request_id=request_b,
            item_order=item_b["item_order"], owner_local_rights_provider=provider,
        ) == []

        grant_path.write_bytes(grant_bytes)
        item_a_second = metadata["items"][1]
        evidence_a_second = repo.get_request_evidence(
            tenant_a, request_a, item_a_second["item_order"],
        )[0]

        def revoke_during_embedding():
            grant_path.write_bytes(grant_bytes + b" ")
            return vector

        with pytest.raises(ValueError, match="changed before indexing"):
            repo.index_evidence_span(
                tenant_a, request_a, item_a_second["item_order"], evidence_a_second["evidence_id"],
                embedding_version="eidos-101-synthetic-vector-v1", vector=revoke_during_embedding,
                rights_manifest_bytes=None, owner_local_rights_provider=provider,
            )
        assert repo.search_indexed_spans(
            tenant_a, vector, embedding_version="eidos-101-synthetic-vector-v1",
            rights_manifest_bytes=None, request_id=request_a,
            item_order=item_a_second["item_order"], owner_local_rights_provider=provider,
        ) == []

        grant_path.write_bytes(grant_bytes + b" ")
        assert load_current_owner_local_grant(OwnerLocalRightsConfig(
            grant_path, grant_sha256, tenant_a,
        )) is None
        with pytest.raises(ValueError, match="not authorized"):
            repo.index_evidence_span(
                tenant_a, request_a, item_a["item_order"], evidence_a["evidence_id"],
                embedding_version="eidos-101-synthetic-vector-v1", vector=vector,
                rights_manifest_bytes=None, owner_local_rights_provider=provider,
            )
        assert repo.search_indexed_spans(
            tenant_a, vector, embedding_version="eidos-101-synthetic-vector-v1",
            rights_manifest_bytes=None, request_id=request_a,
            item_order=item_a["item_order"], owner_local_rights_provider=provider,
        ) == []
        assert repo.read_owner_selection_metadata(tenant_a, owner_local_rights_provider=provider).aliases == ()
        # An active correct grant cannot override a persisted withdrawal.
        grant_path.write_bytes(grant_bytes)
        with owner_engine.begin() as connection:
            connection.execute(text("SELECT set_config('eidos.tenant_id',:tenant,true)"), {"tenant": tenant_a})
            connection.execute(text("UPDATE eidos_native_span_rights SET state='withdrawn',withdrawn_at=now() WHERE tenant_id=:tenant AND source_sha256=:digest"), {"tenant": tenant_a,"digest":item_a["source_sha256"]})
        assert [a.choice for a in repo.read_owner_selection_metadata(tenant_a, owner_local_rights_provider=provider).aliases] == [2]
    finally:
        _cleanup_owner_tenant(owner_engine, tenant_a)
        _cleanup_owner_tenant(owner_engine, tenant_b)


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
    native_span = conversation.evidence_spans[0]
    assert (conversation.conversation_id, native_span.source_message_id, native_span.evidence_id,
            native_span.text) == (
        "native-api-conversation", "native-api-user",
        "native-evidence:native-api-conversation:native-api-user:part:0",
        "I enjoy listening to music.",
    )
    tenant, request_id = f"span-index-{uuid4()}", f"span-index-{uuid4()}"
    _TENANTS.add(tenant)
    repo.prepare_native_request(tenant, request_id, batch.conversations)
    repo.process_native_request(tenant, request_id, batch.conversations)
    selection = repo.set_active_import_selection(tenant, [(request_id, 0)])
    stored = repo.get_request_import(tenant, request_id, 0)
    assert stored is not None
    evidence = repo.get_request_evidence(tenant, request_id, 0)[0]
    assert evidence["evidence_id"] == "native-evidence:native-api-conversation:native-api-user:part:0"
    assert evidence["exact_text"] == "I enjoy listening to music."
    evidence["import_id"] = stored["import"]["import_id"]
    return tenant, request_id, evidence, selection.generation, stored["request_provenance"]["source_sha256"]


def _local_lexical_hash_vector(value: str, version: str = "local-lexical-hash-v1") -> list[float]:
    assert unicodedata.unidata_version == "16.0.0"
    normalized = unicodedata.normalize("NFKC", value).casefold()
    counts = [0.0] * 64
    for token in re.findall(r"[^\W_]+", normalized, flags=re.UNICODE):
        digest = hashlib.sha256(version.encode("utf-8") + b"\0" + token.encode("utf-8")).digest()
        bucket = int.from_bytes(digest[:8], "big") % 64
        counts[bucket] += 1.0 if digest[8] & 1 == 0 else -1.0
    norm = math.sqrt(sum(count * count for count in counts))
    assert norm > 0
    return [count / norm for count in counts]


def test_keyword_vector_fusion_deduplicates_approved_native_evidence_with_similarity(repo, engine) -> None:
    from datetime import date, datetime, timezone

    from native_search_state import seed_native_search_snapshot

    tenant, request_id, evidence, _generation, source_sha256 = _authorized_native_import(repo)
    stored = repo.get_request_import(tenant, request_id, 0)
    assert stored is not None
    source_id = stored["import"]["source_id"]
    source_revision = stored["import"]["source_revision"]
    seed_native_search_snapshot(
        repo, tenant_id=tenant, request_id=request_id, item_order=0,
        start_date=date(2026, 1, 1), end_date=date(2026, 1, 2), timezone_name="UTC",
    )
    version = "local-lexical-hash-v1"
    query_text = "I enjoy hearing music"
    rights_bytes = RIGHTS_PATH.read_bytes()
    # Establish the approved active rights tombstone, then remove the vector row
    # to exercise keyword support when no embedding is indexed.
    repo.index_evidence_span(
        tenant, request_id, 0, evidence["evidence_id"], embedding_version=version,
        vector=_local_lexical_hash_vector(evidence["exact_text"], version), rights_manifest_bytes=rights_bytes,
    )
    with engine.begin() as connection:
        connection.execute(text("SELECT set_config('eidos.tenant_id',:tenant,true)"), {"tenant": tenant})
        connection.execute(text(
            "DELETE FROM eidos_native_span_index WHERE tenant_id=:tenant AND request_id=:request"
        ), {"tenant": tenant, "request": request_id})
    keyword_only = repo.search_keyword_vector_fusion(
        tenant, request_id, 0, source_id=source_id, source_revision=source_revision,
        source_sha256=source_sha256, query_text=query_text, embedding_version=version,
        rights_manifest_bytes=rights_bytes,
    )
    assert keyword_only.decision == "direct" and len(keyword_only.matches) == 1
    assert keyword_only.matches[0].direct_match and keyword_only.matches[0].brightness == 0
    assert keyword_only.matches[0].similarity == 0.0
    repo.index_evidence_span(
        tenant, request_id, 0, evidence["evidence_id"], embedding_version=version,
        vector=_local_lexical_hash_vector(evidence["exact_text"], version), rights_manifest_bytes=rights_bytes,
    )

    def projection_counts() -> tuple[int, int, int]:
        with engine.begin() as connection:
            connection.execute(text("SELECT set_config('eidos.tenant_id',:tenant,true)"), {"tenant": tenant})
            return tuple(connection.execute(text(
                "SELECT (SELECT count(*) FROM eidos_pdm_observations WHERE tenant_id=:tenant),"
                "(SELECT count(*) FROM eidos_pdm_memberships WHERE tenant_id=:tenant),"
                "(SELECT count(*) FROM eidos_moonphase_snapshots WHERE tenant_id=:tenant)"
            ), {"tenant": tenant}).one())

    before_search = projection_counts()

    result = repo.search_keyword_vector_fusion(
        tenant, request_id, 0, source_id=source_id, source_revision=source_revision,
        source_sha256=source_sha256, query_text=query_text, embedding_version=version,
        rights_manifest_bytes=rights_bytes,
    )

    assert result.decision == "direct"
    assert len(result.matches) == 1
    hit = result.matches[0]
    assert hit.slot_id == "pdm:slot:fixture:preferences:music"
    assert hit.evidence_id == evidence["evidence_id"]
    assert (hit.tenant_id, hit.request_id, hit.item_order, hit.import_id) == (
        tenant, request_id, 0, stored["import"]["import_id"],
    )
    assert (hit.source_message_id, hit.content_part_id, hit.start_offset, hit.end_offset,
            hit.text_sha256, hit.exact_text) == (
        evidence["source_message_id"], evidence["content_part_id"], evidence["start_offset"],
        evidence["end_offset"], evidence["text_sha256"], evidence["exact_text"],
    )
    assert hit.direct_match is True
    assert hit.similarity == pytest.approx(0.6708, abs=0.0001)
    assert hit.brightness == 67
    assert hit.embedding_version == version
    assert projection_counts() == before_search

    low_similarity_keyword = repo.search_keyword_vector_fusion(
        tenant, request_id, 0, source_id=source_id, source_revision=source_revision,
        source_sha256=source_sha256,
        query_text="I enjoy music; dragons gently wander beyond silver forest",
        embedding_version=version, rights_manifest_bytes=rights_bytes,
    )
    assert low_similarity_keyword.decision == "direct" and len(low_similarity_keyword.matches) == 1
    assert low_similarity_keyword.matches[0].direct_match
    assert low_similarity_keyword.matches[0].similarity == pytest.approx(0.169, abs=0.0001)
    assert low_similarity_keyword.matches[0].brightness == 0

    # A vector candidate can survive as a non-direct relevance result, while
    # contradictory wording cannot inherit the stored positive PDM label.
    vector_only = repo.search_keyword_vector_fusion(
        tenant, request_id, 0, source_id=source_id, source_revision=source_revision,
        source_sha256=source_sha256, query_text="zterm11", embedding_version=version,
        rights_manifest_bytes=rights_bytes,
    )
    assert vector_only.decision == "candidate" and len(vector_only.matches) == 1
    assert vector_only.matches[0].direct_match is False
    assert vector_only.matches[0].slot_id is None
    assert vector_only.matches[0].similarity >= 0.35
    vector_only_in_range = repo.search_keyword_vector_fusion(
        tenant, request_id, 0, source_id=source_id, source_revision=source_revision,
        source_sha256=source_sha256, query_text="zterm11", embedding_version=version,
        rights_manifest_bytes=rights_bytes,
        start_utc=datetime(2026, 1, 1, tzinfo=timezone.utc),
        end_utc=datetime(2026, 1, 2, tzinfo=timezone.utc),
    )
    assert vector_only_in_range.decision == "candidate"
    assert len(vector_only_in_range.matches) == 1 and not vector_only_in_range.matches[0].direct_match
    vector_only_at_exclusive_end = repo.search_keyword_vector_fusion(
        tenant, request_id, 0, source_id=source_id, source_revision=source_revision,
        source_sha256=source_sha256, query_text="zterm11", embedding_version=version,
        rights_manifest_bytes=rights_bytes,
        start_utc=datetime(2025, 12, 31, tzinfo=timezone.utc),
        end_utc=datetime(2026, 1, 1, tzinfo=timezone.utc),
    )
    assert vector_only_at_exclusive_end.decision == "abstain"
    assert vector_only_at_exclusive_end.matches == ()
    vector_only_out_of_range = repo.search_keyword_vector_fusion(
        tenant, request_id, 0, source_id=source_id, source_revision=source_revision,
        source_sha256=source_sha256, query_text="zterm11", embedding_version=version,
        rights_manifest_bytes=rights_bytes,
        start_utc=datetime(2030, 1, 1, tzinfo=timezone.utc),
        end_utc=datetime(2030, 1, 2, tzinfo=timezone.utc),
    )
    assert vector_only_out_of_range.decision == "abstain" and vector_only_out_of_range.matches == ()

    conflicting = repo.search_keyword_vector_fusion(
        tenant, request_id, 0, source_id=source_id, source_revision=source_revision,
        source_sha256=source_sha256, query_text="hate music", embedding_version=version,
        rights_manifest_bytes=rights_bytes,
    )
    assert conflicting.decision in {"candidate", "abstain"}
    assert all(not candidate.direct_match for candidate in conflicting.matches)
    negated_positive = repo.search_keyword_vector_fusion(
        tenant, request_id, 0, source_id=source_id, source_revision=source_revision,
        source_sha256=source_sha256, query_text="I do not enjoy listening to music",
        embedding_version=version, rights_manifest_bytes=rights_bytes,
    )
    assert negated_positive.decision == "candidate"
    assert all(not candidate.direct_match for candidate in negated_positive.matches)
    unrelated_positive = repo.search_keyword_vector_fusion(
        tenant, request_id, 0, source_id=source_id, source_revision=source_revision,
        source_sha256=source_sha256, query_text="I enjoy weather",
        embedding_version=version, rights_manifest_bytes=rights_bytes,
    )
    assert unrelated_positive.decision in {"candidate", "abstain"}
    assert all(not candidate.direct_match for candidate in unrelated_positive.matches)

    # Bounds retain the M2 half-open UTC filter and cannot be bypassed by vector hits.
    bounded_out = repo.search_keyword_vector_fusion(
        tenant, request_id, 0, source_id=source_id, source_revision=source_revision,
        source_sha256=source_sha256, query_text=query_text, embedding_version=version,
        rights_manifest_bytes=rights_bytes,
        start_utc=datetime(2030, 1, 1, tzinfo=timezone.utc),
        end_utc=datetime(2030, 1, 2, tzinfo=timezone.utc),
    )
    assert bounded_out.decision == "abstain" and bounded_out.matches == ()
    bounded_in = repo.search_keyword_vector_fusion(
        tenant, request_id, 0, source_id=source_id, source_revision=source_revision,
        source_sha256=source_sha256, query_text=query_text, embedding_version=version,
        rights_manifest_bytes=rights_bytes,
        start_utc=datetime(2026, 1, 1, tzinfo=timezone.utc),
        end_utc=datetime(2026, 1, 2, tzinfo=timezone.utc),
    )
    assert bounded_in.decision == "direct" and len(bounded_in.matches) == 1

    # A bounded M2 abstention caused by unknown source time cannot become direct
    # just because the same text is lexically and vector relevant.
    with engine.begin() as connection:
        connection.execute(text("SELECT set_config('eidos.tenant_id',:tenant,true)"), {"tenant": tenant})
        connection.execute(text(
            "UPDATE eidos_messages SET source_time_state='unknown',source_time_original=NULL,"
            "source_time_zone=NULL,source_time_utc=NULL WHERE tenant_id=:tenant AND import_id=:import_id"
        ), {"tenant": tenant, "import_id": stored["import"]["import_id"]})
        connection.execute(text(
            "UPDATE eidos_pdm_observations SET source_time_state='unknown',source_time_original=NULL,"
            "source_time_zone=NULL,source_time_utc=NULL WHERE tenant_id=:tenant AND source_message_id=:message"
        ), {"tenant": tenant, "message": evidence["source_message_id"]})
    bounded_unknown = repo.search_keyword_vector_fusion(
        tenant, request_id, 0, source_id=source_id, source_revision=source_revision,
        source_sha256=source_sha256, query_text=query_text, embedding_version=version,
        rights_manifest_bytes=rights_bytes,
        start_utc=datetime(2026, 1, 1, tzinfo=timezone.utc),
        end_utc=datetime(2026, 1, 2, tzinfo=timezone.utc),
    )
    assert bounded_unknown.decision == "abstain" and bounded_unknown.matches == ()
    unbounded_unknown = repo.search_keyword_vector_fusion(
        tenant, request_id, 0, source_id=source_id, source_revision=source_revision,
        source_sha256=source_sha256, query_text=query_text, embedding_version=version,
        rights_manifest_bytes=rights_bytes,
    )
    assert unbounded_unknown.decision == "direct"
    assert len(unbounded_unknown.matches) == 1
    assert unbounded_unknown.matches[0].evidence_id == evidence["evidence_id"]

    unrelated = repo.search_keyword_vector_fusion(
        tenant, request_id, 0, source_id=source_id, source_revision=source_revision,
        source_sha256=source_sha256, query_text="weather forecast", embedding_version=version,
        rights_manifest_bytes=rights_bytes,
    )
    assert unrelated.decision in {"candidate", "abstain"}
    assert all(not candidate.direct_match for candidate in unrelated.matches)
    foreign = repo.search_keyword_vector_fusion(
        f"foreign-{tenant}", request_id, 0, source_id=source_id, source_revision=source_revision,
        source_sha256=source_sha256, query_text=query_text, embedding_version=version,
        rights_manifest_bytes=rights_bytes,
    )
    assert foreign.decision == "abstain" and foreign.matches == ()

    empty = repo.search_keyword_vector_fusion(
        tenant, request_id, 0, source_id=source_id, source_revision=source_revision,
        source_sha256=source_sha256, query_text="___", embedding_version=version,
        rights_manifest_bytes=rights_bytes,
    )
    assert empty.decision == "abstain" and empty.matches == ()

    prior_generation = repo.set_active_import_selection(tenant, []).generation
    stale = repo.search_keyword_vector_fusion(
        tenant, request_id, 0, source_id=source_id, source_revision=source_revision,
        source_sha256=source_sha256, query_text=query_text, embedding_version=version,
        rights_manifest_bytes=rights_bytes,
    )
    assert stale.decision == "abstain" and stale.matches == ()
    assert repo.set_active_import_selection(tenant, [(request_id, 0)]).generation > prior_generation
    repo.index_evidence_span(
        tenant, request_id, 0, evidence["evidence_id"], embedding_version=version,
        vector=_local_lexical_hash_vector(evidence["exact_text"], version), rights_manifest_bytes=rights_bytes,
    )
    assert repo.search_keyword_vector_fusion(
        tenant, request_id, 0, source_id=source_id, source_revision=source_revision,
        source_sha256=source_sha256, query_text=query_text, embedding_version=version,
        rights_manifest_bytes=rights_bytes,
    ).matches

    assert repo.withdraw_native_span_rights(
        tenant, source_sha256, rights_manifest_bytes=rights_bytes,
    ).withdrawn
    withdrawn = repo.search_keyword_vector_fusion(
        tenant, request_id, 0, source_id=source_id, source_revision=source_revision,
        source_sha256=source_sha256, query_text=query_text, embedding_version=version,
        rights_manifest_bytes=rights_bytes,
    )
    assert withdrawn.decision == "abstain" and withdrawn.matches == ()
    assert repo.delete_request(tenant, request_id)
    deleted = repo.search_keyword_vector_fusion(
        tenant, request_id, 0, source_id=source_id, source_revision=source_revision,
        source_sha256=source_sha256, query_text=query_text, embedding_version=version,
        rights_manifest_bytes=rights_bytes,
    )
    assert deleted.decision == "abstain" and deleted.matches == ()


def test_period_bounds_reach_vector_query_before_top_k(repo, monkeypatch) -> None:
    from datetime import datetime, timezone

    tenant, request_id, evidence, _generation, source_sha256 = _authorized_native_import(repo)
    stored = repo.get_request_import(tenant, request_id, 0)
    assert stored is not None
    source_id = stored["import"]["source_id"]
    source_revision = stored["import"]["source_revision"]
    version = "local-lexical-hash-v1"
    rights = RIGHTS_PATH.read_bytes()
    repo.index_evidence_span(
        tenant, request_id, 0, evidence["evidence_id"], embedding_version=version,
        vector=_local_lexical_hash_vector("zterm11", version), rights_manifest_bytes=rights,
    )
    start = datetime(2026, 1, 1, tzinfo=timezone.utc)
    end = datetime(2026, 1, 2, tzinfo=timezone.utc)
    original_search = repo.search_indexed_spans
    observed: dict[str, object] = {}

    def require_bounds(*args, **kwargs):
        observed.update(kwargs)
        return original_search(*args, **kwargs)

    monkeypatch.setattr(repo, "search_indexed_spans", require_bounds)
    result = repo.search_keyword_vector_fusion(
        tenant, request_id, 0, source_id=source_id, source_revision=source_revision,
        source_sha256=source_sha256, query_text="zterm11", embedding_version=version,
        rights_manifest_bytes=rights, start_utc=start, end_utc=end,
    )

    assert observed.get("start_utc") == start
    assert observed.get("end_utc") == end
    assert result.decision == "candidate"
    assert [match.evidence_id for match in result.matches] == [evidence["evidence_id"]]


def test_indexed_span_request_filter_precedes_distance_limit(repo) -> None:
    tenant, request_id, evidence, _generation, _source_sha256 = _authorized_native_import(repo)
    rights_bytes = RIGHTS_PATH.read_bytes()
    source = next(
        item for item in json.loads(rights_bytes)["sources"]
        if item["path"].endswith("native_m1_music.json")
    )
    source_bytes = (ROOT / source["path"]).read_bytes()
    batch = parse_native_exports(
        [(source["path"], source_bytes)], export_namespace="eidos-m1-span-rights-v1",
        import_intent="eidos-m1-span-index-test-v1",
    )
    competing_request = f"span-index-closer-{uuid4()}"
    repo.prepare_native_request(tenant, competing_request, batch.conversations)
    assert repo.process_native_request(tenant, competing_request, batch.conversations).status == "completed"
    repo.set_active_import_selection(tenant, [(request_id, 0), (competing_request, 0)])

    version = "local-lexical-hash-v1"
    query_vector = [1.0] + [0.0] * 63
    repo.index_evidence_span(
        tenant, request_id, 0, evidence["evidence_id"], embedding_version=version,
        vector=[0.0, 1.0] + [0.0] * 62, rights_manifest_bytes=rights_bytes,
    )
    repo.index_evidence_span(
        tenant, competing_request, 0, evidence["evidence_id"], embedding_version=version,
        vector=query_vector, rights_manifest_bytes=rights_bytes,
    )

    unscoped = repo.search_indexed_spans(
        tenant, query_vector, embedding_version=version, rights_manifest_bytes=rights_bytes, limit=1,
    )
    assert len(unscoped) == 1 and unscoped[0].request_id == competing_request
    scoped = repo.search_indexed_spans(
        tenant, query_vector, embedding_version=version, rights_manifest_bytes=rights_bytes,
        request_id=request_id, item_order=0, limit=1,
    )
    assert len(scoped) == 1 and scoped[0].request_id == request_id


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
    assert matches[0].source_message_id == "native-api-user"
    assert matches[0].text_sha256 == hashlib.sha256("I enjoy listening to music.".encode("utf-8")).hexdigest()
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


def test_native_keyword_vector_unicode_lineage_rebuild_and_stale_fences(repo, engine) -> None:
    from datetime import date

    from native_search_state import seed_native_search_snapshot

    rights_bytes = UNICODE_RIGHTS_PATH.read_bytes()
    assert hashlib.sha256(rights_bytes).hexdigest() == UNICODE_RIGHTS_SHA256
    source_bytes = UNICODE_SOURCE_PATH.read_bytes()
    manifest = json.loads(rights_bytes)
    assert hashlib.sha256(source_bytes).hexdigest() == manifest["sources"][0]["sha256"]
    batch = parse_native_exports(
        [(manifest["sources"][0]["path"], source_bytes)],
        export_namespace="eidos-e82-unicode-v1", import_intent="eidos-e82-unicode-span-test-v1",
    )
    assert len(batch.conversations) == 1
    tenant, request_id = f"span-unicode-{uuid4()}", f"span-unicode-request-{uuid4()}"
    _TENANTS.add(tenant)
    repo.prepare_native_request(tenant, request_id, batch.conversations)
    repo.process_native_request(tenant, request_id, batch.conversations)
    selection = repo.set_active_import_selection(tenant, [(request_id, 0)])
    stored = repo.get_request_import(tenant, request_id, 0)
    assert stored is not None
    evidence = repo.get_request_evidence(tenant, request_id, 0)
    by_text = {row["exact_text"]: row for row in evidence}
    english = by_text["I enjoy listening to music."]
    korean = by_text["음악을 좋아해."]
    assert (korean["start_offset"], korean["end_offset"]) == (0, len("음악을 좋아해."))
    assert korean["text_sha256"] == hashlib.sha256("음악을 좋아해.".encode("utf-8")).hexdigest()

    projection = seed_native_search_snapshot(
        repo, tenant_id=tenant, request_id=request_id, item_order=0,
        start_date=date(2026, 1, 1), end_date=date(2026, 1, 2), timezone_name="UTC",
    )
    assert projection.observation_count >= 1
    stored_import = stored["import"]
    source_id, source_revision = stored_import["source_id"], stored_import["source_revision"]
    source_sha256 = stored["request_provenance"]["source_sha256"]
    english_index = repo.index_evidence_span(
        tenant, request_id, 0, english["evidence_id"], embedding_version="e82-unicode-v1",
        vector=[1.0, 0.0, 0.0], rights_manifest_bytes=rights_bytes,
        span_transform_version="whole-validated-span-v1",
    )
    korean_index = repo.index_evidence_span(
        tenant, request_id, 0, korean["evidence_id"], embedding_version="e82-unicode-v1",
        vector=[0.0, 1.0, 0.0], rights_manifest_bytes=rights_bytes,
    )
    with engine.begin() as connection:
        connection.execute(text("SELECT set_config('eidos.tenant_id',:tenant,true)"), {"tenant": tenant})
        stored_rights_sha = connection.execute(text(
            "SELECT rights_manifest_sha256 FROM eidos_native_span_rights "
            "WHERE tenant_id=:tenant AND source_sha256=:source"
        ), {"tenant": tenant, "source": source_sha256}).scalar_one()
    assert stored_rights_sha == UNICODE_RIGHTS_SHA256

    keyword = repo.search_music_preference_evidence(
        tenant, request_id, 0, source_id=source_id, source_revision=source_revision,
        source_sha256=source_sha256, embedding_version="e82-unicode-v1",
    )
    vector_hits = repo.search_indexed_spans(
        tenant, [1.0, 0.0, 0.0], embedding_version="e82-unicode-v1",
        rights_manifest_bytes=rights_bytes, span_transform_version="whole-validated-span-v1",
    )
    assert keyword is not None and keyword.decision == "supported"
    assert [row["evidence_id"] for row in keyword.evidence] == [english["evidence_id"]]
    assert (keyword.evidence[0]["import_id"], keyword.evidence[0]["request_id"],
            keyword.evidence[0]["item_order"]) == (str(stored_import["import_id"]), request_id, 0)
    assert keyword.evidence[0]["span_transform_version"] == "whole-validated-span-v1"
    exact = next(row for row in vector_hits if row.evidence_id == english["evidence_id"])
    assert exact.span_transform_version == "whole-validated-span-v1"
    assert exact.span_transform_version != exact.embedding_version
    assert (exact.tenant_id, exact.request_id, exact.item_order, exact.import_id,
            exact.source_message_id, exact.content_part_id, exact.start_offset, exact.end_offset,
            exact.text_sha256, exact.source_sha256, exact.source_locator) == (
        tenant, request_id, 0, stored_import["import_id"], english["source_message_id"],
        english["content_part_id"], english["start_offset"], english["end_offset"],
        english["text_sha256"], source_sha256, stored["request_provenance"]["source_locator"],
    )
    unicode_hit = next(row for row in repo.search_indexed_spans(
        tenant, [0.0, 1.0, 0.0], embedding_version="e82-unicode-v1", rights_manifest_bytes=rights_bytes,
    ) if row.evidence_id == korean["evidence_id"])
    assert unicode_hit.index_id == korean_index.index_id
    assert unicode_hit.rights_manifest_sha256 == UNICODE_RIGHTS_SHA256
    assert (unicode_hit.start_offset, unicode_hit.end_offset, unicode_hit.text_sha256) == (
        korean["start_offset"], korean["end_offset"],
        hashlib.sha256("음악을 좋아해.".encode("utf-8")).hexdigest(),
    )

    fusion_version = LOCAL_LEXICAL_HASH_VERSION
    fusion_vector = _local_lexical_hash_vector("I enjoy listening to music.", fusion_version)
    repo.index_evidence_span(
        tenant, request_id, 0, english["evidence_id"], embedding_version=fusion_version,
        vector=fusion_vector, rights_manifest_bytes=rights_bytes,
    )
    valid_fusion = repo.search_keyword_vector_fusion(
        tenant, request_id, 0, source_id=source_id, source_revision=source_revision,
        source_sha256=source_sha256, query_text="I enjoy listening to music.",
        rights_manifest_bytes=rights_bytes, embedding_version=fusion_version,
    )
    assert any(match.direct_match for match in valid_fusion.matches)

    rebuilt = repo.index_evidence_span(
        tenant, request_id, 0, english["evidence_id"], embedding_version="e82-unicode-v2",
        vector=[1.0, 0.0, 0.0], rights_manifest_bytes=rights_bytes,
        span_transform_version="whole-validated-span-v1",
    )
    rebuilt_hit = next(row for row in repo.search_indexed_spans(
        tenant, [1.0, 0.0, 0.0], embedding_version="e82-unicode-v2", rights_manifest_bytes=rights_bytes,
    ) if row.evidence_id == english["evidence_id"])
    assert rebuilt.index_id != english_index.index_id
    assert (rebuilt_hit.import_id, rebuilt_hit.source_message_id, rebuilt_hit.content_part_id,
            rebuilt_hit.text_sha256, rebuilt_hit.selection_generation, rebuilt_hit.span_transform_version,
            rebuilt_hit.embedding_version) == (
        exact.import_id, exact.source_message_id, exact.content_part_id, exact.text_sha256,
        selection.generation, exact.span_transform_version, "e82-unicode-v2",
    )

    assert repo.set_active_import_selection(tenant, []).generation > selection.generation
    assert repo.search_indexed_spans(
        tenant, [1.0, 0.0, 0.0], embedding_version="e82-unicode-v2", rights_manifest_bytes=rights_bytes,
    ) == []
    assert repo.set_active_import_selection(tenant, [(request_id, 0)]).generation > selection.generation + 1
    # Rebuild on the new selection generation; then withdrawal and deletion must fence the same lineage.
    repo.index_evidence_span(
        tenant, request_id, 0, english["evidence_id"], embedding_version="e82-unicode-v3",
        vector=[1.0, 0.0, 0.0], rights_manifest_bytes=rights_bytes,
    )
    current_v3_keyword = repo.search_music_preference_evidence(
        tenant, request_id, 0, source_id=source_id, source_revision=source_revision,
        source_sha256=source_sha256, embedding_version="e82-unicode-v3",
    )
    assert current_v3_keyword is not None and current_v3_keyword.decision == "supported"
    assert [row["evidence_id"] for row in current_v3_keyword.evidence] == [english["evidence_id"]]
    # Recreate the old Unicode-key bug in this disposable synthetic tenant so
    # the current-generation row itself is now keyed to the wrong manifest.
    with engine.begin() as connection:
        connection.execute(text("SELECT set_config('eidos.tenant_id',:tenant,true)"), {"tenant": tenant})
        connection.execute(text(
            "UPDATE eidos_native_span_index SET rights_manifest_sha256=:legacy "
            "WHERE tenant_id=:tenant AND source_sha256=:source"
        ), {"tenant": tenant, "source": source_sha256, "legacy": RIGHTS_SHA256})
        connection.execute(text(
            "UPDATE eidos_native_span_rights SET rights_manifest_sha256=:legacy "
            "WHERE tenant_id=:tenant AND source_sha256=:source"
        ), {"tenant": tenant, "source": source_sha256, "legacy": RIGHTS_SHA256})
    legacy_hit = repo.search_indexed_spans(
        tenant, [1.0, 0.0, 0.0], embedding_version="e82-unicode-v3", rights_manifest_bytes=rights_bytes,
    )
    # Legacy rows keyed to the old default manifest cannot be represented as
    # Unicode-authorized provenance. They remain unavailable until a
    # controlled reconciliation rebuilds them under the exact Unicode hash.
    assert legacy_hit == []
    assert repo.search_music_preference_evidence(
        tenant, request_id, 0, source_id=source_id, source_revision=source_revision,
        source_sha256=source_sha256, embedding_version="e82-unicode-v3",
    ) is None
    legacy_keyword = repo.search_music_preference_evidence(
        tenant, request_id, 0, source_id=source_id, source_revision=source_revision,
        source_sha256=source_sha256, embedding_version=fusion_version,
    )
    assert legacy_keyword is None
    legacy_fusion = repo.search_keyword_vector_fusion(
        tenant, request_id, 0, source_id=source_id, source_revision=source_revision,
        source_sha256=source_sha256, query_text="I enjoy listening to music.",
        rights_manifest_bytes=rights_bytes, embedding_version=fusion_version,
    )
    assert legacy_fusion.matches == ()
    withdrawn = repo.withdraw_native_span_rights(
        tenant, source_sha256, rights_manifest_bytes=rights_bytes,
    )
    assert withdrawn.withdrawn and withdrawn.rights_manifest_sha256 == UNICODE_RIGHTS_SHA256
    assert repo.search_indexed_spans(
        tenant, [1.0, 0.0, 0.0], embedding_version="e82-unicode-v3", rights_manifest_bytes=rights_bytes,
    ) == []
    assert repo.search_music_preference_evidence(
        tenant, request_id, 0, source_id=source_id, source_revision=source_revision,
        source_sha256=source_sha256, embedding_version="e82-unicode-v3",
    ) is None
    with engine.begin() as connection:
        connection.execute(text("SELECT set_config('eidos.tenant_id',:tenant,true)"), {"tenant": tenant})
        rights_states = connection.execute(text(
            "SELECT rights_manifest_sha256,state FROM eidos_native_span_rights "
            "WHERE tenant_id=:tenant AND source_sha256=:source"
        ), {"tenant": tenant, "source": source_sha256}).all()
    assert dict(rights_states) == {RIGHTS_SHA256: "withdrawn", UNICODE_RIGHTS_SHA256: "withdrawn"}
    with pytest.raises(ValueError, match="withdrawn"):
        repo.index_evidence_span(
            tenant, request_id, 0, english["evidence_id"], embedding_version="e82-unicode-v4",
            vector=[1.0, 0.0, 0.0], rights_manifest_bytes=rights_bytes,
        )
    assert repo.delete_request(tenant, request_id)


def test_fixed_music_search_returns_selected_indexed_native_music_after_pdm_projection(repo) -> None:
    from datetime import date

    from native_search_state import seed_native_search_snapshot

    tenant, request_id, evidence, _generation, source_sha256 = _authorized_native_import(repo)
    stored = repo.get_request_import(tenant, request_id, 0)
    assert stored is not None
    source_id = stored["import"]["source_id"]
    source_revision = stored["import"]["source_revision"]
    projection = seed_native_search_snapshot(
        repo,
        tenant_id=tenant,
        request_id=request_id,
        item_order=0,
        start_date=date(2026, 1, 1),
        end_date=date(2026, 1, 2),
        timezone_name="UTC",
    )
    assert projection.observation_count == 1
    indexed = repo.index_evidence_span(
        tenant, request_id, 0, evidence["evidence_id"], embedding_version="synthetic-sha-v1",
        vector=[0.125, -0.25, 0.5, 0.75], rights_manifest_bytes=RIGHTS_PATH.read_bytes(),
    )

    result = repo.search_music_preference_evidence(
        tenant, request_id, 0, source_id=source_id, source_revision=source_revision,
        source_sha256=source_sha256, embedding_version="synthetic-sha-v1",
    )
    assert result is not None and result.decision == "supported"
    assert result.claim == "사용자는 음악을 좋아한다고 말했습니다."
    assert [row["evidence_id"] for row in result.evidence] == [
        "native-evidence:native-api-conversation:native-api-user:part:0"
    ]
    assert result.unknown_time_evidence == ()
    assert result.evidence[0]["source_id"] == source_id
    assert result.evidence[0]["source_revision"] == source_revision
    assert (result.evidence[0]["import_id"], result.evidence[0]["request_id"],
            result.evidence[0]["item_order"]) == (str(stored["import"]["import_id"]), request_id, 0)
    assert result.evidence[0]["exact_text"] == "I enjoy listening to music."
    assert result.evidence[0]["span_transform_version"] == "whole-validated-span-v1"
    vector_hit = next(row for row in repo.search_indexed_spans(
        tenant, [0.125, -0.25, 0.5, 0.75], embedding_version="synthetic-sha-v1",
        rights_manifest_bytes=RIGHTS_PATH.read_bytes(),
    ) if row.evidence_id == result.evidence[0]["evidence_id"])
    assert (vector_hit.index_id, vector_hit.tenant_id, vector_hit.request_id, vector_hit.item_order,
            vector_hit.import_id, vector_hit.source_message_id, vector_hit.content_part_id,
            vector_hit.start_offset, vector_hit.end_offset, vector_hit.text_sha256,
            vector_hit.source_sha256, vector_hit.source_locator, vector_hit.span_transform_version,
            vector_hit.embedding_version) == (
        indexed.index_id, tenant, request_id, 0, stored["import"]["import_id"],
        result.evidence[0]["source_message_id"], result.evidence[0]["content_part_id"],
        result.evidence[0]["start_offset"], result.evidence[0]["end_offset"],
        result.evidence[0]["text_sha256"], source_sha256,
        stored["request_provenance"]["source_locator"], "whole-validated-span-v1", "synthetic-sha-v1",
    )


def test_native_music_lookup_fences_identity_selection_reindex_withdrawal_and_delete(repo) -> None:
    from datetime import date

    from native_search_state import seed_native_search_snapshot

    tenant, request_id, evidence, initial_generation, source_sha256 = _authorized_native_import(repo)
    stored = repo.get_request_import(tenant, request_id, 0)
    assert stored is not None
    source_id = stored["import"]["source_id"]
    source_revision = stored["import"]["source_revision"]
    rights_bytes = RIGHTS_PATH.read_bytes()
    seed_native_search_snapshot(
        repo, tenant_id=tenant, request_id=request_id, item_order=0,
        start_date=date(2026, 1, 1), end_date=date(2026, 1, 2), timezone_name="UTC",
    )

    def lookup(*, revision=source_revision, digest=source_sha256, version="synthetic-sha-v1"):
        return repo.search_music_preference_evidence(
            tenant, request_id, 0, source_id=source_id, source_revision=revision,
            source_sha256=digest, embedding_version=version,
        )

    repo.index_evidence_span(
        tenant, request_id, 0, evidence["evidence_id"], embedding_version="synthetic-sha-v1",
        vector=[0.125, -0.25, 0.5, 0.75], rights_manifest_bytes=rights_bytes,
    )
    assert lookup() is not None
    assert lookup(revision="different-revision") is None
    assert lookup(digest="0" * 64) is None

    assert repo.set_active_import_selection(tenant, []).generation > initial_generation
    assert lookup() is None
    new_selection = repo.set_active_import_selection(tenant, [(request_id, 0)])
    assert new_selection.generation > initial_generation + 1
    assert lookup() is None  # prior-generation index is stale after selection replay
    repo.index_evidence_span(
        tenant, request_id, 0, evidence["evidence_id"], embedding_version="synthetic-sha-v2",
        vector=[-0.5, 0.25, 0.125, 0.0], rights_manifest_bytes=rights_bytes,
    )
    assert lookup(version="synthetic-sha-v2") is not None

    revoked = repo.withdraw_native_span_rights(
        tenant, source_sha256, rights_manifest_bytes=rights_bytes,
    )
    assert revoked.withdrawn
    assert lookup(version="synthetic-sha-v2") is None
    with pytest.raises(ValueError, match="withdrawn"):
        repo.index_evidence_span(
            tenant, request_id, 0, evidence["evidence_id"], embedding_version="synthetic-sha-v2",
            vector=[-0.5, 0.25, 0.125, 0.0], rights_manifest_bytes=rights_bytes,
        )

    assert repo.delete_request_item(tenant, request_id, 0)
    assert lookup(version="synthetic-sha-v2") is None
