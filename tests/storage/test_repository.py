from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import sys
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from threading import Barrier
from uuid import uuid4

import pytest
from sqlalchemy import create_engine, text

from eidos.ingestion.parser import parse_document, parse_documents, QuarantineRecord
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


def _payload(*, changed: bool = False) -> bytes:
    data = json.loads((ROOT / "tests/fixtures/m1_synthetic.json").read_text(encoding="utf-8"))
    if changed:
        data["messages"][0]["content_parts"][0]["text"] += " altered"
    return json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode("utf-8")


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
    assert revision == "0012_span_transform_version"
    migration = ROOT / "migrations/versions" / f"{revision}.py"
    manifest = json.loads((ROOT / "migrations/checksums.json").read_text(encoding="utf-8"))
    assert checksum == hashlib.sha256(migration.read_bytes()).hexdigest()
    assert checksum == manifest[migration.name]


def test_roundtrip_preserves_lineage_parts_evidence_roles_and_unknown_time(repo) -> None:
    tenant = _tenant()
    result = repo.import_conversation(tenant, parse_document(_payload()))
    stored = repo.get_import(tenant, result.import_id)
    assert stored is not None
    imported = stored["import"]
    assert imported["source_id"] == "synthetic:canonical-conversation"
    assert imported["conversation_id"] == "C1"
    assert imported["source_sha256"] == parse_document(_payload()).provenance.source_sha256_utf8
    assert imported["identity_sha256"] == imported["source_sha256"]
    assert len(stored["messages"]) == 5
    assert stored["messages"][0]["role"] == "user"
    assert stored["messages"][0]["content_part_id"] == "M1-P1"
    assert stored["messages"][0]["text_content"] == "음악을 좋아해. 데이터 엔지니어가 되고 싶어."
    known = next(row for row in stored["messages"] if row["source_message_id"] == "M1")
    unknown = next(row for row in stored["messages"] if row["source_message_id"] == "M4")
    assert known["source_time_original"] == "2026-01-01T09:00:00Z"
    assert known["source_time_utc"].isoformat() == "2026-01-01T09:00:00+00:00"
    assert unknown["source_time_state"] == "unknown"
    assert unknown["source_time_original"] is None and unknown["source_time_utc"] is None
    assert len(stored["evidence"]) == 5
    assert stored["evidence"][0]["text_sha256"]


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


def test_process_request_still_requires_existing_prepared_request(repo, engine) -> None:
    tenant, request_id = _tenant(), f"unprepared-{uuid4()}"
    with pytest.raises(ValueError, match="unknown request_id"):
        repo.process_request(tenant, request_id, [_payload()])
    with engine.begin() as connection:
        connection.execute(text("SELECT set_config('eidos.tenant_id',:tenant,true)"), {"tenant": tenant})
        assert connection.execute(text(
            "SELECT count(*) FROM eidos_import_requests WHERE tenant_id=:tenant AND request_id=:request"
        ), {"tenant": tenant, "request": request_id}).scalar_one() == 0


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


def test_batched_message_parts_replay_and_transaction_rollback(repo, engine, monkeypatch) -> None:
    tenant = _tenant()
    parsed = parse_document(_payload())
    first = repo.import_conversation(tenant, parsed)
    replay = repo.import_conversation(tenant, parse_document(_payload()))
    assert replay.import_id == first.import_id and replay.replayed
    stored = repo.get_import(tenant, first.import_id)
    assert len(stored["messages"]) == len(parsed.messages)
    assert [row["source_message_id"] for row in stored["messages"]] == [
        message.source_message_id for message in parsed.messages
    ]
    assert sum(len(message.content_parts) for message in parsed.messages) == sum(
        1 for message in stored["messages"] if message["content_part_id"]
    )

    failing_tenant = _tenant()
    def fail_after_batched_inserts(*args, **kwargs):
        raise RuntimeError("injected evidence failure")
    monkeypatch.setattr(PostgresRepository, "_insert_evidence", staticmethod(fail_after_batched_inserts))
    with pytest.raises(RuntimeError, match="injected evidence failure"):
        repo.import_conversation(failing_tenant, parse_document(_payload()))
    with engine.begin() as connection:
        connection.execute(text("SELECT set_config('eidos.tenant_id', :tenant, true)"),
                           {"tenant": failing_tenant})
        assert connection.execute(text(
            "SELECT count(*) FROM eidos_imports WHERE tenant_id=:tenant"),
            {"tenant": failing_tenant}).scalar_one() == 0
        assert connection.execute(text(
            "SELECT count(*) FROM eidos_messages WHERE tenant_id=:tenant"),
            {"tenant": failing_tenant}).scalar_one() == 0
        assert connection.execute(text(
            "SELECT count(*) FROM eidos_content_parts WHERE tenant_id=:tenant"),
            {"tenant": failing_tenant}).scalar_one() == 0


