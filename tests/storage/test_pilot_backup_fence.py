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
from eidos.storage.pilot_backup_manifest import create_backup_manifest
from eidos.storage.pilot_backup_fence import restored_scratch_database_allowed

ROOT = Path(__file__).resolve().parents[2]


def _database_url() -> str:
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
        if line and not line.lstrip().startswith("#"):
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
        or parsed.username != "eidos_m7_e103_app"
    ):
        raise RuntimeError("effective E103 database URL is outside its fixed local target")
    return url.replace("postgresql://", "postgresql+psycopg://", 1)


@pytest.fixture(scope="session")
def engine():
    value = os.environ.get("EIDOS_DATABASE_URL") or os.environ.get("DATABASE_URL")
    url = _database_url() if value is None else value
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


def _native_items():
    fixture_root = ROOT / "tests" / "ingestion" / "fixtures" / "native_chatgpt"
    raw_a = json.loads((fixture_root / "export-a" / "conversations.json").read_bytes())[0]
    raw_b = json.loads((fixture_root / "export-b" / "conversations.json").read_bytes())[0]
    file_a = json.dumps([raw_a], ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    file_b = json.dumps([raw_b], ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    batch = parse_native_exports(
        [("archive-a.json", file_a), ("archive-b.json", file_b)],
        export_namespace="eidos-103-backup-fence",
        import_intent="eidos-103-stale-backup-regression",
    )
    items = []
    for order, outcome in enumerate(batch.outcomes):
        conversation = outcome.conversation
        assert conversation is not None
        provenance = conversation.provenance
        items.append(NativeRequestItem(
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
    return items, hashlib.sha256(file_a).hexdigest(), hashlib.sha256(file_b).hexdigest()


def test_stale_scratch_archive_with_a_and_b_is_denied_by_database_membership(engine, tmp_path, monkeypatch):
    tenant_id = f"e103-backup-fence-{uuid4()}"
    request_id = f"e103-stale-archive-{uuid4()}"
    ledger_path = tmp_path / "external-deletions.json"
    monkeypatch.setenv("EIDOS_DELETION_LEDGER_PATH", str(ledger_path))
    ledger = ExternalDeletionLedger(ledger_path)
    ledger.initialize()
    items, file_a_sha256, _file_b_sha256 = _native_items()
    assert len(items) == 2
    assert len({item.source_sha256 for item in items}) == 2
    archive_bytes = b"EIDOS synthetic stale A+B backup bytes"
    trusted_signing_key = b"eidos-synthetic-backup-manifest-key-32-bytes"
    manifest = create_backup_manifest(
        archive_bytes,
        tenant_id=tenant_id,
        backup_generation=0,
        source_digests=tuple(item.source_sha256 for item in items),
        signing_key=trusted_signing_key,
    )

    # The scratch database represents a stale pre-deletion A+B archive. The
    # trusted check must derive actual membership from its rows, not an A/B list
    # supplied by the caller.
    repository = PostgresRepository(engine)
    try:
        repository.prepare_native_request(tenant_id, request_id, items)
        assert repository.process_native_request(tenant_id, request_id, items).status == "completed"
        ledger.record_file_deletion(tenant_id, file_a_sha256)
        observed_membership = {}
        check_membership = ledger.is_archive_restore_allowed

        def capture_membership(checked_tenant_id, *, archive_digests, backup_generation):
            observed_membership["digests"] = tuple(archive_digests)
            observed_membership["generation"] = backup_generation
            return check_membership(
                checked_tenant_id,
                archive_digests=archive_digests,
                backup_generation=backup_generation,
            )

        monkeypatch.setattr(ledger, "is_archive_restore_allowed", capture_membership)
        assert not restored_scratch_database_allowed(
            engine,
            ledger,
            manifest_bytes=None,
            archive_bytes=archive_bytes,
            expected_tenant_id=tenant_id,
            trusted_signing_key=trusted_signing_key,
        )
        assert not restored_scratch_database_allowed(
            engine,
            ledger,
            manifest_bytes=manifest[:-2] + b"00",
            archive_bytes=archive_bytes,
            expected_tenant_id=tenant_id,
            trusted_signing_key=trusted_signing_key,
        )
        assert not restored_scratch_database_allowed(
            engine,
            ledger,
            manifest_bytes=manifest,
            archive_bytes=archive_bytes,
            expected_tenant_id=tenant_id,
            trusted_signing_key=trusted_signing_key,
        )
        incomplete_manifest = create_backup_manifest(
            archive_bytes,
            tenant_id=tenant_id,
            backup_generation=1,
            source_digests=[items[-1].source_sha256],
            signing_key=trusted_signing_key,
        )
        assert not restored_scratch_database_allowed(
            engine,
            ledger,
            manifest_bytes=incomplete_manifest,
            archive_bytes=archive_bytes,
            expected_tenant_id=tenant_id,
            trusted_signing_key=trusted_signing_key,
        )
        assert set(observed_membership["digests"]) == {item.source_sha256 for item in items}
        assert observed_membership["generation"] == 0
    finally:
        with engine.begin() as connection:
            connection.execute(text("SELECT set_config('eidos.tenant_id',:tenant,true)"), {"tenant": tenant_id})
            for table in (
                "eidos_active_import_selection_refs", "eidos_active_import_selections",
                "eidos_import_jobs", "eidos_import_outbox", "eidos_import_request_items",
                "eidos_import_requests", "eidos_parser_quarantine_records", "eidos_imports",
                "eidos_source_identity_fences", "eidos_deletion_ledger",
            ):
                connection.execute(text(f"DELETE FROM {table} WHERE tenant_id=:tenant"), {"tenant": tenant_id})
