from __future__ import annotations

import hashlib
import json
import os
import sys
from pathlib import Path
from uuid import uuid4

import pytest
from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy import create_engine, text

from eidos.ingestion.native import parse_native_exports
from eidos.storage import NativeRequestItem, PostgresRepository

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests/environment"))
from db_guard import read_env_file, validate_config  # noqa: E402

_TEST_TENANTS: set[str] = set()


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


@pytest.fixture
def repo(engine):
    return PostgresRepository(engine)


@pytest.fixture(autouse=True)
def clean_test_tenant_rows(request):
    yield
    if "engine" not in request.fixturenames:
        return
    engine = request.getfixturevalue("engine")
    for tenant_id in tuple(_TEST_TENANTS):
        with engine.begin() as connection:
            connection.execute(
                text("SELECT set_config('eidos.tenant_id', :tenant_id, true)"),
                {"tenant_id": tenant_id},
            )
            connection.execute(
                text("DELETE FROM eidos_import_request_items WHERE tenant_id = :tenant_id"),
                {"tenant_id": tenant_id},
            )
            connection.execute(
                text("DELETE FROM eidos_import_requests WHERE tenant_id = :tenant_id"),
                {"tenant_id": tenant_id},
            )
            connection.execute(
                text("DELETE FROM eidos_parser_quarantine_records WHERE tenant_id = :tenant_id"),
                {"tenant_id": tenant_id},
            )
            connection.execute(
                text("DELETE FROM eidos_imports WHERE tenant_id = :tenant_id"),
                {"tenant_id": tenant_id},
            )
            connection.execute(
                text("DELETE FROM eidos_source_identity_fences WHERE tenant_id = :tenant_id"),
                {"tenant_id": tenant_id},
            )
    _TEST_TENANTS.clear()


def _tenant() -> str:
    value = f"storage-test-{uuid4()}"
    _TEST_TENANTS.add(value)
    return value


def test_migration_is_applied_and_checksum_is_recorded(engine) -> None:
    with engine.connect() as connection:
        revision = connection.execute(text("SELECT version_num FROM alembic_version")).scalar_one()
        checksum = connection.execute(
            text("SELECT sha256 FROM eidos_migration_checksums WHERE revision = :revision"),
            {"revision": revision},
        ).scalar_one()
    assert revision == ScriptDirectory.from_config(Config(str(ROOT / "migrations/alembic.ini"))).get_current_head()
    migration = ROOT / "migrations/versions" / f"{revision}.py"
    manifest = json.loads((ROOT / "migrations/checksums.json").read_text(encoding="utf-8"))
    assert checksum == hashlib.sha256(migration.read_bytes()).hexdigest()
    assert checksum == manifest[migration.name]