def test_evidence_lookup_preserves_first_duplicate_message_behavior() -> None:
    conversation = parse_document(_payload())
    span = conversation.evidence_spans[0]
    original = next(message for message in conversation.messages
                    if message.source_message_id == span.source_message_id)
    first = replace(original, content_parts=())
    duplicate = replace(original, order=len(conversation.messages))
    malformed = replace(
        conversation,
        messages=(first, *conversation.messages[1:], duplicate),
        evidence_spans=(span,),
    )
    with pytest.raises(StopIteration):
        PostgresRepository._insert_evidence(None, "tenant", uuid4(), malformed)


def test_same_source_identity_and_digest_replays_once(repo) -> None:
    tenant = _tenant()
    parsed = parse_document(_payload())
    first = repo.import_conversation(tenant, parsed)
    replay = repo.import_conversation(tenant, parse_document(_payload()))
    assert replay == type(first)(first.import_id, "accepted", True)
    assert repo.get_import(tenant, first.import_id)["messages"]


def test_conflicting_source_revision_is_quarantined_without_text_merge(repo) -> None:
    tenant = _tenant()
    accepted = repo.import_conversation(tenant, parse_document(_payload()))
    conflict_conversation = parse_document(_payload(changed=True))
    conflict = repo.import_conversation(tenant, conflict_conversation)
    repeated = repo.import_conversation(tenant, parse_document(_payload(changed=True)))
    assert accepted.status == "accepted"
    assert conflict.status == "quarantined" and not conflict.replayed
    assert repeated.import_id == conflict.import_id and repeated.replayed
    quarantined = repo.get_import(tenant, conflict.import_id)
    assert quarantined["import"]["quarantine_reason"]
    assert quarantined["messages"] == []
    assert repo.get_import(tenant, accepted.import_id)["messages"][0]["text_content"].endswith("싶어.")


def test_tenant_isolation_and_ordered_delete(repo, engine) -> None:
    owner = _tenant()
    other = _tenant()
    result = repo.import_conversation(owner, parse_document(_payload()))
    with engine.connect() as connection:
        unscoped_count = connection.execute(
            text("SELECT count(*) FROM eidos_imports WHERE import_id = :import_id"),
            {"import_id": result.import_id},
        ).scalar_one()
    assert unscoped_count == 0
    assert repo.get_import(other, result.import_id) is None
    assert repo.delete_import(other, result.import_id) is False
    assert repo.delete_import(owner, result.import_id) is True
    assert repo.get_import(owner, result.import_id) is None


def test_tenant_id_must_be_nonempty(repo) -> None:
    with pytest.raises(ValueError, match="tenant_id"):
        repo.import_conversation(" ", parse_document(_payload()))


def test_parser_quarantine_known_identity_is_readable_idempotent_and_tenant_scoped(repo) -> None:
    tenant, other = _tenant(), _tenant()
    invalid = json.loads(_payload())
    invalid["contract_version"] = "unsupported"
    source_bytes = json.dumps(invalid, ensure_ascii=False).encode("utf-8")
    _, records = parse_documents([source_bytes])
    assert len(records) == 1
    record = records[0]
    assert record.source_id == "synthetic:canonical-conversation"
    assert record.source_revision == "1"
    assert len(record.source_sha256_utf8) == 64

    first = repo.persist_parser_quarantines(tenant, records)
    replay = repo.persist_parser_quarantines(tenant, records)
    assert len(first) == len(replay) == 1
    assert first[0].status == "stored" and first[0].replayed is False
    assert replay[0].record_id == first[0].record_id
    assert replay[0].status == "replayed" and replay[0].replayed is True
    assert repo.get_parser_quarantine(tenant, first[0].record_id) == record
    assert repo.get_parser_quarantine(other, first[0].record_id) is None
    assert repo.delete_parser_quarantine(other, first[0].record_id) is False
    assert repo.delete_parser_quarantine(tenant, first[0].record_id) is True
    assert repo.get_parser_quarantine(tenant, first[0].record_id) is None


