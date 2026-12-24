from __future__ import annotations

import hashlib
import json
import os
import sys
from dataclasses import replace
from pathlib import Path
from uuid import uuid4

import pytest
from sqlalchemy import create_engine, text

from eidos.application.diagnostics.context import project_contextual_evidence
from eidos.ingestion import parse_document
from eidos.pdm import observation_from_evidence
from eidos.pdm.crosswalk import (
    ALTERNATE_CROSSWALK_VERSION,
    ALTERNATE_MAP_VERSION,
    CONTEXTUAL_CROSSWALK_VERSION,
    CONTEXTUAL_MAP_VERSION,
    CROSSWALK_VERSION,
    MAP_VERSION,
    OBSERVATION_RULE_VERSION,
    CrosswalkProjection,
    project_fixture_crosswalk,
)
from eidos.storage.repository import PostgresRepository

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests/environment"))
from db_guard import read_env_file, validate_config  # noqa: E402

_TENANTS: set[str] = set()


@pytest.fixture(scope="session")
def database_url() -> str:
    values = read_env_file(ROOT / ".env")
    validate_config(values)
    url = os.environ.get("DATABASE_URL", values["EIDOS_DATABASE_URL"])
    config = dict(values)
    config["EIDOS_DATABASE_URL"] = url
    validate_config(config)
    return url


@pytest.fixture(scope="session")
def engine(database_url: str):
    created = create_engine(database_url, pool_pre_ping=True)
    yield created
    created.dispose()


@pytest.fixture(autouse=True)
def cleanup(engine):
    yield
    for tenant in tuple(_TENANTS):
        with engine.begin() as connection:
            connection.execute(text("SELECT set_config('eidos.tenant_id', :tenant, true)"), {"tenant": tenant})
            connection.execute(text("DELETE FROM eidos_import_request_items WHERE tenant_id=:tenant"), {"tenant": tenant})
            connection.execute(text("DELETE FROM eidos_import_requests WHERE tenant_id=:tenant"), {"tenant": tenant})
            connection.execute(text("DELETE FROM eidos_pdm_memberships WHERE tenant_id=:tenant"), {"tenant": tenant})
            connection.execute(text("DELETE FROM eidos_pdm_unassigned WHERE tenant_id=:tenant"), {"tenant": tenant})
            connection.execute(text("DELETE FROM eidos_pdm_import_observation_refs WHERE tenant_id=:tenant"), {"tenant": tenant})
            connection.execute(text("DELETE FROM eidos_pdm_observations WHERE tenant_id=:tenant"), {"tenant": tenant})
            connection.execute(text("DELETE FROM eidos_imports WHERE tenant_id=:tenant"), {"tenant": tenant})
            connection.execute(text("DELETE FROM eidos_source_identity_fences WHERE tenant_id=:tenant"), {"tenant": tenant})
    _TENANTS.clear()


@pytest.fixture
def repo(engine):
    return PostgresRepository(engine)


def _tenant() -> str:
    tenant = f"pdm-storage-test-{uuid4()}"
    _TENANTS.add(tenant)
    return tenant


def _fixture_bytes() -> bytes:
    return (ROOT / "tests/fixtures/m1_synthetic.json").read_bytes()


def _projection(payload: bytes):
    conversation = parse_document(payload)
    messages = {message.source_message_id: message for message in conversation.messages}
    observations = tuple(
        observation
        for span in conversation.evidence_spans
        if (observation := observation_from_evidence(
            messages[span.source_message_id], span,
            observation_id=f"pdm-observation:{span.evidence_id}",
            observation_type="direct_user", observation_version=OBSERVATION_RULE_VERSION,
            source_id=conversation.provenance.source_id,
            source_revision=conversation.provenance.source_revision,
        )) is not None
    )
    return project_fixture_crosswalk(observations)