def test_native_request_replay_keeps_file_lineage_and_allows_item_delete(repo) -> None:
    tenant, request_id = _tenant(), f"native-request-{uuid4()}"
    fixture_root = ROOT / "tests/ingestion/fixtures/native_chatgpt"
    exports = [
        ("export-a/conversations.json", (fixture_root / "export-a/conversations.json").read_bytes()),
        ("export-b/conversations.json", (fixture_root / "export-b/conversations.json").read_bytes()),
    ]
    batch = parse_native_exports(
        exports, export_namespace="synthetic-e67-storage", import_intent="eidos-67-native-fixture",
    )
    assert batch.accepted_count == 2 and len(batch.conversations) == 2
    first, second = batch.conversations
    assert first.provenance.source_id != second.provenance.source_id
    assert first.conversation_id != second.conversation_id
    same_text = lambda conversation: [
        part.get("text") for message in conversation.messages if message.role == "user"
        for part in message.content_parts if isinstance(part.get("text"), str)
    ]
    assert "same invented text" in same_text(first)
    assert "same invented text" in same_text(second)

    prepared = repo.prepare_native_request(tenant, request_id, batch.conversations)
    assert prepared.status == "received" and not prepared.replayed
    result = repo.process_native_request(tenant, request_id, batch.conversations)
    assert result.status == "completed" and not result.replayed
    stored_a = repo.get_request_import(tenant, request_id, 0)
    stored_b = repo.get_request_import(tenant, request_id, 1)
    assert stored_a is not None and stored_b is not None
    for conversation, stored in zip(batch.conversations, (stored_a, stored_b), strict=True):
        imported = stored["import"]
        assert imported["source_sha256"] == conversation.provenance.source_sha256_utf8
        assert imported["source_locator"] == conversation.provenance.source_locator
        assert imported["conversation_id"] == conversation.conversation_id

    prepared_replay = repo.prepare_native_request(tenant, request_id, batch.conversations)
    assert prepared_replay.status == "completed" and prepared_replay.replayed
    replay = repo.process_native_request(tenant, request_id, batch.conversations)
    assert replay.status == "completed" and replay.replayed
    pending = repo.pending_import_events(tenant)
    assert len(pending) == 1 and {item["item_order"] for item in pending[0]["result_ids"]} == {0, 1}

    assert repo.delete_request_item(tenant, request_id, 0)
    assert repo.get_request_import(tenant, request_id, 0) is None
    survivor = repo.get_request_import(tenant, request_id, 1)
    assert survivor is not None
    assert survivor["import"]["source_id"] == second.provenance.source_id
    assert survivor["import"]["source_sha256"] == second.provenance.source_sha256_utf8
    assert survivor["import"]["source_locator"] == second.provenance.source_locator
    pending_after_delete = repo.pending_import_events(tenant)
    assert len(pending_after_delete) == 1
    assert [item["item_order"] for item in pending_after_delete[0]["result_ids"]] == [1]
    replay_after_delete = repo.process_native_request(tenant, request_id, batch.conversations)
    assert replay_after_delete.status == "completed" and replay_after_delete.replayed


