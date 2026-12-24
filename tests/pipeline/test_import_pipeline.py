from __future__ import annotations

import json
import os
import subprocess
import sys
from hashlib import sha256
from pathlib import Path
from uuid import UUID, uuid4

import pytest
from sqlalchemy import create_engine, text

from eidos.application import delete_import_request_item, import_native_exports
from eidos.storage import PostgresRepository

ROOT = Path(__file__).resolve().parents[2]
FIXTURE = ROOT / "tests/fixtures/m1_synthetic.json"
NATIVE_FIXTURES = ROOT / "tests/ingestion/fixtures/native_chatgpt"
_TEST_TENANTS: set[str] = set()
sys.path.insert(0, str(ROOT / "tests/environment"))
from db_guard import read_env_file, validate_config  # noqa: E402


@pytest.fixture(scope="session")
def database_url() -> str:
    values = read_env_file(ROOT / ".env")
    validate_config(values)
    return values["EIDOS_DATABASE_URL"]


@pytest.fixture(autouse=True)
def clean_pipeline_tenants(database_url: str):
    yield
    engine = create_engine(database_url, pool_pre_ping=True)
    try:
        with engine.begin() as connection:
            for tenant_id in tuple(_TEST_TENANTS):
                connection.execute(text("SELECT set_config('eidos.tenant_id',:tenant,true)"), {"tenant": tenant_id})
                connection.execute(text("DELETE FROM eidos_active_import_selection_refs WHERE tenant_id=:tenant"), {"tenant": tenant_id})
                connection.execute(text("DELETE FROM eidos_active_import_selections WHERE tenant_id=:tenant"), {"tenant": tenant_id})
                connection.execute(text("DELETE FROM eidos_import_request_items WHERE tenant_id=:tenant"), {"tenant": tenant_id})
                connection.execute(text("DELETE FROM eidos_import_requests WHERE tenant_id=:tenant"), {"tenant": tenant_id})
                connection.execute(text("DELETE FROM eidos_parser_quarantine_records WHERE tenant_id=:tenant"), {"tenant": tenant_id})
                connection.execute(text("DELETE FROM eidos_imports WHERE tenant_id=:tenant"), {"tenant": tenant_id})
                connection.execute(text("DELETE FROM eidos_source_identity_fences WHERE tenant_id=:tenant"), {"tenant": tenant_id})
    finally:
        engine.dispose()
        _TEST_TENANTS.clear()


def _run_entrypoint(database_url: str, tenant_id: str, *inputs: Path, action: str = "run",
                    request_id: str | None = None, intents: list[str] | None = None,
                    item_order: int | None = None) -> dict[str, object]:
    _TEST_TENANTS.add(tenant_id)
    if action in {"run", "prepare", "process"}:
        from historical_imports import seed_fixture_documents, serialize_result, serialize_request_result
        engine = create_engine(database_url, pool_pre_ping=True)
        try:
            repository = PostgresRepository(engine)
            payloads = [path.read_bytes() for path in inputs]
            if action == "run":
                return serialize_result(seed_fixture_documents(payloads, tenant_id=tenant_id, repository=repository, import_intents=intents))
            method = repository.prepare_request if action == "prepare" else repository.process_request
            return serialize_request_result(method(tenant_id, request_id, payloads, import_intents=intents))
        finally:
            engine.dispose()
    env = os.environ.copy()
    env["EIDOS_DATABASE_URL"] = database_url
    command = [sys.executable, "-m", "eidos", "--tenant-id", tenant_id, "--action", action]
    if request_id is not None:
        command.extend(("--request-id", request_id))
    for path in inputs:
        command.extend(("--input", str(path)))
    for intent in intents or []:
        command.extend(("--import-intent", intent))
    if item_order is not None:
        command.extend(("--item-order", str(item_order)))
    completed = subprocess.run(
        command,
        cwd=ROOT,
        env=env,
        check=False,
        capture_output=True,
        text=True,
    )
    assert completed.returncode == 0, completed.stderr
    assert completed.stderr == ""
    return json.loads(completed.stdout)


