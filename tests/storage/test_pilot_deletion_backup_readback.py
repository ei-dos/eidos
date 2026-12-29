from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
from urllib.parse import urlparse
from uuid import uuid4

import pytest
from sqlalchemy import create_engine, text

from eidos.ingestion.native import parse_native_exports
from eidos.storage import NativeRequestItem, PostgresRepository
from eidos.storage.external_deletion_ledger import ExternalDeletionLedger
from eidos.storage.pilot_backup_archive import PilotBackupArchiveStore
from eidos.storage.pilot_backup_manifest import create_backup_manifest


ROOT = Path(__file__).resolve().parents[2]


def _e103_database_url() -> str:
    env_path = next(
        (base / ".runtime/eidos-103-synthetic-pg/.env"
         for base in (ROOT, *ROOT.parents)
         if (base / ".runtime/eidos-103-synthetic-pg/.env").is_file()),
        None,
    )
    if env_path is None:
        raise RuntimeError("E103 disposable database config is unavailable")
    values = {}
    for line in env_path.read_text(encoding="utf-8").splitlines():
        if not line or line.lstrip().startswith("#"):
            continue
        key, separator, value = line.partition("=")
        if separator:
            values[key.strip()] = value.strip()
    url = os.environ.get("EIDOS_DATABASE_URL") or values.get("EIDOS_DATABASE_URL", "")
    parsed = urlparse(url)
    if (
        values.get("EIDOS_DB_NAME") != "eidos_m7_e103_test"
        or parsed.scheme not in {"postgresql", "postgresql+psycopg"}
        or parsed.hostname not in {"127.0.0.1", "localhost"}
        or parsed.port != 55442
        or parsed.path != "/eidos_m7_e103_test"
        or parsed.username != "eidos_m7_e103_app"
    ):
        raise RuntimeError("effective E103 database URL is outside its fixed local target")
    return url.replace("postgresql://", "postgresql+psycopg://", 1)


@pytest.fixture(scope="session")
def engine():
    url = os.environ.get("EIDOS_DATABASE_URL") or os.environ.get("DATABASE_URL") or _e103_database_url()
    parsed = urlparse(url)
    if (
        parsed.hostname not in {"127.0.0.1", "localhost"}
        or parsed.port != 55442
        or parsed.path != "/eidos_m7_e103_test"
        or parsed.username != "eidos_m7_e103_app"
    ):
        raise RuntimeError("effective E103 database URL is outside its fixed local target")
    created = create_engine(url.replace("postgresql://", "postgresql+psycopg://", 1), pool_pre_ping=True)
    yield created
    created.dispose()


def _items(batch) -> list[NativeRequestItem]:
    result = []
    for order, outcome in enumerate(batch.outcomes):
        conversation = outcome.conversation
        assert conversation is not None
        provenance = conversation.provenance
        result.append(NativeRequestItem(
            item_order=order,
            disposition=outcome.status,
            source_id=outcome.source_id,
            source_revision=outcome.source_revision,
            source_sha256=outcome.source_sha256_utf8,
            source_locator=outcome.source_locator,
            import_intent=provenance.import_intent,
            parser_version=provenance.parser_version,
            contract_version=provenance.contract_version,
            conversation=conversation,
        ))
    return result


def test_file_deletion_invalidates_old_backup_and_allows_verified_b_only_successor(
    engine, tmp_path, monkeypatch,
) -> None:
    tenant_id = f"e103-backup-readback-{uuid4()}"
    request_id = f"e103-backup-readback-request-{uuid4()}"
    ledger_path = tmp_path / "external-deletion-ledger.json"
    monkeypatch.setenv("EIDOS_DELETION_LEDGER_PATH", str(ledger_path))
    ledger = ExternalDeletionLedger(ledger_path)
    ledger.initialize()
    signing_key = b"eidos-e103-backup-readback-synthetic-key-32"
    store = PilotBackupArchiveStore(
        tmp_path / "backup-archive", ledger=ledger, trusted_signing_key=signing_key,
    )
    repository = PostgresRepository(engine)
    fixture_root = ROOT / "tests" / "ingestion" / "fixtures" / "native_chatgpt"
    raw_a = json.loads((fixture_root / "export-a" / "conversations.json").read_bytes())[0]
    raw_b = json.loads((fixture_root / "export-b" / "conversations.json").read_bytes())[0]
    file_a = json.dumps([raw_a], ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    file_b = json.dumps([raw_b], ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    digest_a, digest_b = hashlib.sha256(file_a).hexdigest(), hashlib.sha256(file_b).hexdigest()
    items = _items(parse_native_exports(
        [("synthetic-a.json", file_a), ("synthetic-b.json", file_b)],
        export_namespace="eidos-103-backup-readback",
        import_intent="eidos-103-delete-and-backup-regression",
    ))
    assert [item.disposition for item in items] == ["accepted", "accepted"]

    try:
        repository.prepare_native_request(tenant_id, request_id, items)
        assert repository.process_native_request(tenant_id, request_id, items).status == "completed"

        old_archive = b"synthetic E103 backup with distinct A and B files"
        old_manifest = create_backup_manifest(
            old_archive, tenant_id=tenant_id, backup_generation=0,
            source_digests=[digest_a, digest_b], signing_key=signing_key,
        )
        assert store.promote(
            tenant_id=tenant_id, archive_bytes=old_archive,
            manifest_bytes=old_manifest, scratch_engine=engine,
        )

        assert repository.delete_file(tenant_id, source_sha256=digest_a)
        assert repository.get_request_import(tenant_id, request_id, 0) is None
        survivor = repository.get_request_import(tenant_id, request_id, 1)
        assert survivor is not None and survivor["import"]["conversation_id"] == raw_b["id"]
        assert not store.restore_preflight(
            tenant_id=tenant_id, archive_bytes=old_archive,
            manifest_bytes=old_manifest, scratch_engine=engine,
        )
        assert not store.promote(
            tenant_id=tenant_id, archive_bytes=old_archive,
            manifest_bytes=old_manifest, scratch_engine=engine,
        )

        successor_archive = b"synthetic E103 verified B-only successor backup"
        successor_manifest = create_backup_manifest(
            successor_archive, tenant_id=tenant_id, backup_generation=1,
            source_digests=[digest_b], signing_key=signing_key,
        )
        assert store.promote(
            tenant_id=tenant_id, archive_bytes=successor_archive,
            manifest_bytes=successor_manifest, scratch_engine=engine,
        )
        assert store.restore_preflight(
            tenant_id=tenant_id, archive_bytes=successor_archive,
            manifest_bytes=successor_manifest, scratch_engine=engine,
        )
        current = store.current_backup()
        assert current is not None
        assert current.archive_bytes == successor_archive
        assert current.manifest.source_digests == (digest_b,)
        assert store.prune_affected_archives() == 1
        assert store.current_backup().archive_bytes == successor_archive
        assert repository.get_request_import(tenant_id, request_id, 1) is not None
    finally:
        with engine.begin() as connection:
            connection.execute(text("SELECT set_config('eidos.tenant_id',:tenant,true)"),
                               {"tenant": tenant_id})
            for table in (
                "eidos_active_import_selection_refs", "eidos_active_import_selections",
                "eidos_import_jobs", "eidos_import_outbox", "eidos_import_request_items",
                "eidos_import_requests", "eidos_parser_quarantine_records", "eidos_imports",
                "eidos_source_identity_fences", "eidos_deletion_ledger",
            ):
                connection.execute(text(f"DELETE FROM {table} WHERE tenant_id=:tenant"), {"tenant": tenant_id})