def test_empty_digest_parser_quarantines_remain_distinct_on_every_call(repo) -> None:
    tenant = _tenant()
    _, records = parse_documents(["not bytes", {"not": "bytes"}])
    assert len(records) == 2
    assert all(record.source_id is None and record.source_revision is None for record in records)
    assert all(record.source_sha256_utf8 == "" for record in records)

    first = repo.persist_parser_quarantines(tenant, records)
    second = repo.persist_parser_quarantines(tenant, records)
    assert len(first) == len(second) == 2
    assert len({item.record_id for item in first}) == 2
    assert len({item.record_id for item in second}) == 2
    assert {item.record_id for item in first}.isdisjoint(item.record_id for item in second)
    assert all(item.status == "stored" and not item.replayed for item in first + second)
    assert [repo.get_parser_quarantine(tenant, item.record_id) for item in first] == list(records)
    for item in first + second:
        assert repo.delete_parser_quarantine(tenant, item.record_id) is True


def test_nonempty_digest_dedup_includes_source_identity(repo) -> None:
    tenant = _tenant()
    digest = "a" * 64
    first_record = QuarantineRecord("source-a", "1", "invalid payload", digest)
    same_record = QuarantineRecord("source-a", "1", "invalid payload", digest)
    different_identity = QuarantineRecord("source-b", "1", "invalid payload", digest)
    first, replay, distinct = repo.persist_parser_quarantines(
        tenant, [first_record, same_record, different_identity]
    )
    assert first.record_id == replay.record_id
    assert first.status == "stored" and replay.status == "replayed"
    assert first.replayed is False and replay.replayed is True
    assert distinct.record_id != first.record_id
    assert distinct.status == "stored"
    for item in (first, distinct):
        assert repo.delete_parser_quarantine(tenant, item.record_id) is True


def test_empty_quarantine_batch_is_noop(repo) -> None:
    assert repo.persist_parser_quarantines(_tenant(), []) == ()


def test_same_bytes_under_distinct_intents_create_distinct_imports(repo) -> None:
    tenant = _tenant()
    first = repo.import_conversation(tenant, parse_document(_payload(), import_intent="intent-a"))
    second = repo.import_conversation(tenant, parse_document(_payload(), import_intent="intent-b"))
    assert first.status == second.status == "accepted"
    assert first.import_id != second.import_id


def test_changed_digest_under_different_intent_conflicts_and_quarantines(repo) -> None:
    tenant = _tenant()
    accepted = repo.import_conversation(tenant, parse_document(_payload(), import_intent="intent-a"))
    conflict = repo.import_conversation(tenant, parse_document(_payload(changed=True), import_intent="intent-b"))
    assert accepted.status == "accepted"
    assert conflict.status == "quarantined"
    assert repo.get_import(tenant, conflict.import_id)["messages"] == []


def test_same_digest_with_changed_source_time_metadata_quarantines(repo) -> None:
    tenant = _tenant()
    original = parse_document(_payload(), import_intent="same-intent")
    changed_messages = list(original.messages)
    changed_messages[0] = replace(
        changed_messages[0], source_time_original="2026-01-01T10:00:00Z",
        source_time_utc="2026-01-01T10:00:00Z",
    )
    changed = replace(original, messages=tuple(changed_messages))
    accepted = repo.import_conversation(tenant, original)
    rejected = repo.import_conversation(tenant, changed)
    replay = repo.import_conversation(tenant, changed)
    second_messages = list(original.messages)
    second_messages[0] = replace(
        second_messages[0], source_time_original="2026-01-01T11:00:00Z",
        source_time_utc="2026-01-01T11:00:00Z",
    )
    other_changed = replace(original, messages=tuple(second_messages))
    distinct_rejection = repo.import_conversation(tenant, other_changed)
    distinct_replay = repo.import_conversation(tenant, other_changed)
    assert accepted.status == "accepted"
    assert rejected.status == "quarantined" and not rejected.replayed
    assert replay.import_id == rejected.import_id and replay.replayed
    assert distinct_rejection.status == "quarantined" and not distinct_rejection.replayed
    assert distinct_rejection.import_id != rejected.import_id
    assert distinct_replay.import_id == distinct_rejection.import_id and distinct_replay.replayed