def test_contextual_korean_hlm_pdm_roundtrip_uses_existing_projection(repo):
    class MaxSimilarityEmbedding:
        def embed(self, text):
            if "데이터 엔지니어" in text:
                return (0.0, 1.0) + (0.0,) * 1022
            return (1.0,) + (0.0,) * 1023

    tenant = _tenant()
    conversation = parse_document(_fixture_bytes())
    imported = repo.import_conversation(tenant, conversation)
    span = next(item for item in conversation.evidence_spans if item.evidence_id == "E1")
    message = next(item for item in conversation.messages if item.source_message_id == span.source_message_id)
    projection = project_contextual_evidence(
        message, span, observation_id="contextual-E1",
        observation_type="direct_user", observation_version=OBSERVATION_RULE_VERSION,
        source_id=conversation.provenance.source_id,
        source_revision=conversation.provenance.source_revision,
        embedding=MaxSimilarityEmbedding(),
    )
    saved = repo.persist_pdm_projection(
        tenant, imported.import_id, projection,
        map_version=CONTEXTUAL_MAP_VERSION,
        crosswalk_version=CONTEXTUAL_CROSSWALK_VERSION,
    )
    assert (saved.observation_count, saved.membership_count) == (1, 1)
    assert repo.get_pdm_projection(
        tenant, imported.import_id,
        map_version=CONTEXTUAL_MAP_VERSION,
        crosswalk_version=CONTEXTUAL_CROSSWALK_VERSION,
    ) == projection


def test_fixture_projection_roundtrip_replay_and_lineage(repo, engine) -> None:
    tenant = _tenant()
    payload = _fixture_bytes()
    imported = repo.import_conversation(tenant, parse_document(payload))
    projection = _projection(payload)

    first = repo.persist_pdm_projection(
        tenant, imported.import_id, projection,
        map_version=MAP_VERSION, crosswalk_version=CROSSWALK_VERSION,
    )
    replay = repo.persist_pdm_projection(
        tenant, imported.import_id, projection,
        map_version=MAP_VERSION, crosswalk_version=CROSSWALK_VERSION,
    )
    assert first.observation_count == 5
    assert first.membership_count == 4
    assert first.unassigned_count == 1
    assert first.replayed is False
    assert replay.replayed is True
    assert repo.get_pdm_projection(tenant, imported.import_id) == projection

    alternate = project_fixture_crosswalk(projection.observations, fixture_mode="v0.2.0")
    saved_alternate = repo.persist_pdm_projection(
        tenant, imported.import_id, alternate,
        map_version=ALTERNATE_MAP_VERSION,
        crosswalk_version=ALTERNATE_CROSSWALK_VERSION,
    )
    alternate_replay = repo.persist_pdm_projection(
        tenant, imported.import_id, alternate,
        map_version=ALTERNATE_MAP_VERSION,
        crosswalk_version=ALTERNATE_CROSSWALK_VERSION,
    )
    assert saved_alternate.observation_count == 5
    assert saved_alternate.membership_count == 4
    assert saved_alternate.unassigned_count == 1
    assert saved_alternate.replayed is False
    assert alternate_replay.replayed is True
    # The default read remains frozen to v0.1 after an explicit v0.2 remap.
    assert repo.get_pdm_projection(tenant, imported.import_id) == projection
    assert repo.get_pdm_projection(
        tenant, imported.import_id,
        map_version=ALTERNATE_MAP_VERSION,
        crosswalk_version=ALTERNATE_CROSSWALK_VERSION,
    ) == alternate

    with engine.begin() as connection:
        connection.execute(text("SELECT set_config('eidos.tenant_id', :tenant, true)"), {"tenant": tenant})
        rows = connection.execute(text(
            "SELECT source_message_id,content_part_id,source_role,evidence_start,evidence_end,evidence_sha256_utf8,"
            "source_time_original,source_time_zone,source_time_utc,source_time_state,hlm_catalog_version,"
            "hlm_resolver_version,hlm_decision,hlm_concept_id,hlm_candidate_ids,hlm_reason_code "
            "FROM eidos_pdm_observations WHERE tenant_id=:tenant ORDER BY source_message_id"
        ), {"tenant": tenant}).mappings().all()
        assert len(rows) == 5
        same_text_messages = connection.execute(text(
            "SELECT source_message_id,evidence_start,evidence_end,evidence_sha256_utf8,observation_row_id "
            "FROM eidos_pdm_observations WHERE tenant_id=:tenant AND source_message_id IN ('M2','M4') "
            "ORDER BY source_message_id"
        ), {"tenant": tenant}).mappings().all()
        assert len(same_text_messages) == 2
        assert [row["source_message_id"] for row in same_text_messages] == ["M2", "M4"]
        assert same_text_messages[0]["evidence_sha256_utf8"] == same_text_messages[1]["evidence_sha256_utf8"]
        assert same_text_messages[0]["observation_row_id"] != same_text_messages[1]["observation_row_id"]
        assert all(row["source_role"] == "user" and row["evidence_sha256_utf8"] for row in rows)
        assert all("text" not in column for column in rows[0].keys())
        assert sum(row["source_time_state"] == "unknown" for row in rows) >= 1
        fixture = json.loads(payload)
        absent = all(item["evidence_id"] != "E6" for item in fixture["evidence_spans"])
        assert absent
        assert connection.execute(text(
            "SELECT count(*) FROM eidos_pdm_memberships m JOIN eidos_pdm_observations o USING(tenant_id,observation_row_id) "
            "WHERE m.tenant_id=:tenant AND o.observation_type='quoted_context'"
        ), {"tenant": tenant}).scalar_one() == 0
        versions = connection.execute(text(
            "SELECT map_version,count(*) AS count FROM eidos_pdm_memberships "
            "WHERE tenant_id=:tenant GROUP BY map_version ORDER BY map_version"
        ), {"tenant": tenant}).all()
        assert [(row.map_version, row.count) for row in versions] == [
            (MAP_VERSION, 4), (ALTERNATE_MAP_VERSION, 4),
        ]