def test_native_overlap_across_files_links_provenance_and_deletes_aliases(repo) -> None:
    """Stable conversation identity links exact per-request file provenance."""
    tenant = _tenant()
    fixture_root = ROOT / "tests/ingestion/fixtures/native_chatgpt"
    conversation_a = json.loads((fixture_root / "export-a/conversations.json").read_bytes())[0]
    conversation_b = json.loads((fixture_root / "export-b/conversations.json").read_bytes())[0]
    conversation_c = json.loads(json.dumps(conversation_b))
    conversation_c["id"] = "conv-synthetic-c"
    file_a = json.dumps([conversation_a, conversation_b], ensure_ascii=False,
                        separators=(",", ":")).encode("utf-8")
    file_b = json.dumps([conversation_a, conversation_c], ensure_ascii=False,
                        separators=(",", ":")).encode("utf-8")
    namespace, intent = "synthetic-e67-overlap", "eidos-67-native-overlap"
    batch = parse_native_exports([
        ("portfolio-a/conversations.json", file_a),
        ("portfolio-b/conversations.json", file_b),
    ], export_namespace=namespace, import_intent=intent)
    assert batch.conversation_item_count == 4
    assert batch.accepted_count == 3 and batch.duplicate_count == 1
    native_a = next(item for item in batch.conversations if item.conversation_id == "conv-synthetic-a")
    duplicate = next(item for item in batch.outcomes if item.status == "duplicate")
    assert native_a.provenance.source_sha256_utf8 == hashlib.sha256(file_a).hexdigest()
    assert native_a.provenance.source_locator == "portfolio-a/conversations.json#/0"
    assert duplicate.source_sha256_utf8 == hashlib.sha256(file_b).hexdigest()
    assert duplicate.source_sha256_utf8 != native_a.provenance.source_sha256_utf8

    first_request = f"native-overlap-first-{uuid4()}"
    repo.prepare_native_request(tenant, first_request, batch.conversations)
    assert repo.process_native_request(tenant, first_request, batch.conversations).status == "completed"
    first_a = repo.get_request_import(tenant, first_request, 0)
    assert first_a is not None
    assert first_a["import"]["source_sha256"] == hashlib.sha256(file_a).hexdigest()
    assert first_a["import"]["source_locator"] == "portfolio-a/conversations.json#/0"

    second_batch = parse_native_exports(
        [("portfolio-b/conversations.json", file_b)],
        export_namespace=namespace, import_intent=intent)
    second_a = next(item for item in second_batch.conversations if item.conversation_id == "conv-synthetic-a")
    assert second_a.provenance.source_id == native_a.provenance.source_id
    assert second_a.provenance.source_revision == native_a.provenance.source_revision
    assert second_a.provenance.source_sha256_utf8 != native_a.provenance.source_sha256_utf8
    assert [(message.source_message_id, message.content_parts) for message in second_a.messages] == [
        (message.source_message_id, message.content_parts) for message in native_a.messages
    ]
    second_request = f"native-overlap-second-{uuid4()}"
    repo.prepare_native_request(tenant, second_request, second_batch.conversations)
    result = repo.process_native_request(tenant, second_request, second_batch.conversations)
    assert result.status == "completed" and not result.replayed
    second_a_import = repo.get_request_import(tenant, second_request, 0)
    assert second_a_import is not None
    assert second_a_import["import"]["import_id"] == first_a["import"]["import_id"]
    assert second_a_import["request_provenance"] == {
        "source_sha256": hashlib.sha256(file_b).hexdigest(),
        "source_locator": "portfolio-b/conversations.json#/0",
    }
    first_a_again = repo.get_request_import(tenant, first_request, 0)
    assert first_a_again is not None
    assert first_a_again["request_provenance"] == {
        "source_sha256": hashlib.sha256(file_a).hexdigest(),
        "source_locator": "portfolio-a/conversations.json#/0",
    }
    with repo._engine.begin() as connection:
        connection.execute(text("SELECT set_config('eidos.tenant_id',:tenant,true)"), {"tenant": tenant})
        assert connection.execute(text(
            "SELECT count(*) FROM eidos_imports WHERE tenant_id=:tenant AND source_id=:source AND status='accepted'"
        ), {"tenant": tenant, "source": native_a.provenance.source_id}).scalar_one() == 1
        assert connection.execute(text(
            "SELECT count(*) FROM eidos_imports WHERE tenant_id=:tenant "
            "AND source_id LIKE 'chatgpt-native:synthetic-e67-overlap:%' AND status='accepted'"
        ), {"tenant": tenant}).scalar_one() == 3

    assert repo.delete_request_item(tenant, first_request, 0)
    assert repo.get_request_import(tenant, first_request, 0) is None
    assert repo.get_request_import(tenant, second_request, 0) is not None
    assert repo.delete_request_item(tenant, second_request, 0)
    assert repo.get_request_import(tenant, second_request, 0) is None
    assert repo.get_request_import(tenant, first_request, 1) is not None
    assert repo.get_request_import(tenant, second_request, 1) is not None
    with repo._engine.begin() as connection:
        connection.execute(text("SELECT set_config('eidos.tenant_id',:tenant,true)"), {"tenant": tenant})
        assert connection.execute(text(
            "SELECT count(*) FROM eidos_imports WHERE tenant_id=:tenant AND source_id=:source AND status='accepted'"
        ), {"tenant": tenant, "source": native_a.provenance.source_id}).scalar_one() == 0

    changed_tenant = _tenant()
    initial_batch = parse_native_exports(
        [("portfolio-a/conversations.json", file_a)],
        export_namespace=namespace, import_intent=intent,
    )
    initial_request = f"native-overlap-baseline-{uuid4()}"
    repo.prepare_native_request(changed_tenant, initial_request, initial_batch.conversations)
    assert repo.process_native_request(
        changed_tenant, initial_request, initial_batch.conversations,
    ).status == "completed"
    changed_a = json.loads(json.dumps(conversation_a))
    changed_a["mapping"]["msg-a-user"]["message"]["content"]["parts"][0] = "changed invented text"
    changed_file = json.dumps([changed_a], ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    changed_batch = parse_native_exports(
        [("portfolio-c/conversations.json", changed_file)],
        export_namespace=namespace, import_intent=intent,
    )
    changed_request = f"native-overlap-changed-{uuid4()}"
    repo.prepare_native_request(changed_tenant, changed_request, changed_batch.conversations)
    changed_result = repo.process_native_request(changed_tenant, changed_request, changed_batch.conversations)
    assert changed_result.status == "quarantined"


def test_native_typed_items_keep_duplicate_aliases_and_revoke_all_source_aliases(repo, engine) -> None:
    tenant = _tenant()
    fixture_root = ROOT / "tests/ingestion/fixtures/native_chatgpt"
    conversation_a = json.loads((fixture_root / "export-a/conversations.json").read_bytes())[0]
    conversation_b = json.loads((fixture_root / "export-b/conversations.json").read_bytes())[0]
    conversation_c = json.loads(json.dumps(conversation_b))
    conversation_c["id"] = "conv-synthetic-c"
    file_a = json.dumps([conversation_a, conversation_b], ensure_ascii=False,
                        separators=(",", ":")).encode("utf-8")
    file_b = json.dumps([conversation_a, conversation_c], ensure_ascii=False,
                        separators=(",", ":")).encode("utf-8")
    namespace, intent = "synthetic-e67-typed", "eidos-67-typed-items"
    first = parse_native_exports([("first/conversations.json", file_a)],
                                 export_namespace=namespace, import_intent=intent)
    second = parse_native_exports([("second/conversations.json", file_b)],
                                  export_namespace=namespace, import_intent=intent)
    first_a, b = first.conversations
    second_a, c = second.conversations

    def accepted(order, conversation, disposition="accepted"):
        provenance = conversation.provenance
        return NativeRequestItem(
            item_order=order, disposition=disposition, source_id=provenance.source_id,
            source_revision=provenance.source_revision, source_sha256=provenance.source_sha256_utf8,
            source_locator=provenance.source_locator, import_intent=provenance.import_intent,
            parser_version=provenance.parser_version, contract_version=provenance.contract_version,
            conversation=conversation,
        )

    items = [accepted(0, first_a), accepted(1, second_a, "duplicate"),
             accepted(2, b), accepted(3, c)]
    request_id = f"native-typed-{uuid4()}"
    prepared = repo.prepare_native_request(tenant, request_id, items)
    result = repo.process_native_request(tenant, request_id, items)
    assert prepared.status == "received"
    assert result.status == "completed" and not result.replayed
    assert repo.get_request_item_status(tenant, request_id, 0).item_outcome == "accepted"
    assert repo.get_request_item_status(tenant, request_id, 1).item_outcome == "duplicate"
    a0, a1 = repo.get_request_import(tenant, request_id, 0), repo.get_request_import(tenant, request_id, 1)
    assert a0 is not None and a1 is not None
    assert a0["import"]["import_id"] == a1["import"]["import_id"]
    assert a0["request_provenance"] == {
        "source_sha256": hashlib.sha256(file_a).hexdigest(),
        "source_locator": "first/conversations.json#/0",
    }
    assert a1["request_provenance"] == {
        "source_sha256": hashlib.sha256(file_b).hexdigest(),
        "source_locator": "second/conversations.json#/0",
    }
    replay = repo.process_native_request(tenant, request_id, items)
    assert replay.replayed and replay.status == "completed"
    events = repo.pending_import_events(tenant)
    assert len(events) == 1
    event = next(item for item in events if item["request_id"] == request_id)
    assert [(item["item_order"], item["native_disposition"]) for item in event["result_ids"]] == [
        (0, "accepted"), (1, "duplicate"), (2, "accepted"), (3, "accepted"),
    ]

    second_request_id = f"native-typed-second-{uuid4()}"
    other_alias = [accepted(0, second_a)]
    repo.prepare_native_request(tenant, second_request_id, other_alias)
    assert repo.process_native_request(tenant, second_request_id, other_alias).status == "completed"
    assert repo.delete_source(tenant, first_a.provenance.source_id, first_a.provenance.source_revision)

    assert repo.get_request_import(tenant, request_id, 0) is None
    assert repo.get_request_import(tenant, request_id, 1) is None
    assert repo.get_request_import(tenant, second_request_id, 0) is None
    assert repo.get_request_import(tenant, request_id, 2) is not None
    assert repo.get_request_import(tenant, request_id, 3) is not None
    assert repo.process_native_request(tenant, request_id, items).replayed
    assert repo.get_request_import(tenant, request_id, 0) is None
    events = repo.pending_import_events(tenant)
    event = next(item for item in events if item["request_id"] == request_id)
    assert {item["item_order"] for item in event["result_ids"]} == {2, 3}
    with engine.begin() as connection:
        connection.execute(text("SELECT set_config('eidos.tenant_id',:tenant,true)"), {"tenant": tenant})
        assert connection.execute(text(
            "SELECT count(*) FROM eidos_import_request_items WHERE tenant_id=:tenant "
            "AND source_id=:source AND source_revision=:revision"
        ), {"tenant": tenant, "source": first_a.provenance.source_id,
            "revision": first_a.provenance.source_revision}).scalar_one() == 0
        assert connection.execute(text(
            "SELECT count(*) FROM eidos_imports WHERE tenant_id=:tenant AND source_id=:source "
            "AND source_revision=:revision"
        ), {"tenant": tenant, "source": first_a.provenance.source_id,
            "revision": first_a.provenance.source_revision}).scalar_one() == 0


def test_native_abstention_is_a_durable_quarantine_request_and_outbox_item(repo, engine) -> None:
    tenant = _tenant()
    accepted = parse_native_exports(
        [("accepted/conversations.json", (ROOT / "tests/ingestion/fixtures/native_chatgpt/export-a/conversations.json").read_bytes())],
        export_namespace="synthetic-e67-abstention-storage", import_intent="eidos-67-abstention",
    ).conversations[0]
    rejected_file = (ROOT / "tests/ingestion/fixtures/native_chatgpt/export-b/conversations.json").read_bytes()
    rejected_json = json.loads(rejected_file)
    rejected_json[0]["mapping"]["msg-b-user"]["message"]["content"]["content_type"] = "image"
    rejected_file = json.dumps(rejected_json, separators=(",", ":")).encode("utf-8")
    rejected = parse_native_exports(
        [("unsupported/conversations.json", rejected_file)],
        export_namespace="synthetic-e67-abstention-storage", import_intent="eidos-67-abstention",
    ).outcomes[0]
    intent, parser, contract = (
        accepted.provenance.import_intent, accepted.provenance.parser_version,
        accepted.provenance.contract_version,
    )
    items = [
        NativeRequestItem(
            0, "accepted", accepted.provenance.source_id, accepted.provenance.source_revision,
            accepted.provenance.source_sha256_utf8, accepted.provenance.source_locator,
            intent, parser, contract, conversation=accepted,
        ),
        NativeRequestItem(
            1, "abstained", rejected.source_id, rejected.source_revision,
            rejected.source_sha256_utf8, "unsupported/conversations.json#/0",
            intent, parser, contract, quarantine_reason="native_conversation_unsupported",
        ),
    ]
    request_id = f"native-abstained-{uuid4()}"
    repo.prepare_native_request(tenant, request_id, items)
    result = repo.process_native_request(tenant, request_id, items)
    assert result.status == "completed_with_errors"
    assert repo.get_request_item_status(tenant, request_id, 0).item_outcome == "accepted"
    assert repo.get_request_item_status(tenant, request_id, 1).item_outcome == "quarantined"
    request = repo.get_request(tenant, request_id)
    rejected_item = request["items"][1]
    assert rejected_item["source_sha256"] == hashlib.sha256(rejected_file).hexdigest()
    assert rejected_item["source_locator"] == "unsupported/conversations.json#/0"
    assert rejected_item["native_disposition"] == "abstained"
    events = repo.pending_import_events(tenant)
    event = next(item for item in events if item["request_id"] == request_id)
    assert len(event["result_ids"]) == 2
    assert event["result_ids"][1]["native_disposition"] == "abstained"
    with engine.begin() as connection:
        connection.execute(text("SELECT set_config('eidos.tenant_id',:tenant,true)"), {"tenant": tenant})
        record = connection.execute(text(
            "SELECT source_sha256_utf8,reason FROM eidos_parser_quarantine_records "
            "WHERE tenant_id=:tenant AND source_id=:source AND source_revision=:revision"
        ), {"tenant": tenant, "source": rejected.source_id,
            "revision": rejected.source_revision}).mappings().one()
        assert record["source_sha256_utf8"] == hashlib.sha256(rejected_file).hexdigest()
        assert record["reason"] == "native_conversation_unsupported"