def test_prepare_fingerprint_binds_ordered_multiple_items_and_changed_payload(repo) -> None:
    tenant, request_id = _tenant(), f"fingerprint-{uuid4()}"
    first = _payload()
    second_doc = json.loads(first)
    second_doc["source"]["source_id"] = "synthetic:ordered-second"
    second_doc["conversation_id"] = "C-second"
    second = json.dumps(second_doc, ensure_ascii=False, separators=(",", ":")).encode()
    prepared = repo.prepare_request(tenant, request_id, [first, second])
    replay = repo.prepare_request(tenant, request_id, [first, second])
    reverse = repo.prepare_request(tenant, f"reverse-{uuid4()}", [second, first])
    assert prepared.fingerprint == replay.fingerprint
    assert replay.replayed
    assert reverse.fingerprint != prepared.fingerprint
    with pytest.raises(ValueError, match="different fingerprint"):
        repo.prepare_request(tenant, request_id, [first, _payload(changed=True)])


def test_quarantined_first_fences_identity_against_later_different_valid_bytes(repo) -> None:
    tenant = _tenant()
    invalid = json.loads(_payload())
    invalid["contract_version"] = "unsupported"
    bad_bytes = json.dumps(invalid, separators=(",", ":")).encode()
    _, bad_records = parse_documents([bad_bytes])
    repo.persist_parser_quarantines(tenant, bad_records)
    later = repo.import_conversation(tenant, parse_document(_payload(), import_intent="fresh-intent"))
    assert later.status == "quarantined"
    assert repo.get_import(tenant, later.import_id)["messages"] == []


def test_disagreeing_recovered_quarantines_mark_identity_fence_conflicted(repo, engine) -> None:
    tenant = _tenant()
    source_id, revision = "synthetic:conflicted-quarantine", "7"
    records = [
        QuarantineRecord(source_id, revision, "invalid A", "a" * 64),
        QuarantineRecord(source_id, revision, "invalid B", "b" * 64),
    ]
    stored = repo.persist_parser_quarantines(tenant, records)
    assert len(stored) == 2
    with engine.begin() as connection:
        connection.execute(text("SELECT set_config('eidos.tenant_id',:tenant,true)"), {"tenant": tenant})
        fence = connection.execute(text(
            "SELECT source_sha256,conflicted FROM eidos_source_identity_fences "
            "WHERE tenant_id=:tenant AND source_id=:source AND source_revision=:revision"
        ), {"tenant": tenant, "source": source_id, "revision": revision}).one()
    assert fence.source_sha256 is None and fence.conflicted is True
    data = json.loads(_payload())
    data["source"]["source_id"] = source_id
    data["source"]["revision"] = revision
    result = repo.import_conversation(tenant, parse_document(json.dumps(data).encode()))
    assert result.status == "quarantined"


def test_request_lifecycle_prepare_process_cancel_and_evidence_read(repo) -> None:
    tenant, request_id = _tenant(), f"request-{uuid4()}"
    payload = _payload()
    prepared = repo.prepare_request(tenant, request_id, [payload])
    assert prepared.status == "received" and not prepared.replayed
    assert repo.prepare_request(tenant, request_id, [payload]).replayed
    assert repo.get_request(tenant, request_id)["request"]["status"] == "received"
    assert repo.get_request_evidence(tenant, request_id, 0) is None
    completed = repo.process_request(tenant, request_id, [payload])
    assert completed.status == "completed"
    assert len(repo.get_request_evidence(tenant, request_id, 0)) == 5
    assert repo.cancel_request(tenant, request_id) is False
    assert repo.delete_request(tenant, request_id) is True
    assert repo.get_request(tenant, request_id)["request"]["status"] == "deleted"
    assert repo.get_request_evidence(tenant, request_id, 0) is None
    with pytest.raises(ValueError, match="tombstoned"):
        repo.prepare_request(tenant, request_id, [payload])