def test_tenant_isolation_and_last_import_delete_purges_projection(repo) -> None:
    owner = _tenant()
    other = _tenant()
    imported = repo.import_conversation(owner, parse_document(_fixture_bytes()))
    projection = _projection(_fixture_bytes())
    repo.persist_pdm_projection(owner, imported.import_id, projection,
                                map_version=MAP_VERSION, crosswalk_version=CROSSWALK_VERSION)
    assert repo.get_pdm_projection(other, imported.import_id) is None
    assert repo.delete_import(owner, imported.import_id)
    assert repo.get_pdm_projection(owner, imported.import_id) is None


def test_shared_observation_survives_one_intent_delete_then_last_reference_purges(repo, engine) -> None:
    tenant = _tenant()
    payload = _fixture_bytes()
    request_a = "pdm-intent-a-" + str(uuid4())
    request_b = "pdm-intent-b-" + str(uuid4())
    repo.prepare_request(tenant, request_a, [payload], import_intents=["approved-purpose-a"])
    first_request = repo.process_request(tenant, request_a, [payload], import_intents=["approved-purpose-a"])
    repo.prepare_request(tenant, request_b, [payload], import_intents=["approved-purpose-b"])
    second_request = repo.process_request(tenant, request_b, [payload], import_intents=["approved-purpose-b"])
    assert first_request.status == second_request.status == "completed"
    first_item = repo.get_request_import(tenant, request_a, 0)
    second_item = repo.get_request_import(tenant, request_b, 0)
    assert first_item is not None and second_item is not None
    first_id, second_id = first_item["import"]["import_id"], second_item["import"]["import_id"]
    assert first_id != second_id

    projection = _projection(payload)
    repo.persist_pdm_projection(tenant, first_id, projection,
                                map_version=MAP_VERSION, crosswalk_version=CROSSWALK_VERSION)
    repo.persist_pdm_projection(tenant, second_id, projection,
                                map_version=MAP_VERSION, crosswalk_version=CROSSWALK_VERSION)
    with engine.begin() as connection:
        connection.execute(text("SELECT set_config('eidos.tenant_id', :tenant, true)"), {"tenant": tenant})
        assert connection.execute(text(
            "SELECT count(*) FROM eidos_pdm_observations WHERE tenant_id=:tenant"
        ), {"tenant": tenant}).scalar_one() == 5
        assert connection.execute(text(
            "SELECT count(*) FROM eidos_pdm_import_observation_refs WHERE tenant_id=:tenant"
        ), {"tenant": tenant}).scalar_one() == 10

    assert repo.delete_request(tenant, request_a)
    assert repo.get_pdm_projection(tenant, first_id) is None
    assert repo.get_pdm_projection(tenant, second_id) == projection
    assert repo.delete_request(tenant, request_b)
    assert repo.get_pdm_projection(tenant, second_id) is None
    with engine.begin() as connection:
        connection.execute(text("SELECT set_config('eidos.tenant_id', :tenant, true)"), {"tenant": tenant})
        assert connection.execute(text(
            "SELECT count(*) FROM eidos_pdm_observations WHERE tenant_id=:tenant"
        ), {"tenant": tenant}).scalar_one() == 0