def test_historical_storage_pipeline_persists_fixture_and_replays_deterministically(database_url: str) -> None:
    tenant_id = f"m1-pipeline-{uuid4()}"
    first = _run_entrypoint(database_url, tenant_id, FIXTURE, FIXTURE)
    replay = _run_entrypoint(database_url, tenant_id, FIXTURE)

    first_imports = first["imports"]
    replay_imports = replay["imports"]
    assert len(first_imports) == len(replay_imports) == 1
    assert first_imports[0]["status"] == "accepted"
    assert set(first_imports[0]) == {
        "import_id", "status", "replayed", "quarantine_reason"
    }
    assert first_imports[0]["replayed"] is False
    assert replay_imports[0]["import_id"] == first_imports[0]["import_id"]
    assert replay_imports[0]["replayed"] is True
    assert first["quarantined"] == replay["quarantined"] == []

    engine = create_engine(database_url, pool_pre_ping=True)
    try:
        repository = PostgresRepository(engine)
        stored = repository.get_import(tenant_id, UUID(first_imports[0]["import_id"]))
        assert stored is not None
        assert stored["import"]["source_id"] == "synthetic:canonical-conversation"
        assert stored["import"]["source_sha256"]
        assert len(stored["messages"]) == 5
        assert [row["message_order"] for row in stored["messages"]] == [0, 1, 2, 3, 4]
        assert [row["content_part_id"] for row in stored["messages"]] == [
            "M1-P1", "M2-P1", "M3-P1", "M4-P1", "M5-P1"
        ]
        assert len(stored["evidence"]) == 5
        assert all(row["source_role"] == "user" for row in stored["evidence"])
        fixture_data = json.loads(FIXTURE.read_text(encoding="utf-8"))
        expected_evidence = [
            (
                span["evidence_id"],
                span["source_message_id"],
                span["content_part_id"],
                span["start"],
                span["end"],
                span["text"],
                span["sha256_utf8"],
            )
            for span in fixture_data["evidence_spans"]
        ]
        stored_evidence = [
            (
                row["evidence_id"],
                row["source_message_id"],
                row["content_part_id"],
                row["start_offset"],
                row["end_offset"],
                row["exact_text"],
                row["text_sha256"],
            )
            for row in stored["evidence"]
        ]
        assert stored_evidence == expected_evidence
        known = next(row for row in stored["messages"] if row["source_message_id"] == "M1")
        unknown = next(row for row in stored["messages"] if row["source_message_id"] == "M4")
        assert known["source_time_original"] == "2026-01-01T09:00:00Z"
        assert known["source_time_utc"].isoformat() == "2026-01-01T09:00:00+00:00"
        assert unknown["source_time_state"] == "unknown"
        assert unknown["source_time_original"] is None
        assert unknown["source_time_utc"] is None
    finally:
        engine.dispose()


