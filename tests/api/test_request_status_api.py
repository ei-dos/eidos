from __future__ import annotations

import importlib
import json
import os
from pathlib import Path
import secrets
import socket
import sys
from threading import Thread
import time
from urllib.error import HTTPError
from urllib.request import Request, urlopen
from uuid import uuid4

import pytest
import uvicorn
from sqlalchemy import create_engine, text

from eidos.storage import NativeRequestItem, PostgresRepository
from eidos.ingestion import parse_native_exports


ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests/environment"))
from db_guard import read_env_file, validate_config  # noqa: E402

TENANT_A = "request-status-api-a"
TENANT_B = "request-status-api-b"
TENANTS = {TENANT_A, TENANT_B}


@pytest.fixture(scope="session")
def database_url() -> str:
    values = read_env_file(ROOT / ".env")
    validate_config(values)
    url = os.environ.get("DATABASE_URL", values["EIDOS_DATABASE_URL"])
    validate_config({**values, "EIDOS_DATABASE_URL": url})
    return url


@pytest.fixture(scope="session")
def engine(database_url: str):
    created = create_engine(database_url, pool_pre_ping=True)
    yield created
    created.dispose()


@pytest.fixture(scope="session")
def api_server(database_url: str):
    token_a, token_b = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
    old_values = {key: os.environ.get(key) for key in ("EIDOS_DATABASE_URL", "EIDOS_API_PRINCIPALS_JSON")}
    os.environ["EIDOS_DATABASE_URL"] = database_url
    os.environ["EIDOS_API_PRINCIPALS_JSON"] = json.dumps(
        {token_a: TENANT_A, token_b: TENANT_B}, separators=(",", ":")
    )
    module = importlib.reload(importlib.import_module("eidos.api.app"))
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(module.app, host="127.0.0.1", port=port, log_level="warning"))
    thread = Thread(target=server.run, name="eidos-request-status-api-test", daemon=True)
    thread.start()
    try:
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline and not server.started:
            if not thread.is_alive():
                raise RuntimeError("Loopback Uvicorn exited before startup")
            time.sleep(0.02)
        if not server.started:
            raise RuntimeError("Loopback Uvicorn did not start")
        yield {"base_url": f"http://127.0.0.1:{port}", "token_a": token_a, "token_b": token_b}
    finally:
        server.should_exit = True
        thread.join(timeout=5)
        for key, value in old_values.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        if thread.is_alive():
            raise RuntimeError("Loopback Uvicorn did not stop")


@pytest.fixture
def repo(engine):
    repository = PostgresRepository(engine)
    yield repository
    for tenant in TENANTS:
        with engine.begin() as connection:
            connection.execute(text("SELECT set_config('eidos.tenant_id',:tenant,true)"), {"tenant": tenant})
            connection.execute(text("DELETE FROM eidos_active_import_selection_refs WHERE tenant_id=:tenant"), {"tenant": tenant})
            connection.execute(text("DELETE FROM eidos_active_import_selections WHERE tenant_id=:tenant"), {"tenant": tenant})
            connection.execute(text("DELETE FROM eidos_import_request_items WHERE tenant_id=:tenant"), {"tenant": tenant})
            connection.execute(text("DELETE FROM eidos_import_requests WHERE tenant_id=:tenant"), {"tenant": tenant})
            connection.execute(text("DELETE FROM eidos_parser_quarantine_records WHERE tenant_id=:tenant"), {"tenant": tenant})
            connection.execute(text("DELETE FROM eidos_imports WHERE tenant_id=:tenant"), {"tenant": tenant})
            connection.execute(text("DELETE FROM eidos_source_identity_fences WHERE tenant_id=:tenant"), {"tenant": tenant})


def _payload() -> bytes:
    return (ROOT / "tests/fixtures/m1_synthetic.json").read_bytes()


def _get(server, request_id: str, item_order: int, token: str | None):
    request = Request(
        f"{server['base_url']}/v1/requests/{request_id}/items/{item_order}/status"
    )
    if token is not None:
        request.add_header("Authorization", f"Bearer {token}")
    try:
        response = urlopen(request, timeout=5)
    except HTTPError as error:
        response = error
    return response.status, {key.lower(): value for key, value in response.headers.items()}, json.loads(response.read())


def _delete_item(server, request_id: str, item_order: int, token: str | None):
    request = Request(
        f"{server['base_url']}/v1/requests/{request_id}/items/{item_order}", method="DELETE"
    )
    if token is not None:
        request.add_header("Authorization", f"Bearer {token}")
    try:
        response = urlopen(request, timeout=5)
    except HTTPError as error:
        response = error
    return response.status, {key.lower(): value for key, value in response.headers.items()}