def test_cancel_received_request_prevents_later_process(repo) -> None:
    tenant, request_id = _tenant(), f"cancel-{uuid4()}"
    payload = _payload()
    repo.prepare_request(tenant, request_id, [payload])
    assert repo.cancel_request(tenant, request_id) is True
    with pytest.raises(ValueError, match="terminal or tombstoned"):
        repo.process_request(tenant, request_id, [payload])
    assert repo.get_request(tenant, request_id)["request"]["status"] == "cancelled"


def test_cancel_process_race_has_one_winner_and_no_writes_if_cancel_wins(repo, engine) -> None:
    tenant, request_id = _tenant(), f"race-{uuid4()}"
    payload = _payload()
    repo.prepare_request(tenant, request_id, [payload])
    barrier = Barrier(2)

    def cancel():
        barrier.wait()
        return repo.cancel_request(tenant, request_id)

    def process():
        barrier.wait()
        return repo.process_request(tenant, request_id, [payload])

    with ThreadPoolExecutor(max_workers=2) as pool:
        cancelled = pool.submit(cancel)
        processed = pool.submit(process)
        cancel_result = cancelled.result(timeout=10)
        try:
            process_result = processed.result(timeout=10)
        except ValueError as exc:
            assert "terminal or tombstoned" in str(exc)
            process_result = None
    if cancel_result:
        assert process_result is None
        assert repo.get_request(tenant, request_id)["request"]["status"] == "cancelled"
        with engine.begin() as connection:
            connection.execute(text("SELECT set_config('eidos.tenant_id',:tenant,true)"), {"tenant": tenant})
            assert connection.execute(text(
                "SELECT count(*) FROM eidos_imports WHERE tenant_id=:tenant"
            ), {"tenant": tenant}).scalar_one() == 0
    else:
        assert process_result is not None and process_result.status == "completed"
        assert repo.get_request(tenant, request_id)["request"]["status"] == "completed"


def test_mixed_valid_and_parser_quarantine_request_completes_with_metadata_only_for_invalid(repo) -> None:
    tenant, request_id = _tenant(), f"mixed-{uuid4()}"
    valid = _payload()
    invalid = b"\xff"
    repo.prepare_request(tenant, request_id, [valid, invalid])
    result = repo.process_request(tenant, request_id, [valid, invalid])
    assert result.status == "completed_with_errors"
    assert repo.get_request_evidence(tenant, request_id, 0)
    assert repo.get_request_evidence(tenant, request_id, 1) is None
    summary = repo.get_request(tenant, request_id)
    assert summary["items"][1]["item_status"] == "quarantined"
    assert "UTF-8 JSON" in summary["items"][1]["quarantine_reason"]


def test_request_delete_retains_fence_while_another_intent_is_live(repo, engine) -> None:
    tenant = _tenant()
    request_a, request_b = f"a-{uuid4()}", f"b-{uuid4()}"
    payload = _payload()
    repo.prepare_request(tenant, request_a, [payload], import_intents=["intent-a"])
    repo.process_request(tenant, request_a, [payload], import_intents=["intent-a"])
    repo.prepare_request(tenant, request_b, [payload], import_intents=["intent-b"])
    repo.process_request(tenant, request_b, [payload], import_intents=["intent-b"])
    assert repo.delete_request(tenant, request_a)
    with engine.begin() as connection:
        connection.execute(text("SELECT set_config('eidos.tenant_id',:tenant,true)"), {"tenant": tenant})
        assert connection.execute(text(
            "SELECT count(*) FROM eidos_source_identity_fences WHERE tenant_id=:tenant"
        ), {"tenant": tenant}).scalar_one() == 1
    assert repo.get_request_evidence(tenant, request_b, 0)