def test_native_pipeline_request_items_preserve_file_lineage_and_fingerprint(database_url: str) -> None:
    tenant_id = f"native-request-pipeline-{uuid4()}"
    _TEST_TENANTS.add(tenant_id)
    file_a = ("export-a/conversations.json",
              (NATIVE_FIXTURES / "export-a/conversations.json").read_bytes())
    file_b = ("export-b/conversations.json",
              (NATIVE_FIXTURES / "export-b/conversations.json").read_bytes())
    engine = create_engine(database_url, pool_pre_ping=True)
    try:
        repository = PostgresRepository(engine)
        request_a = import_native_exports(
            [file_a], export_namespace="synthetic-e67-request", tenant_id=tenant_id,
            request_id="native-a", repository=repository, import_intent="eidos-67-native-fixture",
        )
        request_ab = import_native_exports(
            [file_a, file_b, ("export-a-replay/conversations.json", file_a[1])],
            export_namespace="synthetic-e67-request", tenant_id=tenant_id,
            request_id="native-a-b", repository=repository, import_intent="eidos-67-native-fixture",
        )
        replay_ab = import_native_exports(
            [file_a, file_b, ("export-a-replay/conversations.json", file_a[1])],
            export_namespace="synthetic-e67-request", tenant_id=tenant_id,
            request_id="native-a-b", repository=repository, import_intent="eidos-67-native-fixture",
        )

        assert request_a.request.status == "completed"
        assert len(request_a.outcomes) == 1
        assert request_ab.request.status == replay_ab.request.status == "completed"
        assert replay_ab.request.replayed
        assert request_ab.request.fingerprint == replay_ab.request.fingerprint
        assert [outcome.item_order for outcome in request_ab.outcomes] == [0, 1, 2]
        assert [outcome.disposition for outcome in request_ab.outcomes] == [
            "accepted", "accepted", "duplicate"
        ]
        assert [outcome.item_outcome for outcome in request_ab.outcomes] == [
            "accepted", "accepted", "duplicate"
        ]
        assert [outcome.source_sha256 for outcome in request_ab.outcomes] == [
            sha256(file_a[1]).hexdigest(), sha256(file_b[1]).hexdigest(),
            sha256(file_a[1]).hexdigest(),
        ]
        assert [outcome.source_locator for outcome in request_ab.outcomes] == [
            "export-a/conversations.json#/0", "export-b/conversations.json#/0",
            "export-a-replay/conversations.json#/0",
        ]
        for item_order, outcome in enumerate(request_ab.outcomes):
            stored = repository.get_request_import(tenant_id, "native-a-b", item_order)
            assert stored is not None
            assert stored["request_provenance"]["source_sha256"] == outcome.source_sha256
            assert stored["request_provenance"]["source_locator"] == outcome.source_locator
            assert stored["import"]["source_id"] == outcome.source_id

        with pytest.raises(ValueError, match="different fingerprint"):
            import_native_exports(
                [file_a, file_b], export_namespace="synthetic-e67-request",
                tenant_id=tenant_id, request_id="native-a", repository=repository,
                import_intent="eidos-67-native-fixture",
            )

        rejected_b = json.loads(file_b[1])
        rejected_b[0]["mapping"]["msg-b-user"]["message"]["content"]["content_type"] = "image"
        rejected_bytes = json.dumps(rejected_b, separators=(",", ":")).encode("utf-8")
        abstained = import_native_exports(
            [file_a, ("rejected-b/conversations.json", rejected_bytes)],
            export_namespace="synthetic-e67-rejected", tenant_id=tenant_id,
            request_id="native-abstention", repository=repository,
            import_intent="eidos-67-native-fixture",
        )
        replay_abstained = import_native_exports(
            [file_a, ("rejected-b/conversations.json", rejected_bytes)],
            export_namespace="synthetic-e67-rejected", tenant_id=tenant_id,
            request_id="native-abstention", repository=repository,
            import_intent="eidos-67-native-fixture",
        )
        assert abstained.request.status == "completed_with_errors"
        assert replay_abstained.request.replayed
        rejected_outcome = abstained.outcomes[1]
        assert rejected_outcome.disposition == "abstained"
        assert rejected_outcome.item_outcome == "quarantined"
        assert rejected_outcome.source_sha256 == sha256(rejected_bytes).hexdigest()
        assert rejected_outcome.source_locator == "rejected-b/conversations.json#/0"
        assert rejected_outcome.reason_code == "native_conversation_unsupported"
        rejected_status = repository.get_request_item_status(tenant_id, "native-abstention", 1)
        assert rejected_status is not None
        assert rejected_status.item_outcome == "quarantined"
        events = [event for event in repository.pending_import_events(tenant_id)
                  if event["request_id"] in {"native-a", "native-a-b", "native-abstention"}]
        assert {event["request_id"] for event in events} == {
            "native-a", "native-a-b", "native-abstention"
        }
        assert len(events) == 3
    finally:
        engine.dispose()