def test_native_delete_revokes_overlapping_conversation_aliases_and_fences_replay(
    api_server, repo: PostgresRepository,
) -> None:
    fixture_root = ROOT / "tests/ingestion/fixtures/native_chatgpt"
    conversation_a = json.loads((fixture_root / "export-a/conversations.json").read_bytes())[0]
    conversation_b = json.loads((fixture_root / "export-b/conversations.json").read_bytes())[0]
    conversation_c = json.loads(json.dumps(conversation_b))
    conversation_c["id"] = f"conv-synthetic-c-{uuid4()}"
    export_one = json.dumps([conversation_a, conversation_b], ensure_ascii=False,
                            separators=(",", ":")).encode("utf-8")
    export_two = json.dumps([conversation_a, conversation_c], ensure_ascii=False,
                            separators=(",", ":")).encode("utf-8")
    namespace = f"synthetic-e68-api-{uuid4()}"
    intent = "e68-api-native-delete"
    batch_one = parse_native_exports(
        [("portfolio-one/conversations.json", export_one)],
        export_namespace=namespace, import_intent=intent,
    )
    batch_two = parse_native_exports(
        [("portfolio-two/conversations.json", export_two)],
        export_namespace=namespace, import_intent=intent,
    )
    a_source = batch_one.conversations[0].provenance.source_id
    assert a_source == batch_two.conversations[0].provenance.source_id
    assert batch_one.conversations[0].provenance.source_sha256_utf8 != batch_two.conversations[0].provenance.source_sha256_utf8
    assert [(item.source_message_id, item.content_parts, item.role, item.source_time_utc)
            for item in batch_one.conversations[0].messages] == [
        (item.source_message_id, item.content_parts, item.role, item.source_time_utc)
        for item in batch_two.conversations[0].messages
    ]

    request_one, request_two = f"e68-overlap-one-{uuid4()}", f"e68-overlap-two-{uuid4()}"
    repo.prepare_native_request(TENANT_A, request_one, batch_one.conversations)
    repo.prepare_native_request(TENANT_A, request_two, batch_two.conversations)
    assert repo.process_native_request(TENANT_A, request_one, batch_one.conversations).status == "completed"
    assert repo.process_native_request(TENANT_A, request_two, batch_two.conversations).status == "completed"

    assert _get(api_server, request_one, 0, api_server["token_a"])[0] == 200
    assert _get(api_server, request_two, 0, api_server["token_a"])[0] == 200
    foreign, headers = _delete_item(api_server, request_one, 0, api_server["token_b"])
    assert foreign == 404 and headers["cache-control"] == "no-store"
    assert _get(api_server, request_one, 0, api_server["token_a"])[0] == 200

    deleted, headers = _delete_item(api_server, request_one, 0, api_server["token_a"])
    assert deleted == 204 and headers["cache-control"] == "no-store"
    assert _get(api_server, request_one, 0, api_server["token_a"])[0] == 404
    assert _get(api_server, request_two, 0, api_server["token_a"])[0] == 404
    assert _get(api_server, request_one, 1, api_server["token_a"])[0] == 200
    assert _get(api_server, request_two, 1, api_server["token_a"])[0] == 200

    replay_one = repo.process_native_request(TENANT_A, request_one, batch_one.conversations)
    replay_two = repo.process_native_request(TENANT_A, request_two, batch_two.conversations)
    assert replay_one.replayed and replay_two.replayed
    events = {event["request_id"]: event for event in repo.pending_import_events(TENANT_A)}
    assert {item["item_order"] for item in events[request_one]["result_ids"]} == {1}
    assert {item["item_order"] for item in events[request_two]["result_ids"]} == {1}
    assert repo.get_request_import(TENANT_A, request_one, 0) is None
    assert repo.get_request_import(TENANT_A, request_two, 0) is None
    assert repo.get_request_import(TENANT_A, request_one, 1) is not None
    assert repo.get_request_import(TENANT_A, request_two, 1) is not None