def test_same_text_under_distinct_source_message_ids_never_cross_merges(repo, engine) -> None:
    tenant = _tenant()
    first_payload = _fixture_bytes()
    second = json.loads(first_payload)
    second["source"]["source_id"] = "synthetic:second-source"
    second["source"]["revision"] = "2"
    second["conversation_id"] = "C2"
    message_ids = {}
    for message in second["messages"]:
        old_id = message["source_message_id"]
        new_id = f"B-{old_id}"
        message_ids[old_id] = new_id
        message["source_message_id"] = new_id
        message["locator"] = message["locator"].replace(old_id, new_id)
        for part in message["content_parts"]:
            part["content_part_id"] = part["content_part_id"].replace(old_id, new_id)
    for span in second["evidence_spans"]:
        old_id = span["source_message_id"]
        span["source_message_id"] = message_ids[old_id]
        span["content_part_id"] = span["content_part_id"].replace(old_id, message_ids[old_id])
    second_payload = json.dumps(second, ensure_ascii=False, separators=(",", ":")).encode()

    imports = []
    for request_id, payload, intent in (
        (f"message-id-a-{uuid4()}", first_payload, "purpose-a"),
        (f"message-id-b-{uuid4()}", second_payload, "purpose-b"),
    ):
        repo.prepare_request(tenant, request_id, [payload], import_intents=[intent])
        assert repo.process_request(tenant, request_id, [payload], import_intents=[intent]).status == "completed"
        imported = repo.get_request_import(tenant, request_id, 0)
        assert imported is not None
        import_id = imported["import"]["import_id"]
        imports.append(import_id)
        repo.persist_pdm_projection(tenant, import_id, _projection(payload),
                                    map_version=MAP_VERSION, crosswalk_version=CROSSWALK_VERSION)

    with engine.begin() as connection:
        connection.execute(text("SELECT set_config('eidos.tenant_id',:tenant,true)"), {"tenant": tenant})
        assert connection.execute(text(
            "SELECT count(*) FROM eidos_pdm_observations WHERE tenant_id=:tenant"
        ), {"tenant": tenant}).scalar_one() == 10
        assert connection.execute(text(
            "SELECT count(DISTINCT observation_row_id) FROM eidos_pdm_import_observation_refs WHERE tenant_id=:tenant"
        ), {"tenant": tenant}).scalar_one() == 10


def test_missing_source_message_id_is_quarantined_before_pdm_can_merge(repo, engine) -> None:
    tenant = _tenant()
    payload = json.loads(_fixture_bytes())
    del payload["messages"][1]["source_message_id"]
    invalid_bytes = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode()
    request_id = f"missing-message-id-{uuid4()}"
    repo.prepare_request(tenant, request_id, [invalid_bytes])
    outcome = repo.process_request(tenant, request_id, [invalid_bytes])
    assert outcome.status == "quarantined"
    assert repo.get_request(tenant, request_id)["items"][0]["item_status"] == "quarantined"
    with engine.begin() as connection:
        connection.execute(text("SELECT set_config('eidos.tenant_id',:tenant,true)"), {"tenant": tenant})
        assert connection.execute(text(
            "SELECT count(*) FROM eidos_pdm_observations WHERE tenant_id=:tenant"
        ), {"tenant": tenant}).scalar_one() == 0
        assert connection.execute(text(
            "SELECT count(*) FROM eidos_pdm_import_observation_refs WHERE tenant_id=:tenant"
        ), {"tenant": tenant}).scalar_one() == 0


