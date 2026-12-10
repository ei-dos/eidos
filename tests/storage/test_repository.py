from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import sys
from uuid import uuid4

import pytest
from sqlalchemy import create_engine, text

from eidos.ingestion.parser import parse_document, parse_documents, QuarantineRecord
from eidos.storage import PostgresRepository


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
                text("DELETE FROM eidos_parser_quarantine_records WHERE tenant_id = :tenant_id"),
                {"tenant_id": tenant_id},
            )
            connection.execute(
                text("DELETE FROM eidos_imports WHERE tenant_id = :tenant_id"),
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
    assert revision == "0002_parser_quarantine_records"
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