def test_source_delete_revokes_multi_item_request_and_all_reads(repo) -> None:
    tenant, request_id = _tenant(), f"multi-{uuid4()}"
    first = _payload()
    second_doc = json.loads(first)
    second_doc["source"]["source_id"] = "synthetic:second-source"
    second_doc["conversation_id"] = "C-second"
    second = json.dumps(second_doc, ensure_ascii=False, separators=(",", ":")).encode()
    repo.prepare_request(tenant, request_id, [first, second], import_intents=["a", "b"])
    repo.process_request(tenant, request_id, [first, second], import_intents=["a", "b"])
    assert repo.get_request_evidence(tenant, request_id, 1)
    assert repo.delete_source(tenant, "synthetic:canonical-conversation", "1")
    assert repo.get_request(tenant, request_id)["request"]["status"] == "source_deleted"
    assert repo.get_request_evidence(tenant, request_id, 1) is None


def test_prepare_group_quarantines_same_intent_conflicts_in_both_orders(repo) -> None:
    tenant = _tenant()
    payload_a = _payload()
    invalid = json.loads(payload_a)
    invalid["contract_version"] = "unsupported"
    payload_b = json.dumps(invalid, separators=(",", ":")).encode()
    for inputs in ([payload_a, payload_b], [payload_b, payload_a]):
        request_id = f"conflict-{uuid4()}"
        repo.prepare_request(tenant, request_id, inputs)
        result = repo.process_request(tenant, request_id, inputs)
        assert result.status == "quarantined"
        details = repo.get_request(tenant, request_id)
        assert len(details["items"]) == 2
        assert all(item["quarantine_record_id"] for item in details["items"])


def test_request_delete_serializes_with_same_identity_prepare(repo) -> None:
    tenant, old_id, new_id = _tenant(), f"old-{uuid4()}", f"new-{uuid4()}"
    payload = _payload()
    repo.prepare_request(tenant, old_id, [payload])
    barrier = Barrier(2)

    def delete_old():
        barrier.wait()
        return repo.delete_request(tenant, old_id)

    def prepare_new():
        barrier.wait()
        return repo.prepare_request(tenant, new_id, [payload]).status

    with ThreadPoolExecutor(max_workers=2) as pool:
        deleted = pool.submit(delete_old)
        prepared = pool.submit(prepare_new)
        assert deleted.result(timeout=10) is True
        assert prepared.result(timeout=10) == "received"
    assert repo.get_request(tenant, old_id)["request"]["status"] == "deleted"
    assert repo.get_request(tenant, new_id)["request"]["status"] == "received"


def test_source_delete_serializes_with_same_identity_prepare(repo) -> None:
    tenant, request_id = _tenant(), f"concurrent-{uuid4()}"
    payload = _payload()
    barrier = Barrier(2)

    def delete_identity():
        barrier.wait()
        return repo.delete_source(tenant, "synthetic:canonical-conversation", "1")

    def prepare_identity():
        barrier.wait()
        return repo.prepare_request(tenant, request_id, [payload]).status

    with ThreadPoolExecutor(max_workers=2) as pool:
        deleted = pool.submit(delete_identity)
        prepared = pool.submit(prepare_identity)
        assert deleted.result(timeout=10) is True
        assert prepared.result(timeout=10) == "received"
    status = repo.get_request(tenant, request_id)["request"]["status"]
    assert status in {"received", "source_deleted"}


def test_request_evidence_read_cannot_survive_completed_delete(repo) -> None:
    tenant, request_id = _tenant(), f"read-delete-{uuid4()}"
    payload = _payload()
    repo.prepare_request(tenant, request_id, [payload])
    repo.process_request(tenant, request_id, [payload])
    barrier = Barrier(2)

    def read():
        barrier.wait()
        return repo.get_request_evidence(tenant, request_id, 0)

    def delete():
        barrier.wait()
        return repo.delete_request(tenant, request_id)

    with ThreadPoolExecutor(max_workers=2) as pool:
        reader = pool.submit(read)
        deleter = pool.submit(delete)
        reader.result(timeout=10)
        assert deleter.result(timeout=10)
    assert repo.get_request_evidence(tenant, request_id, 0) is None