def test_source_delete_revokes_all_intent_aliases_and_purges_projection(repo, engine) -> None:
    tenant = _tenant()
    payload = _fixture_bytes()
    requests = ("pdm-source-delete-a-" + str(uuid4()), "pdm-source-delete-b-" + str(uuid4()))
    intents = ("approved-purpose-a", "approved-purpose-b")
    imports = []
    for request_id, intent in zip(requests, intents):
        repo.prepare_request(tenant, request_id, [payload], import_intents=[intent])
        assert repo.process_request(tenant, request_id, [payload], import_intents=[intent]).status == "completed"
        imported = repo.get_request_import(tenant, request_id, 0)
        assert imported is not None
        imports.append(imported["import"]["import_id"])
        repo.persist_pdm_projection(tenant, imports[-1], _projection(payload),
                                    map_version=MAP_VERSION, crosswalk_version=CROSSWALK_VERSION)

    assert all(repo.get_pdm_projection(tenant, import_id) is not None for import_id in imports)
    assert repo.delete_source(tenant, "synthetic:canonical-conversation", "1")
    for request_id, import_id in zip(requests, imports):
        assert repo.get_request(tenant, request_id)["request"]["status"] == "source_deleted"
        assert repo.get_request_import(tenant, request_id, 0) is None
        assert repo.get_request_evidence(tenant, request_id, 0) is None
        assert repo.get_import(tenant, import_id) is None
        assert repo.get_pdm_projection(tenant, import_id) is None

    with engine.begin() as connection:
        connection.execute(text("SELECT set_config('eidos.tenant_id', :tenant, true)"), {"tenant": tenant})
        for table in ("eidos_pdm_observations", "eidos_pdm_import_observation_refs",
                      "eidos_pdm_memberships", "eidos_pdm_unassigned"):
            assert connection.execute(text(f"SELECT count(*) FROM {table} WHERE tenant_id=:tenant"),
                                      {"tenant": tenant}).scalar_one() == 0


def test_quoted_context_cannot_become_membership(repo) -> None:
    tenant = _tenant()
    payload = _fixture_bytes()
    imported = repo.import_conversation(tenant, parse_document(payload))
    projection = _projection(payload)
    first = projection.observations[0]
    invalid = CrosswalkProjection(
        observations=(replace(first, observation_type="quoted_context"), *projection.observations[1:]),
        memberships=projection.memberships,
        unassigned=projection.unassigned,
    )
    with pytest.raises(ValueError, match="quoted context"):
        repo.persist_pdm_projection(tenant, imported.import_id, invalid,
                                    map_version=MAP_VERSION, crosswalk_version=CROSSWALK_VERSION)
    empty_projection = repo.get_pdm_projection(tenant, imported.import_id)
    assert empty_projection is not None
    assert empty_projection.observations == empty_projection.memberships == empty_projection.unassigned == ()


def test_migration_checksum_and_projection_tables_are_current(engine) -> None:
    migration = ROOT / "migrations/versions/0004_pdm_projection.py"
    manifest = json.loads((ROOT / "migrations/checksums.json").read_text(encoding="utf-8"))
    assert manifest[migration.name] == hashlib.sha256(migration.read_bytes()).hexdigest()
    with engine.connect() as connection:
        assert connection.execute(text("SELECT version_num FROM alembic_version")).scalar_one() == "0013_meaning_vectors"
        tables = set(connection.execute(text(
            "SELECT tablename FROM pg_tables WHERE schemaname=current_schema()"
        )).scalars())
        assert {
            "eidos_pdm_observations", "eidos_pdm_import_observation_refs",
            "eidos_pdm_memberships", "eidos_pdm_unassigned",
        } <= tables