def test_native_application_use_cases_persist_partial_reason_replay_and_delete_only_selected_source(
    database_url: str,
) -> None:
    tenant_id = f"native-application-lifecycle-{uuid4()}"
    _TEST_TENANTS.add(tenant_id)
    native_a = json.loads((NATIVE_FIXTURES / "export-a" / "conversations.json").read_bytes())
    native_a[0]["mapping"]["msg-a-user"]["message"]["content"]["parts"] = [
        "supported synthetic text", {"content_type": "image", "asset_pointer": "do-not-persist"}
    ]
    mixed_a = ("synthetic/mixed-a.json", json.dumps(
        native_a, separators=(",", ":"), ensure_ascii=False
    ).encode("utf-8"))
    native_b = ("synthetic/b.json", (NATIVE_FIXTURES / "export-b" / "conversations.json").read_bytes())
    engine = create_engine(database_url, pool_pre_ping=True)
    try:
        repository = PostgresRepository(engine)
        imported = import_native_exports(
            [mixed_a, native_b], export_namespace="synthetic-e89-request",
            tenant_id=tenant_id, request_id="native-mixed-ab", repository=repository,
            import_intent="eidos-89-native-lifecycle",
        )
        replay = import_native_exports(
            [mixed_a, native_b], export_namespace="synthetic-e89-request",
            tenant_id=tenant_id, request_id="native-mixed-ab", repository=repository,
            import_intent="eidos-89-native-lifecycle",
        )
        assert imported.request.status == "completed"
        assert replay.request.replayed
        assert imported.request.fingerprint == replay.request.fingerprint
        assert imported.outcomes[0].reason_code == "native_content_part_unsupported"
        stored_a = repository.get_request_import(tenant_id, "native-mixed-ab", 0)
        assert stored_a is not None
        unsupported = next(row for row in stored_a["messages"]
                           if row["content_part_id"] == "msg-a-user:part:1")
        assert unsupported["part_type"] == "unsupported"
        assert unsupported["part_data"]["native_unsupported_reason_code"] == "native_content_part_unsupported"
        assert "asset_pointer" not in unsupported["part_data"]
        assert all(row["content_part_id"] != "msg-a-user:part:1" for row in stored_a["evidence"])
        assert len([event for event in repository.pending_import_events(tenant_id)
                    if event["request_id"] == "native-mixed-ab"]) == 1

        selection = repository.set_active_import_selection(
            tenant_id, [("native-mixed-ab", 0), ("native-mixed-ab", 1)]
        )
        assert selection.generation > 0
        assert repository.get_request_item_status(tenant_id, "native-mixed-ab", 0).selected
        assert repository.get_request_item_status(tenant_id, "native-mixed-ab", 1).selected
        assert delete_import_request_item(
            repository, tenant_id=tenant_id, request_id="native-mixed-ab", item_order=0
        )
        assert repository.get_request_item_status(tenant_id, "native-mixed-ab", 0) is None
        remaining = repository.get_request_item_status(tenant_id, "native-mixed-ab", 1)
        assert remaining is not None and remaining.selected
        assert repository.get_request_import(tenant_id, "native-mixed-ab", 1) is not None
    finally:
        engine.dispose()


