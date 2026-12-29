from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import os
from pathlib import Path
from threading import Event
from time import monotonic, sleep
from urllib.parse import urlparse
from uuid import uuid4

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.exc import IntegrityError

from eidos.ingestion.native import parse_native_exports
from eidos.storage import NativeRequestItem, PostgresRepository
from eidos.storage.external_deletion_ledger import ExternalDeletionLedger

ROOT = Path(__file__).resolve().parents[2]


def _guard_e103_database_url(url: str) -> str:
    """Reject any effective test URL outside the fixed loopback E103 target."""
    parsed = urlparse(url)
    if (
        parsed.scheme not in {"postgresql", "postgresql+psycopg"}
        or parsed.hostname not in {"127.0.0.1", "localhost"}
        or parsed.port != 55442
        or parsed.path != "/eidos_m7_e103_test"
        or parsed.username != "eidos_m7_e103_app"
    ):
        raise RuntimeError("effective E103 test URL is outside its fixed local target")
    return url.replace("postgresql://", "postgresql+psycopg://", 1)


def _e103_database_url() -> str:
    """Read only the explicitly owned E103 disposable target; leave M1 guard intact."""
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
    url = values.get("EIDOS_DATABASE_URL", "")
    parsed = urlparse(url)
    if (
        values.get("EIDOS_DB_NAME") != "eidos_m7_e103_test"
        or values.get("EIDOS_DB_USER") != "eidos_m7_e103_app"
        or values.get("EIDOS_DB_PORT") != "55442"
        or parsed.scheme != "postgresql"
        or parsed.hostname not in {"127.0.0.1", "localhost"}
        or parsed.port != 55442
        or parsed.path != "/eidos_m7_e103_test"
        or parsed.username != "eidos_m7_e103_app"
    ):
        raise RuntimeError("E103 disposable database identity did not match its fixed local target")
    return _guard_e103_database_url(url)


def _effective_e103_database_url() -> str:
    override = os.environ.get("EIDOS_DATABASE_URL") or os.environ.get("DATABASE_URL")
    return _guard_e103_database_url(override) if override else _e103_database_url()


@pytest.fixture(scope="session")
def engine():
    url = _effective_e103_database_url()
    created = create_engine(url, pool_pre_ping=True)
    yield created
    created.dispose()


@pytest.fixture
def repo(engine):
    return PostgresRepository(engine)


def _items(batch):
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


def _initialize_external_ledger(tmp_path, monkeypatch) -> Path:
    path = tmp_path / "deletion-ledger.json"
    monkeypatch.setenv("EIDOS_DELETION_LEDGER_PATH", str(path))
    ExternalDeletionLedger(path).initialize()
    return path


def test_effective_database_url_override_is_guarded() -> None:
    with pytest.raises(RuntimeError, match="outside its fixed local target"):
        _guard_e103_database_url("postgresql://user:pw@example.com:5432/production")


def test_missing_external_ledger_blocks_restore_and_is_not_recreated(tmp_path) -> None:
    path = tmp_path / "missing-ledger.json"
    ledger = ExternalDeletionLedger(path)

    assert not ledger.is_archive_restore_allowed(
        "e103-missing-ledger", archive_digests=[], backup_generation=0,
    )
    with pytest.raises(RuntimeError, match="external deletion ledger is missing"):
        ledger.record_file_deletion("e103-missing-ledger", "a" * 64)
    assert not path.exists()


