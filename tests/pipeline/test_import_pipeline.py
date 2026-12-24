from __future__ import annotations

import json
import sys
from hashlib import sha256
from pathlib import Path
from uuid import uuid4

import pytest
from sqlalchemy import create_engine, text

from eidos.application import delete_import_request_item, import_native_exports
from eidos.storage import PostgresRepository

ROOT = Path(__file__).resolve().parents[2]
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