def test_historical_storage_pipeline_accepts_m2_and_only_persists_valid_evidence(
    database_url: str, tmp_path: Path
) -> None:
    tenant_id = f"m2-pipeline-{uuid4()}"
    document = json.loads(FIXTURE.read_bytes())
    document["contract_version"] = "m2"
    document["source"]["source_id"] = f"synthetic:m2-{uuid4()}"
    document["source"]["revision"] = "m2-1"
    document["evidence_spans"].append({
        "evidence_id": "E-invalid-m2", "source_message_id": "M1", "content_part_id": "M1-P1",
        "start": 0, "end": 8, "text": "음악을 좋아해.", "sha256_utf8": "0" * 64,
    })
    payload = json.dumps(document, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    input_path = tmp_path / "m2-valid-with-invalid-evidence.json"
    input_path.write_bytes(payload)

    result = _run_entrypoint(database_url, tenant_id, input_path)

    assert len(result["imports"]) == 1
    imported = result["imports"][0]
    assert imported["status"] == "accepted"
    assert imported["validation_decision"] == "valid"
    assert imported["contract_version"] == "m2"
    assert imported["parser_version"] == "m2.0"
    assert imported["validation_reason"] is None
    engine = create_engine(database_url, pool_pre_ping=True)
    try:
        stored = PostgresRepository(engine).get_import(tenant_id, UUID(imported["import_id"]))
        assert stored is not None
        assert stored["import"]["contract_version"] == "m2"
        assert stored["import"]["parser_version"] == "m2.0"
        assert stored["import"]["source_sha256"] == sha256(payload).hexdigest()
        assert len(stored["messages"]) == 5
        assert len(stored["evidence"]) == 5
        assert {row["evidence_id"] for row in stored["evidence"]} == {"E1", "E2", "E3", "E4", "E5"}
        assert all(row["source_role"] == "user" for row in stored["evidence"])
        unknown = next(row for row in stored["messages"] if row["source_message_id"] == "M4")
        assert unknown["source_time_state"] == "unknown"
        assert unknown["source_time_original"] is None and unknown["source_time_utc"] is None
        assert any("E-invalid-m2" in str(row) for row in stored["quarantine"])
    finally:
        engine.dispose()


def test_historical_storage_pipeline_quarantines_m2_missing_required_time_field(
    database_url: str, tmp_path: Path
) -> None:
    tenant_id = f"m2-invalid-{uuid4()}"
    document = json.loads(FIXTURE.read_bytes())
    document["contract_version"] = "m2"
    document["source"]["source_id"] = f"synthetic:m2-invalid-{uuid4()}"
    document["source"]["revision"] = "m2-invalid-1"
    del document["messages"][3]["source_time"]
    payload = json.dumps(document, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    input_path = tmp_path / "m2-missing-time.json"
    input_path.write_bytes(payload)

    result = _run_entrypoint(database_url, tenant_id, input_path)

    assert result["imports"] == []
    assert len(result["quarantined"]) == 1
    record = result["quarantined"][0]
    assert record["status"] == "stored" and record["replayed"] is False
    assert record["validation_decision"] == "quarantined"
    assert record["contract_version"] == "m2"
    assert record["parser_version"] == "m2.0"
    assert "messages.3.source_time" in record["validation_reason"]
    engine = create_engine(database_url, pool_pre_ping=True)
    try:
        stored = PostgresRepository(engine).get_parser_quarantine(tenant_id, UUID(record["record_id"]))
        assert stored is not None
        assert stored.source_id == document["source"]["source_id"]
        assert stored.source_revision == "m2-invalid-1"
        assert stored.source_sha256_utf8 == sha256(payload).hexdigest()
        assert "messages.3.source_time" in stored.reason
    finally:
        engine.dispose()


def test_historical_storage_pipeline_persists_identity_conflicts_and_replays_quarantine(
    database_url: str, tmp_path: Path
) -> None:
    tenant_id = f"m1-quarantine-{uuid4()}"
    valid_bytes = FIXTURE.read_bytes()
    invalid_doc = json.loads(valid_bytes)
    invalid_doc["contract_version"] = "unsupported"
    invalid_bytes = json.dumps(invalid_doc, ensure_ascii=False).encode("utf-8")
    valid_path, invalid_path = tmp_path / "valid.json", tmp_path / "invalid.json"
    valid_path.write_bytes(valid_bytes)
    invalid_path.write_bytes(invalid_bytes)

    first = _run_entrypoint(database_url, tenant_id, valid_path, invalid_path)
    replay = _run_entrypoint(database_url, tenant_id, valid_path, invalid_path)
    first_quarantines = first["quarantined"]
    replay_quarantines = replay["quarantined"]
    assert first["imports"] == []
    assert len(first_quarantines) == len(replay_quarantines) == 2
    assert {item["record_id"] for item in first_quarantines} == {
        item["record_id"] for item in replay_quarantines
    }
    assert all(item["status"] == "stored" and not item["replayed"] for item in first_quarantines)
    assert all(item["status"] == "replayed" and item["replayed"] for item in replay_quarantines)

    engine = create_engine(database_url, pool_pre_ping=True)
    try:
        repository = PostgresRepository(engine)
        stored = [
            repository.get_parser_quarantine(tenant_id, UUID(item["record_id"]))
            for item in first_quarantines
        ]
        assert all(item is not None for item in stored)
        assert all(item.source_id == "synthetic:canonical-conversation" for item in stored)
        assert all(item.source_revision == "1" for item in stored)
        assert {item.source_sha256_utf8 for item in stored} == {
            sha256(valid_bytes).hexdigest(), sha256(invalid_bytes).hexdigest()
        }
    finally:
        engine.dispose()


def test_historical_storage_pipeline_preserves_missing_identity_quarantine(database_url: str, tmp_path: Path) -> None:
    tenant_id = f"m1-unknown-quarantine-{uuid4()}"
    invalid_bytes = b"\xff"
    invalid_path = tmp_path / "invalid-utf8.json"
    invalid_path.write_bytes(invalid_bytes)

    first = _run_entrypoint(database_url, tenant_id, invalid_path)
    replay = _run_entrypoint(database_url, tenant_id, invalid_path)
    first_record = first["quarantined"][0]
    replay_record = replay["quarantined"][0]
    assert first["imports"] == []
    assert first_record["status"] == "stored" and first_record["replayed"] is False
    assert replay_record["record_id"] == first_record["record_id"]
    assert replay_record["status"] == "replayed" and replay_record["replayed"] is True

    engine = create_engine(database_url, pool_pre_ping=True)
    try:
        stored = PostgresRepository(engine).get_parser_quarantine(
            tenant_id, UUID(first_record["record_id"])
        )
        assert stored is not None
        assert stored.source_id is None and stored.source_revision is None
        assert stored.source_sha256_utf8 == sha256(invalid_bytes).hexdigest()
        assert "UTF-8 JSON" in stored.reason
    finally:
        engine.dispose()


def test_historical_storage_groups_conflicts_by_intent_in_either_input_order(database_url: str, tmp_path: Path) -> None:
    valid = FIXTURE.read_bytes()
    invalid_doc = json.loads(valid)
    invalid_doc["contract_version"] = "unsupported"
    invalid = json.dumps(invalid_doc, ensure_ascii=False, separators=(",", ":")).encode()
    valid_path, invalid_path = tmp_path / "valid.json", tmp_path / "invalid.json"
    valid_path.write_bytes(valid)
    invalid_path.write_bytes(invalid)
    for paths in ((valid_path, invalid_path), (invalid_path, valid_path)):
        result = _run_entrypoint(database_url, f"pipeline-conflict-{uuid4()}", *paths)
        assert result["imports"] == []
        assert len(result["quarantined"]) == 2


def test_historical_storage_lifecycle_and_request_scoped_evidence(database_url: str, tmp_path: Path) -> None:
    tenant_id, request_id = f"cli-lifecycle-{uuid4()}", f"cli-{uuid4()}"
    input_path = tmp_path / "valid.json"
    input_path.write_bytes(FIXTURE.read_bytes())
    prepared = _run_entrypoint(database_url, tenant_id, input_path, action="prepare", request_id=request_id)
    assert prepared["status"] == "received"
    completed = _run_entrypoint(database_url, tenant_id, input_path, action="process", request_id=request_id)
    assert completed["status"] == "completed"
    replayed = _run_entrypoint(database_url, tenant_id, input_path, action="process", request_id=request_id)
    assert replayed["status"] == "completed" and replayed["replayed"] is True
    engine = create_engine(database_url, pool_pre_ping=True)
    try:
        with engine.begin() as connection:
            connection.execute(text("SELECT set_config('eidos.tenant_id',:tenant,true)"), {"tenant": tenant_id})
            assert connection.execute(text(
                "SELECT count(*) FROM eidos_import_jobs WHERE tenant_id=:tenant AND request_id=:request"
            ), {"tenant": tenant_id, "request": request_id}).scalar_one() == 1
            assert connection.execute(text(
                "SELECT count(*) FROM eidos_import_outbox WHERE tenant_id=:tenant AND request_id=:request"
            ), {"tenant": tenant_id, "request": request_id}).scalar_one() == 1
    finally:
        engine.dispose()
    evidence = _run_entrypoint(database_url, tenant_id, action="read", request_id=request_id, item_order=0)
    assert len(evidence["evidence"]) == 5
    assert all(row["source_role"] == "user" for row in evidence["evidence"])
    deleted = _run_entrypoint(database_url, tenant_id, action="delete", request_id=request_id)
    assert deleted["succeeded"] is True
    stale = _run_entrypoint(database_url, tenant_id, action="read", request_id=request_id, item_order=0)
    assert stale["evidence"] is None


def test_historical_storage_cancellation_is_real_before_commit(database_url: str, tmp_path: Path) -> None:
    tenant_id, request_id = f"cli-cancel-{uuid4()}", f"cancel-{uuid4()}"
    input_path = tmp_path / "valid.json"
    input_path.write_bytes(FIXTURE.read_bytes())
    prepared = _run_entrypoint(database_url, tenant_id, input_path, action="prepare", request_id=request_id)
    assert prepared["status"] == "received"
    cancelled = _run_entrypoint(database_url, tenant_id, action="cancel", request_id=request_id)
    assert cancelled["succeeded"] is True
    with pytest.raises(ValueError):
        _run_entrypoint(database_url, tenant_id, input_path, action="process", request_id=request_id)


def test_historical_storage_request_preserves_same_bytes_under_distinct_intents(database_url: str, tmp_path: Path) -> None:
    tenant_id, request_id = f"cli-intents-{uuid4()}", f"intents-{uuid4()}"
    input_path = tmp_path / "valid.json"
    input_path.write_bytes(FIXTURE.read_bytes())
    _run_entrypoint(database_url, tenant_id, input_path, input_path, action="prepare", request_id=request_id,
                    intents=["intent-a", "intent-b"])
    _run_entrypoint(database_url, tenant_id, input_path, input_path, action="process", request_id=request_id,
                    intents=["intent-a", "intent-b"])
    engine = create_engine(database_url, pool_pre_ping=True)
    try:
        items = PostgresRepository(engine).get_request(tenant_id, request_id)["items"]
        assert items[0]["import_id"] != items[1]["import_id"]
    finally:
        engine.dispose()


def test_historical_storage_quarantined_request_read_exposes_metadata_and_reason_only(
    database_url: str, tmp_path: Path
) -> None:
    tenant_id, request_id = f"cli-quarantine-{uuid4()}", f"quarantine-{uuid4()}"
    invalid_doc = json.loads(FIXTURE.read_bytes())
    invalid_doc["contract_version"] = "unsupported"
    input_path = tmp_path / "invalid.json"
    input_path.write_text(json.dumps(invalid_doc, ensure_ascii=False), encoding="utf-8")
    _run_entrypoint(database_url, tenant_id, input_path, action="prepare", request_id=request_id)
    result = _run_entrypoint(database_url, tenant_id, input_path, action="process", request_id=request_id)
    assert result["status"] == "quarantined"
    summary = _run_entrypoint(database_url, tenant_id, action="read", request_id=request_id)
    assert summary["request"]["status"] == "quarantined"
    assert summary["items"][0]["quarantine_reason"]
    assert "음악을" not in str(summary)
    assert "text_content" not in str(summary)
    evidence = _run_entrypoint(database_url, tenant_id, action="read", request_id=request_id, item_order=0)
    assert evidence["evidence"] is None