def test_file_delete_preserves_overlap_and_fences_replay_and_restore(
    repo, engine, tmp_path, monkeypatch,
) -> None:
    ledger_path = _initialize_external_ledger(tmp_path, monkeypatch)
    tenant_id = f"e103-file-delete-{uuid4()}"
    request_id = f"e103-overlap-{uuid4()}"
    fixture_root = ROOT / "tests" / "ingestion" / "fixtures" / "native_chatgpt"
    raw_a = json.loads((fixture_root / "export-a" / "conversations.json").read_bytes())[0]
    raw_b = json.loads((fixture_root / "export-b" / "conversations.json").read_bytes())[0]
    raw_a_file = json.dumps([raw_a, raw_b], ensure_ascii=False,
                            separators=(",", ":")).encode("utf-8")
    raw_b_file = json.dumps([raw_b], ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    file_a_sha256 = hashlib.sha256(raw_a_file).hexdigest()
    file_b_sha256 = hashlib.sha256(raw_b_file).hexdigest()
    batch = parse_native_exports(
        [("synthetic-a.json", raw_a_file), ("synthetic-b.json", raw_b_file)],
        export_namespace="eidos-103-synthetic-overlap",
        import_intent="eidos-103-file-delete-regression",
    )
    items = _items(batch)
    assert [item.disposition for item in items] == ["accepted", "accepted", "duplicate"]
    assert items[0].source_sha256 == file_a_sha256
    assert items[1].source_sha256 == file_a_sha256
    assert items[2].source_sha256 == file_b_sha256

    try:
        repo.prepare_native_request(tenant_id, request_id, items)
        assert repo.process_native_request(tenant_id, request_id, items).status == "completed"
        selected_before = repo.set_active_import_selection(
            tenant_id, [(request_id, 0), (request_id, 1), (request_id, 2)],
        )
        preview = repo.preview_file_deletion(tenant_id, source_sha256=file_a_sha256)
        assert preview is not None
        assert preview.file_count == 1
        assert preview.request_item_count == 2
        assert preview.import_count == 2
        assert preview.retained_import_count == 1
        assert preview.quarantine_count == 0
        assert preview.active_item_count == 2
        assert preview.job_count == 1
        assert preview.pending_outbox_count == 1
        assert repo.preview_file_deletion(
            f"{tenant_id}-foreign", source_sha256=file_a_sha256,
        ) is None
        assert not repo.confirm_file_deletion(
            f"{tenant_id}-foreign", source_sha256=file_a_sha256,
            expected_generation=preview.confirmation_generation,
        )
        assert ExternalDeletionLedger(ledger_path).generation(f"{tenant_id}-foreign") == 0
        stale_generation = preview.confirmation_generation
        repo.set_active_import_selection(tenant_id, [(request_id, 2)])
        assert not repo.confirm_file_deletion(
            tenant_id, source_sha256=file_a_sha256, expected_generation=stale_generation,
        )
        assert ExternalDeletionLedger(ledger_path).generation(tenant_id) == 0
        assert repo.get_request_import(tenant_id, request_id, 0) is not None
        assert repo.get_request_import(tenant_id, request_id, 2) is not None
        repo.set_active_import_selection(
            tenant_id, [(request_id, 0), (request_id, 1), (request_id, 2)],
        )
        preview = repo.preview_file_deletion(tenant_id, source_sha256=file_a_sha256)
        assert preview is not None
        # The first file is deleted; B's alias from the other file remains.
        assert repo.confirm_file_deletion(
            tenant_id, source_sha256=file_a_sha256,
            expected_generation=preview.confirmation_generation,
        )
        selected_after = repo.get_active_import_selection(tenant_id)
        assert selected_after is not None
        assert selected_after.generation > selected_before.generation
        assert [(request, order) for request, order, _import_id in selected_after.aliases] == [
            (request_id, 2),
        ]
        assert repo.get_request_import(tenant_id, request_id, 0) is None
        assert repo.get_request_import(tenant_id, request_id, 1) is None
        assert repo.preview_file_deletion(tenant_id, source_sha256=file_a_sha256) is None
        survivor = repo.get_request_import(tenant_id, request_id, 2)
        assert survivor is not None and survivor["import"]["conversation_id"] == raw_b["id"]
        pending_events = repo.pending_import_events(tenant_id)
        assert len(pending_events) == 1
        assert [item["item_order"] for item in pending_events[0]["result_ids"]] == [2]

        stale_replay = repo.process_native_request(tenant_id, request_id, items)
        assert stale_replay.replayed
        assert repo.get_request_import(tenant_id, request_id, 0) is None
        assert repo.get_request_import(tenant_id, request_id, 1) is None
        assert repo.get_request_import(tenant_id, request_id, 2) is not None
        assert not repo.is_restore_allowed(
            tenant_id, archive_digests=[file_a_sha256, file_b_sha256], backup_generation=0,
        )
        # Even an incomplete caller list cannot make a pre-delete backup current.
        assert not repo.is_restore_allowed(
            tenant_id, archive_digests=[file_b_sha256], backup_generation=0,
        )
        assert repo.is_restore_allowed(
            tenant_id, archive_digests=[file_b_sha256], backup_generation=1,
        )
        assert not repo.is_restore_allowed(
            tenant_id, archive_digests=[file_a_sha256], backup_generation=0,
        )
        # A fresh repository/ledger reader still enforces the external fence.
        assert not ExternalDeletionLedger(ledger_path).is_archive_restore_allowed(
            tenant_id, archive_digests=[file_a_sha256, file_b_sha256], backup_generation=0,
        )
        stale_request_id = f"e103-stale-file-{uuid4()}"
        with pytest.raises(IntegrityError, match="source is revoked"):
            repo.prepare_native_request(
                tenant_id, stale_request_id, items[:2],
            )
        assert repo.get_request(tenant_id, stale_request_id) is None
        assert repo.delete_file(f"{tenant_id}-foreign", source_sha256=file_a_sha256) is False
        assert repo.is_restore_allowed(
            f"{tenant_id}-foreign", archive_digests=[file_a_sha256], backup_generation=0,
        )
        # If external state is lost, even an archive omitting A is denied.
        ledger_path.unlink()
        assert not repo.is_restore_allowed(
            tenant_id, archive_digests=[file_b_sha256], backup_generation=1,
        )
    finally:
        with engine.begin() as connection:
            connection.execute(text("SELECT set_config('eidos.tenant_id',:tenant,true)"),
                               {"tenant": tenant_id})
            connection.execute(text(
                "DELETE FROM eidos_active_import_selection_refs WHERE tenant_id=:tenant"
            ), {"tenant": tenant_id})
            connection.execute(text(
                "DELETE FROM eidos_active_import_selections WHERE tenant_id=:tenant"
            ), {"tenant": tenant_id})
            connection.execute(text(
                "DELETE FROM eidos_import_jobs WHERE tenant_id=:tenant"
            ), {"tenant": tenant_id})
            connection.execute(text(
                "DELETE FROM eidos_import_outbox WHERE tenant_id=:tenant"
            ), {"tenant": tenant_id})
            connection.execute(text(
                "DELETE FROM eidos_import_request_items WHERE tenant_id=:tenant"
            ), {"tenant": tenant_id})
            connection.execute(text(
                "DELETE FROM eidos_import_requests WHERE tenant_id=:tenant"
            ), {"tenant": tenant_id})
            connection.execute(text(
                "DELETE FROM eidos_parser_quarantine_records WHERE tenant_id=:tenant"
            ), {"tenant": tenant_id})
            connection.execute(text(
                "DELETE FROM eidos_imports WHERE tenant_id=:tenant"
            ), {"tenant": tenant_id})
            connection.execute(text(
                "DELETE FROM eidos_source_identity_fences WHERE tenant_id=:tenant"
            ), {"tenant": tenant_id})
            if connection.execute(text(
                "SELECT to_regclass('public.eidos_deletion_ledger') IS NOT NULL"
            )).scalar_one():
                connection.execute(text(
                    "DELETE FROM eidos_deletion_ledger WHERE tenant_id=:tenant"
                ), {"tenant": tenant_id})


@pytest.mark.parametrize("scope", ["file", "all_data"])
def test_concurrent_selection_change_invalidates_confirmation_before_tombstone(
    scope, repo, engine, tmp_path, monkeypatch,
) -> None:
    ledger_path = _initialize_external_ledger(tmp_path, monkeypatch)
    tenant_id = f"e103-confirm-race-{uuid4()}"
    request_id = f"e103-confirm-race-request-{uuid4()}"
    fixture_root = ROOT / "tests" / "ingestion" / "fixtures" / "native_chatgpt"
    raw_a = json.loads((fixture_root / "export-a" / "conversations.json").read_bytes())[0]
    raw_b = json.loads((fixture_root / "export-b" / "conversations.json").read_bytes())[0]
    archive_bytes = json.dumps([raw_a, raw_b], ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    source_sha256 = hashlib.sha256(archive_bytes).hexdigest()
    batch = parse_native_exports(
        [("synthetic-race.json", archive_bytes)],
        export_namespace="eidos-103-confirm-race",
        import_intent="eidos-103-selection-race-regression",
    )
    items = _items(batch)
    assert len(items) == 2
    application_name = f"e103-confirm-race-{uuid4().hex}"
    race_engine = create_engine(
        _effective_e103_database_url(),
        pool_pre_ping=True,
        connect_args={"application_name": application_name},
    )
    race_repo = PostgresRepository(race_engine)
    try:
        repo.prepare_native_request(tenant_id, request_id, items)
        assert repo.process_native_request(tenant_id, request_id, items).status == "completed"
        repo.set_active_import_selection(tenant_id, [(request_id, 0), (request_id, 1)])
        preview = (
            repo.preview_file_deletion(tenant_id, source_sha256=source_sha256)
            if scope == "file"
            else repo.preview_all_data_deletion(tenant_id)
        )
        assert preview is not None and preview.active_item_count == 2

        with engine.connect() as selection_writer:
            selection_tx = selection_writer.begin()
            # Empty selection changes generation without taking either import identity lock.
            repo.set_active_import_selection(tenant_id, [], _connection=selection_writer)
            started = Event()

            def confirm_stale_preview() -> bool:
                started.set()
                if scope == "file":
                    return race_repo.confirm_file_deletion(
                        tenant_id,
                        source_sha256=source_sha256,
                        expected_generation=preview.confirmation_generation,
                    )
                return race_repo.confirm_all_data_deletion(
                    tenant_id, expected_generation=preview.confirmation_generation,
                )

            with ThreadPoolExecutor(max_workers=1) as executor:
                future = executor.submit(confirm_stale_preview)
                try:
                    assert started.wait(timeout=5)
                    deadline = monotonic() + 5
                    blocked_on_lock = False
                    while monotonic() < deadline and not future.done():
                        with engine.connect() as observer:
                            wait_event = observer.execute(text(
                                "SELECT wait_event_type FROM pg_stat_activity "
                                "WHERE application_name=:app AND state='active' ORDER BY pid DESC LIMIT 1"
                            ), {"app": application_name}).scalar_one_or_none()
                        if wait_event == "Lock":
                            blocked_on_lock = True
                            break
                        sleep(0.01)
                    assert blocked_on_lock, "confirmation did not wait on the locked selection generation"
                    assert ExternalDeletionLedger(ledger_path).generation(tenant_id) == 0
                finally:
                    selection_tx.commit()
                assert not future.result(timeout=5)
        assert ExternalDeletionLedger(ledger_path).generation(tenant_id) == 0
        assert repo.get_request_import(tenant_id, request_id, 0) is not None
        assert repo.get_request_import(tenant_id, request_id, 1) is not None
    finally:
        race_engine.dispose()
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


def test_all_data_delete_is_tenant_scoped_and_irreversible(repo, engine, tmp_path, monkeypatch) -> None:
    _initialize_external_ledger(tmp_path, monkeypatch)
    tenant_id = f"e103-all-delete-{uuid4()}"
    request_id = f"e103-all-data-{uuid4()}"
    fixture_root = ROOT / "tests" / "ingestion" / "fixtures" / "native_chatgpt"
    raw = json.loads((fixture_root / "export-a" / "conversations.json").read_bytes())[0]
    raw_file = json.dumps([raw], ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    digest = hashlib.sha256(raw_file).hexdigest()
    batch = parse_native_exports(
        [("synthetic-all.json", raw_file)],
        export_namespace="eidos-103-synthetic-all-data",
        import_intent="eidos-103-all-data-delete-regression",
    )
    items = _items(batch)

    try:
        repo.prepare_native_request(tenant_id, request_id, items)
        assert repo.process_native_request(tenant_id, request_id, items).status == "completed"
        repo.set_active_import_selection(tenant_id, [(request_id, 0)])
        preview = repo.preview_all_data_deletion(tenant_id)
        assert preview.file_count == 1
        assert preview.request_count == 1
        assert preview.request_item_count == 1
        assert preview.import_count == 1
        assert preview.retained_import_count == 0
        assert preview.active_item_count == 1
        assert preview.job_count == 1
        assert preview.pending_outbox_count == 1
        foreign_preview = repo.preview_all_data_deletion(f"{tenant_id}-foreign")
        assert foreign_preview.file_count == 0
        assert foreign_preview.request_count == 0
        assert foreign_preview.request_item_count == 0
        assert not repo.confirm_all_data_deletion(
            f"{tenant_id}-foreign", expected_generation=preview.confirmation_generation,
        )
        assert ExternalDeletionLedger.from_environment().generation(f"{tenant_id}-foreign") == 0
        repo.set_active_import_selection(tenant_id, [])
        assert not repo.confirm_all_data_deletion(
            tenant_id, expected_generation=preview.confirmation_generation,
        )
        assert ExternalDeletionLedger.from_environment().generation(tenant_id) == 0
        assert repo.get_request_import(tenant_id, request_id, 0) is not None
        preview = repo.preview_all_data_deletion(tenant_id)
        assert preview.active_item_count == 0
        assert repo.confirm_all_data_deletion(
            tenant_id, expected_generation=preview.confirmation_generation,
        )
        assert not repo.delete_all_data(tenant_id)
        assert repo.get_request_import(tenant_id, request_id, 0) is None
        assert repo.pending_import_events(tenant_id) == []
        assert not repo.is_restore_allowed(tenant_id, archive_digests=[digest], backup_generation=0)
        assert repo.is_restore_allowed(
            f"{tenant_id}-foreign", archive_digests=[digest], backup_generation=0,
        )
        with pytest.raises(ValueError, match="terminal or tombstoned"):
            repo.process_native_request(tenant_id, request_id, items)
        with pytest.raises(IntegrityError, match="source is revoked"):
            repo.prepare_native_request(tenant_id, f"e103-all-replay-{uuid4()}", items)
    finally:
        with engine.begin() as connection:
            connection.execute(text("SELECT set_config('eidos.tenant_id',:tenant,true)"),
                               {"tenant": tenant_id})
            connection.execute(text(
                "DELETE FROM eidos_active_import_selection_refs WHERE tenant_id=:tenant"
            ), {"tenant": tenant_id})
            connection.execute(text(
                "DELETE FROM eidos_active_import_selections WHERE tenant_id=:tenant"
            ), {"tenant": tenant_id})
            connection.execute(text(
                "DELETE FROM eidos_import_jobs WHERE tenant_id=:tenant"
            ), {"tenant": tenant_id})
            connection.execute(text(
                "DELETE FROM eidos_import_outbox WHERE tenant_id=:tenant"
            ), {"tenant": tenant_id})
            connection.execute(text(
                "DELETE FROM eidos_import_request_items WHERE tenant_id=:tenant"
            ), {"tenant": tenant_id})
            connection.execute(text(
                "DELETE FROM eidos_import_requests WHERE tenant_id=:tenant"
            ), {"tenant": tenant_id})
            connection.execute(text(
                "DELETE FROM eidos_parser_quarantine_records WHERE tenant_id=:tenant"
            ), {"tenant": tenant_id})
            connection.execute(text(
                "DELETE FROM eidos_imports WHERE tenant_id=:tenant"
            ), {"tenant": tenant_id})
            connection.execute(text(
                "DELETE FROM eidos_source_identity_fences WHERE tenant_id=:tenant"
            ), {"tenant": tenant_id})
            connection.execute(text(
                "DELETE FROM eidos_deletion_ledger WHERE tenant_id=:tenant"
            ), {"tenant": tenant_id})