def test_native_duplicate_alias_status_is_serialized(api_server, repo: PostgresRepository) -> None:
    fixture_root = ROOT / "tests/ingestion/fixtures/native_chatgpt"
    conversation_a = json.loads((fixture_root / "export-a/conversations.json").read_bytes())[0]
    conversation_b = json.loads((fixture_root / "export-b/conversations.json").read_bytes())[0]
    export_one = json.dumps([conversation_a], ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    export_two = json.dumps([conversation_a], ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    namespace = f"synthetic-e68-duplicate-{uuid4()}"
    first = parse_native_exports(
        [("portfolio-one/conversations.json", export_one)],
        export_namespace=namespace, import_intent="e68-duplicate-status",
    ).conversations[0]
    duplicate = parse_native_exports(
        [("portfolio-two/conversations.json", export_two)],
        export_namespace=namespace, import_intent="e68-duplicate-status",
    ).conversations[0]

    def native_item(order, disposition, conversation):
        provenance = conversation.provenance
        return NativeRequestItem(
            item_order=order, disposition=disposition, source_id=provenance.source_id,
            source_revision=provenance.source_revision, source_sha256=provenance.source_sha256_utf8,
            source_locator=provenance.source_locator, import_intent=provenance.import_intent,
            parser_version=provenance.parser_version, contract_version=provenance.contract_version,
            conversation=conversation,
        )

    request_id = f"e68-duplicate-status-{uuid4()}"
    items = [native_item(0, "accepted", first), native_item(1, "duplicate", duplicate)]
    repo.prepare_native_request(TENANT_A, request_id, items)
    result = repo.process_native_request(TENANT_A, request_id, items)
    assert result.status == "completed"

    status, headers, body = _get(api_server, request_id, 1, api_server["token_a"])
    assert status == 200 and headers["cache-control"] == "no-store"
    assert body["item_outcome"] == "duplicate"


def test_legacy_source_with_native_prefix_keeps_item_delete_semantics(
    api_server, repo: PostgresRepository, engine,
) -> None:
    request_id = f"e68-legacy-native-prefix-{uuid4()}"
    repo.prepare_request(TENANT_A, request_id, [_payload()])
    result = repo.process_request(TENANT_A, request_id, [_payload()])
    assert result.status == "completed"
    imported = repo.get_request_import(TENANT_A, request_id, 0)
    assert imported is not None
    legacy_source_id = f"chatgpt-native:legacy-{uuid4()}"
    with engine.begin() as connection:
        connection.execute(text("SELECT set_config('eidos.tenant_id',:tenant,true)"), {"tenant": TENANT_A})
        connection.execute(text(
            "UPDATE eidos_import_request_items SET source_id=:source "
            "WHERE tenant_id=:tenant AND request_id=:request AND item_order=0"
        ), {"source": legacy_source_id, "tenant": TENANT_A, "request": request_id})
        connection.execute(text(
            "UPDATE eidos_imports SET source_id=:source WHERE tenant_id=:tenant AND import_id=:import_id"
        ), {"source": legacy_source_id, "tenant": TENANT_A,
            "import_id": imported["import"]["import_id"]})

    status, _, body = _get(api_server, request_id, 0, api_server["token_a"])
    assert status == 200 and body["item_outcome"] == "accepted"
    deleted, headers = _delete_item(api_server, request_id, 0, api_server["token_a"])
    assert deleted == 204 and headers["cache-control"] == "no-store"
    assert _get(api_server, request_id, 0, api_server["token_a"])[0] == 404


def test_real_loopback_status_auth_selection_deletion_and_privacy(api_server, repo: PostgresRepository, engine) -> None:
    request_id, request_b, payload = f"api-status-a-{uuid4()}", f"api-status-b-{uuid4()}", _payload()
    repo.prepare_request(TENANT_A, request_id, [payload])

    status, headers, body = _get(api_server, request_id, 0, api_server["token_a"])
    assert status == 200 and headers["cache-control"] == "no-store"
    assert body["request_phase"] == "received"
    assert body["job_phase"] == "not_started"
    assert body["item_outcome"] == "pending"
    assert body["selected"] is False
    assert body["import_id"] is None
    assert set(body) == {
        "request_id", "item_order", "request_phase", "job_phase", "item_outcome", "reason_code",
        "selected", "selection_generation", "import_id", "contract_version", "parser_version",
    }

    assert repo.process_request(TENANT_A, request_id, [payload]).status == "completed"
    repo.prepare_request(TENANT_A, request_b, [payload], import_intents=["status-b"])
    assert repo.process_request(
        TENANT_A, request_b, [payload], import_intents=["status-b"]
    ).status == "completed"
    status, headers, body = _get(api_server, request_id, 0, api_server["token_a"])
    assert status == 200 and headers["cache-control"] == "no-store"
    assert body["request_phase"] == body["job_phase"] == "completed"
    assert body["item_outcome"] == "accepted" and not body["selected"]
    assert body["import_id"] is None and body["contract_version"] is None

    selection = repo.set_active_import_selection(TENANT_A, [(request_id, 0), (request_b, 0)])
    status, headers, body = _get(api_server, request_id, 0, api_server["token_a"])
    assert status == 200 and headers["cache-control"] == "no-store"
    assert body["selected"] is True and body["selection_generation"] == selection.generation
    imported = repo.get_request_import(TENANT_A, request_id, 0)
    assert imported is not None
    assert body["import_id"] == str(imported["import"]["import_id"])
    assert body["contract_version"] == imported["import"]["contract_version"]
    assert body["parser_version"] == imported["import"]["parser_version"]
    assert not ({"path", "filename", "payload", "messages", "evidence", "lease_token", "outbox"} & set(body))

    status, _, selected_b = _get(api_server, request_b, 0, api_server["token_a"])
    assert status == 200 and selected_b["selected"]
    assert selected_b["selection_generation"] == selection.generation

    revoked = repo.set_active_import_selection(TENANT_A, [(request_b, 0)])
    status, _, body = _get(api_server, request_id, 0, api_server["token_a"])
    assert status == 200 and not body["selected"]
    assert body["selection_generation"] == revoked.generation
    assert body["import_id"] is None and body["contract_version"] is None
    status, _, retained_b = _get(api_server, request_b, 0, api_server["token_a"])
    assert status == 200 and retained_b["selected"]
    assert retained_b["selection_generation"] == revoked.generation

    empty = repo.set_active_import_selection(TENANT_A, [])
    status, _, retained_b = _get(api_server, request_b, 0, api_server["token_a"])
    assert status == 200 and not retained_b["selected"] and retained_b["import_id"] is None
    assert retained_b["selection_generation"] == empty.generation

    status, headers, _ = _get(api_server, request_id, 0, api_server["token_b"])
    assert status == 404 and headers["cache-control"] == "no-store"
    status, headers, _ = _get(api_server, request_id, 0, None)
    assert status == 401 and headers["cache-control"] == "no-store"
    status, headers, _ = _get(api_server, f"missing-{uuid4()}", 0, api_server["token_a"])
    assert status == 404 and headers["cache-control"] == "no-store"

    assert repo.delete_request(TENANT_A, request_id)
    status, headers, _ = _get(api_server, request_id, 0, api_server["token_a"])
    assert status == 404 and headers["cache-control"] == "no-store"


def test_loopback_claim_expiry_and_quarantine_are_sanitized(api_server, repo: PostgresRepository, engine) -> None:
    claimed_id, payload = f"api-claimed-{uuid4()}", _payload()
    repo.prepare_request(TENANT_A, claimed_id, [payload])
    assert repo.claim_import_job(TENANT_A, claimed_id, [payload]).state == "claimed"
    status, headers, body = _get(api_server, claimed_id, 0, api_server["token_a"])
    assert status == 200 and headers["cache-control"] == "no-store"
    assert body["request_phase"] == "received" and body["job_phase"] == "claimed"
    assert "lease_token" not in body and "lease_expires_at" not in body
    with engine.begin() as connection:
        connection.execute(text("SELECT set_config('eidos.tenant_id',:tenant,true)"), {"tenant": TENANT_A})
        connection.execute(text(
            "UPDATE eidos_import_jobs SET lease_expires_at=clock_timestamp()-interval '1 second' "
            "WHERE tenant_id=:tenant AND request_id=:request"
        ), {"tenant": TENANT_A, "request": claimed_id})
    status, _, body = _get(api_server, claimed_id, 0, api_server["token_a"])
    assert status == 200 and body["job_phase"] == "retryable"
    assert repo.cancel_request(TENANT_A, claimed_id)
    status, headers, body = _get(api_server, claimed_id, 0, api_server["token_a"])
    assert status == 200 and headers["cache-control"] == "no-store"
    assert body["request_phase"] == body["job_phase"] == body["item_outcome"] == "cancelled"

    quarantined_id = f"api-quarantine-{uuid4()}"
    repo.prepare_request(TENANT_A, quarantined_id, [b"\xff"])
    assert repo.process_request(TENANT_A, quarantined_id, [b"\xff"]).status == "quarantined"
    status, headers, body = _get(api_server, quarantined_id, 0, api_server["token_a"])
    assert status == 200 and headers["cache-control"] == "no-store"
    assert body["request_phase"] == body["job_phase"] == "quarantined"
    assert body["item_outcome"] == "quarantined"
    assert body["reason_code"] == "parser_quarantine"
    assert body["import_id"] is None
    assert "invalid UTF-8" not in json.dumps(body)
