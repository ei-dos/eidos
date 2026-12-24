from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
import importlib
import base64
import hashlib
import json
import os
from pathlib import Path
import secrets
import socket
import sys
from threading import Event, Thread
import time
from urllib.error import HTTPError
from urllib.parse import quote, urlencode
from urllib.request import Request, urlopen
from uuid import uuid4

import pytest
import uvicorn
from sqlalchemy import create_engine, text

from eidos.ingestion import parse_document
from eidos.pdm import observation_from_evidence
from eidos.pdm.crosswalk import (
    CROSSWALK_VERSION,
    MAP_VERSION,
    OBSERVATION_RULE_VERSION,
    project_fixture_crosswalk,
)
from eidos.storage import PostgresRepository


ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests/environment"))
from db_guard import read_env_file, validate_config  # noqa: E402


_TENANT_A = "project-api-tenant-a"
_TENANT_B = "project-api-tenant-b"
_TENANTS = {_TENANT_A, _TENANT_B}


@dataclass(frozen=True, slots=True)
class ProjectApiServer:
    base_url: str
    token_a: str = field(repr=False)
    token_b: str = field(repr=False)
    app: object = field(repr=False)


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
    old_values = {
        name: os.environ.get(name)
        for name in ("EIDOS_DATABASE_URL", "EIDOS_API_PRINCIPALS_JSON",
                     "EIDOS_API_DEMO_SESSION_TOKEN", "EIDOS_API_DEMO_TENANT")
    }
    os.environ["EIDOS_DATABASE_URL"] = database_url
    os.environ["EIDOS_API_PRINCIPALS_JSON"] = json.dumps(
        {token_a: _TENANT_A, token_b: _TENANT_B}, separators=(",", ":")
    )
    os.environ["EIDOS_API_DEMO_SESSION_TOKEN"] = token_a
    os.environ["EIDOS_API_DEMO_TENANT"] = _TENANT_A
    api_module = importlib.reload(importlib.import_module("eidos.api.app"))
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    server = uvicorn.Server(
        uvicorn.Config(api_module.app, host="127.0.0.1", port=port, log_level="warning")
    )
    thread = Thread(target=server.run, name="eidos-project-api-test-server", daemon=True)
    thread.start()
    deadline = time.monotonic() + 10
    try:
        while time.monotonic() < deadline and not server.started:
            if not thread.is_alive():
                raise RuntimeError("Loopback Uvicorn exited before startup")
            time.sleep(0.02)
        if not server.started:
            raise RuntimeError("Loopback Uvicorn did not start")
        yield ProjectApiServer(
            base_url=f"http://127.0.0.1:{port}",
            token_a=token_a,
            token_b=token_b,
            app=api_module.app,
        )
    finally:
        server.should_exit = True
        thread.join(timeout=5)
        for name, value in old_values.items():
            if value is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = value
        if thread.is_alive():
            raise RuntimeError("Loopback Uvicorn did not stop")


@pytest.fixture
def repo(engine):
    repository = PostgresRepository(engine)
    yield repository
    for tenant in _TENANTS:
        with engine.begin() as connection:
            connection.execute(
                text("SELECT set_config('eidos.tenant_id', :tenant, true)"),
                {"tenant": tenant},
            )
            for table in (
                "eidos_moonphase_selection_refs",
                "eidos_moonphase_snapshots",
                "eidos_active_import_selection_refs",
                "eidos_active_import_selections",
                "eidos_import_request_items",
                "eidos_import_requests",
                "eidos_pdm_memberships",
                "eidos_pdm_unassigned",
                "eidos_pdm_import_observation_refs",
                "eidos_pdm_observations",
                "eidos_imports",
                "eidos_source_identity_fences",
            ):
                connection.execute(
                    text(f"DELETE FROM {table} WHERE tenant_id=:tenant"), {"tenant": tenant}
                )


def _seed_stored_pdm(repo: PostgresRepository, tenant_id: str) -> tuple[str, object]:
    payload = (ROOT / "tests/fixtures/m1_synthetic.json").read_bytes()
    request_id = f"project-api-request-{uuid4()}"
    repo.prepare_request(tenant_id, request_id, [payload])
    assert repo.process_request(tenant_id, request_id, [payload]).status == "completed"
    imported = repo.get_request_import(tenant_id, request_id, 0)
    assert imported is not None

    conversation = parse_document(payload)
    messages = {message.source_message_id: message for message in conversation.messages}
    observations = tuple(
        observation
        for span in conversation.evidence_spans
        if (observation := observation_from_evidence(
            messages[span.source_message_id],
            span,
            observation_id=f"pdm-observation:{span.evidence_id}",
            observation_type="direct_user",
            observation_version=OBSERVATION_RULE_VERSION,
            source_id=conversation.provenance.source_id,
            source_revision=conversation.provenance.source_revision,
        )) is not None
    )
    projection = project_fixture_crosswalk(observations)
    import_id = imported["import"]["import_id"]
    repo.persist_pdm_projection(
        tenant_id,
        import_id,
        projection,
        map_version=MAP_VERSION,
        crosswalk_version=CROSSWALK_VERSION,
    )
    return request_id, import_id


def _pdm_rows(engine, tenant_id: str, import_id) -> dict[str, object]:
    with engine.begin() as connection:
        connection.execute(
            text("SELECT set_config('eidos.tenant_id', :tenant, true)"), {"tenant": tenant_id}
        )
        refs = connection.execute(text(
            "SELECT observation_id,observation_row_id,evidence_id,hlm_resolution_id "
            "FROM eidos_pdm_import_observation_refs WHERE tenant_id=:tenant AND import_id=:import_id "
            "ORDER BY observation_id"
        ), {"tenant": tenant_id, "import_id": import_id}).mappings().all()
        memberships = connection.execute(text(
            "SELECT m.observation_row_id,m.slot_id,m.map_version,m.crosswalk_version,m.reason,m.weight "
            "FROM eidos_pdm_memberships m JOIN eidos_pdm_import_observation_refs r "
            "ON r.tenant_id=m.tenant_id AND r.observation_row_id=m.observation_row_id "
            "WHERE r.tenant_id=:tenant AND r.import_id=:import_id "
            "ORDER BY m.observation_row_id,m.map_version,m.crosswalk_version,m.slot_id"
        ), {"tenant": tenant_id, "import_id": import_id}).mappings().all()
        unassigned = connection.execute(text(
            "SELECT u.observation_row_id,u.map_version,u.crosswalk_version,u.reason "
            "FROM eidos_pdm_unassigned u JOIN eidos_pdm_import_observation_refs r "
            "ON r.tenant_id=u.tenant_id AND r.observation_row_id=u.observation_row_id "
            "WHERE r.tenant_id=:tenant AND r.import_id=:import_id "
            "ORDER BY u.observation_row_id,u.map_version,u.crosswalk_version"
        ), {"tenant": tenant_id, "import_id": import_id}).mappings().all()
    return {
        "observation_rows": tuple(tuple(row.values()) for row in refs),
        "observation_count": len(refs),
        "membership_rows": tuple(tuple(row.values()) for row in memberships),
        "membership_count": len(memberships),
        "unassigned_rows": tuple(tuple(row.values()) for row in unassigned),
        "unassigned_count": len(unassigned),
    }


def _post(
    server: ProjectApiServer,
    payload: dict[str, object],
    token: str | None,
) -> tuple[int, dict[str, str], dict[str, object]]:
    request = Request(
        server.base_url + "/v1/snapshots/project",
        data=json.dumps(payload).encode(),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    if token is not None:
        request.add_header("Authorization", f"Bearer {token}")
    try:
        response = urlopen(request, timeout=10)
    except HTTPError as error:
        response = error
    return (
        response.status,
        {key.lower(): value for key, value in response.headers.items()},
        json.loads(response.read()),
    )


def _get(server: ProjectApiServer, path: str, token: str) -> tuple[int, dict[str, str], dict[str, object]]:
    request = Request(server.base_url + path, headers={"Authorization": f"Bearer {token}"})
    try:
        response = urlopen(request, timeout=5)
    except HTTPError as error:
        response = error
    return (
        response.status,
        {key.lower(): value for key, value in response.headers.items()},
        json.loads(response.read()),
    )


def _payload(request_id: str, start: str, end: str, timezone_name: str) -> dict[str, object]:
    return {
        "request_id": request_id,
        "item_order": 0,
        "start_date": start,
        "end_date": end,
        "timezone_name": timezone_name,
    }


def test_project_api_uses_stored_pdm_for_dates_and_replay(
    repo: PostgresRepository, engine, api_server: ProjectApiServer
) -> None:
    request_id, import_id = _seed_stored_pdm(repo, _TENANT_A)
    before = _pdm_rows(engine, _TENANT_A, import_id)

    jan1_payload = _payload(request_id, "2026-01-01", "2026-01-01", "UTC")
    status, headers, first = _post(api_server, jan1_payload, api_server.token_a)
    assert status == 200, first
    assert headers["cache-control"] == "no-store"
    assert first["replayed"] is False
    assert first["stored_snapshot_id"]
    assert first["summary"]["start_utc"] == "2026-01-01T00:00:00Z"
    assert first["summary"]["end_utc"] == "2026-01-02T00:00:00Z"
    jan1_cells = {cell["slot_id"]: cell for cell in first["summary"]["cell_states"]}
    assert set(jan1_cells) == {
        "pdm:slot:fixture:preferences:music",
        "pdm:slot:fixture:goals_aspirations:career:data-engineering",
    }
    assert jan1_cells["pdm:slot:fixture:preferences:music"]["brightness"] == 0.5
    assert "음악을 좋아해." not in json.dumps(first, ensure_ascii=False)
    assert api_server.token_a not in json.dumps(first)

    status, headers, replay = _post(api_server, jan1_payload, api_server.token_a)
    assert status == 200
    assert headers["cache-control"] == "no-store"
    assert replay["replayed"] is True
    assert replay["stored_snapshot_id"] == first["stored_snapshot_id"]
    assert replay["summary"] == first["summary"]

    status, _, jan2 = _post(
        api_server, _payload(request_id, "2026-01-02", "2026-01-02", "UTC"), api_server.token_a
    )
    assert status == 200
    jan2_summary = jan2["summary"]
    jan2_cells = {cell["slot_id"]: cell for cell in jan2_summary["cell_states"]}
    assert set(jan2_cells) == {"pdm:slot:fixture:preferences:music"}
    assert jan2_cells["pdm:slot:fixture:preferences:music"]["frequency"] == 1.0
    assert jan2_cells["pdm:slot:fixture:preferences:music"]["brightness"] == 0.5
    assert jan2_cells["pdm:slot:fixture:preferences:music"]["observation_count"] == 1
    assert jan2_summary["unknown_time_observation_count"] == 1
    assert jan2_summary["unassigned_count"] == 1

    status, _, full_range = _post(
        api_server, _payload(request_id, "2026-01-01", "2026-01-02", "UTC"), api_server.token_a
    )
    assert status == 200
    full_cells = {cell["slot_id"]: cell for cell in full_range["summary"]["cell_states"]}
    assert full_cells["pdm:slot:fixture:preferences:music"]["brightness"] == 0.6667
    assert full_cells["pdm:slot:fixture:preferences:music"]["brightness"] != jan1_cells[
        "pdm:slot:fixture:preferences:music"
    ]["brightness"]

    status, _, seoul = _post(
        api_server, _payload(request_id, "2026-01-01", "2026-01-01", "Asia/Seoul"), api_server.token_a
    )
    assert status == 200
    assert seoul["summary"]["start_utc"] == "2025-12-31T15:00:00Z"
    assert seoul["summary"]["end_utc"] == "2026-01-01T15:00:00Z"

    dst_cases = (
        ("2026-03-08", "America/New_York", "2026-03-08T05:00:00Z", "2026-03-09T04:00:00Z"),
        ("2026-11-01", "America/New_York", "2026-11-01T04:00:00Z", "2026-11-02T05:00:00Z"),
    )
    for day, timezone_name, expected_start, expected_end in dst_cases:
        status, headers, result = _post(
            api_server, _payload(request_id, day, day, timezone_name), api_server.token_a
        )
        assert status == 200
        assert headers["cache-control"] == "no-store"
        assert result["summary"]["start_utc"] == expected_start
        assert result["summary"]["end_utc"] == expected_end

    assert _pdm_rows(engine, _TENANT_A, import_id) == before


def test_project_api_auth_validation_tenant_and_stale_alias(
    repo: PostgresRepository, api_server: ProjectApiServer
) -> None:
    request_id, _ = _seed_stored_pdm(repo, _TENANT_A)
    valid = _payload(request_id, "2026-01-01", "2026-01-01", "UTC")

    status, headers, _ = _post(api_server, valid, None)
    assert status == 401
    assert headers["cache-control"] == "no-store"
    status, headers, _ = _post(api_server, valid, api_server.token_b)
    assert status == 404
    assert headers["cache-control"] == "no-store"

    status, headers, _ = _post(
        api_server,
        _payload(request_id, "2026-02-30", "2026-03-01", "UTC"),
        api_server.token_a,
    )
    assert status == 422
    assert headers["cache-control"] == "no-store"
    for payload in (
        _payload(request_id, "2026-01-02", "2026-01-01", "UTC"),
        _payload(request_id, "2026-01-01", "2026-01-01", "Mars/Olympus"),
    ):
        status, headers, _ = _post(api_server, payload, api_server.token_a)
        assert status == 422
        assert headers["cache-control"] == "no-store"

    status, _, result = _post(api_server, valid, api_server.token_a)
    assert status == 200
    stale_path = "/v1/snapshots/" + result["stored_snapshot_id"] + "?" + urlencode(
        {"request_id": request_id, "item_order": 0}
    )
    assert repo.delete_request(_TENANT_A, request_id)
    status, headers, _ = _post(api_server, valid, api_server.token_a)
    assert status == 404
    assert headers["cache-control"] == "no-store"
    status, headers, _ = _get(api_server, stale_path, api_server.token_a)
    assert status == 404
    assert headers["cache-control"] == "no-store"


def test_project_api_delete_race_does_not_persist_snapshot(
    repo: PostgresRepository,
    engine,
    api_server: ProjectApiServer,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    request_id, import_id = _seed_stored_pdm(repo, _TENANT_A)
    before_pdm = _pdm_rows(engine, _TENANT_A, import_id)
    assert before_pdm["observation_count"] == 5
    with engine.begin() as connection:
        connection.execute(
            text("SELECT set_config('eidos.tenant_id', :tenant, true)"), {"tenant": _TENANT_A}
        )
        before_snapshots = connection.execute(text(
            "SELECT count(*) FROM eidos_moonphase_snapshots WHERE tenant_id=:tenant"
        ), {"tenant": _TENANT_A}).scalar_one()

    projection_read = Event()
    allow_projection_to_continue = Event()
    repository = api_server.app.state.repository
    original_get_projection = repository.get_pdm_projection

    def pause_after_projection(tenant_id, selected_import_id):
        projection = original_get_projection(tenant_id, selected_import_id)
        projection_read.set()
        assert allow_projection_to_continue.wait(timeout=5)
        return projection

    monkeypatch.setattr(repository, "get_pdm_projection", pause_after_projection)
    payload = _payload(request_id, "2026-01-01", "2026-01-02", "UTC")
    with ThreadPoolExecutor(max_workers=1) as workers:
        response_future = workers.submit(_post, api_server, payload, api_server.token_a)
        assert projection_read.wait(timeout=5)
        assert repo.delete_request(_TENANT_A, request_id)
        allow_projection_to_continue.set()
        status, headers, _ = response_future.result(timeout=10)

    assert status == 404
    assert headers["cache-control"] == "no-store"
    with engine.begin() as connection:
        connection.execute(
            text("SELECT set_config('eidos.tenant_id', :tenant, true)"), {"tenant": _TENANT_A}
        )
        after_snapshots = connection.execute(text(
            "SELECT count(*) FROM eidos_moonphase_snapshots WHERE tenant_id=:tenant"
        ), {"tenant": _TENANT_A}).scalar_one()
    assert after_snapshots == before_snapshots


def _e92_authored_control_export() -> tuple[bytes, bytes]:
    """Build PM-approved local-only source bytes and an immutable rights manifest."""
    phrases = (
        "저는 순서를 조절할 수 있어서 이 방식이 좋아요.",
        "저는 음량을 조절할 수 있어서 이 환경이 안 좋아요.",
        "\"저는 음량을 조절할 수 있어서 이 환경이 좋아요.\"",
        "저는 음량을 조절할 수 있어서 이 환경이 좋은 것 같아요.",
    )
    conversations = []
    for index, phrase in enumerate(phrases):
        node_id = f"e92-user-node-{index}"
        conversations.append({
            "id": f"eidos-authored-e92-control-{index}",
            "create_time": 1767657600.0 + index,
            "update_time": 1767657601.0 + index,
            "current_node": node_id,
            "mapping": {
                "root": {"id": "root", "message": None, "parent": None,
                         "children": [node_id]},
                node_id: {
                    "id": node_id, "parent": "root", "children": [],
                    "message": {
                        "id": f"e92-user-message-{index}",
                        "author": {"role": "user"},
                        "create_time": 1767657600.0 + index,
                        "content": {"content_type": "text", "parts": [phrase]},
                    },
                },
            },
        })
    source_bytes = json.dumps(
        conversations, ensure_ascii=False, separators=(",", ":"),
    ).encode("utf-8")
    source_sha256 = hashlib.sha256(source_bytes).hexdigest()
    manifest = {
        "manifest_version": "eidos-native-span-rights-e92-v1",
        "source_owner": "EIDOS",
        "dataset_kind": "authored_synthetic_nonpersonal",
        "scope": "local_tests_only",
        "operations": ["local_read", "transform", "embed", "index", "query", "rebuild", "delete"],
        "sources": [{"path": "e92-control-preference.json", "sha256": source_sha256}],
    }
    manifest_bytes = json.dumps(
        manifest, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
    ).encode("utf-8")
    assert source_sha256 == "76b11d8b7d1c60ff60b754c504e0ad868febcbf0445a606cabe3f92b18cb1279"
    assert hashlib.sha256(manifest_bytes).hexdigest() == (
        "de6580d5e21e5ec4ace365f98a50b46f3b25a5c4db775b3ebeccd8694aefd703"
    )
    return source_bytes, manifest_bytes


def test_selected_native_entry_and_shared_rights_policy_fail_closed_without_database():
    from eidos import application

    _source, manifest = _e92_authored_control_export()
    provenance = {
        "source_sha256": application.E92_SOURCE_SHA256,
        "source_locator": application.E92_SOURCE_FILENAME + "#/0",
    }
    assert application.project_selected_native_control_preference is application.project_selected_native
    assert application.is_authorized_native_source(manifest, provenance)
    assert not application.is_authorized_native_source(None, provenance)
    assert not application.is_authorized_native_source(manifest + b" ", provenance)
    assert not application.is_authorized_native_source(manifest, None)
    assert not application.is_authorized_native_source(
        manifest, {**provenance, "source_sha256": "0" * 64},
    )
    assert not application.is_authorized_native_source(
        manifest, {**provenance, "source_locator": "unapproved.json#/0"},
    )


def _post_json(
    server: ProjectApiServer, path: str, body: dict[str, object], token: str | None,
):
    headers = {"Content-Type": "application/json"}
    if token is not None:
        headers["Authorization"] = f"Bearer {token}"
    request = Request(
        server.base_url + path,
        data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
        headers=headers,
        method="POST",
    )
    try:
        response = urlopen(request, timeout=10)
    except HTTPError as error:
        response = error
    return response.status, {key.lower(): value for key, value in response.headers.items()}, json.loads(response.read())


def _demo_cookie(server: ProjectApiServer) -> str:
    request = Request(
        server.base_url + "/v1/session", data=b"", method="POST",
        headers={"Origin": server.base_url},
    )
    response = urlopen(request, timeout=10)
    assert response.status == 204
    cookie = response.headers.get("Set-Cookie", "").split(";", 1)[0]
    assert cookie.startswith("eidos_demo_session=")
    return cookie


def _demo_json(
    server: ProjectApiServer, path: str, cookie: str,
    *, body: dict[str, object] | None = None, origin: str | None = None,
) -> tuple[int, dict[str, str], dict[str, object]]:
    headers = {"Cookie": cookie, "Accept": "application/json"}
    if body is not None:
        headers["Content-Type"] = "application/json"
        headers["Origin"] = server.base_url if origin is None else origin
    request = Request(
        server.base_url + path,
        data=json.dumps(body).encode() if body is not None else None,
        headers=headers, method="POST" if body is not None else "GET",
    )
    try:
        response = urlopen(request, timeout=10)
    except HTTPError as error:
        response = error
    return response.status, {key.lower(): value for key, value in response.headers.items()}, json.loads(response.read())


@pytest.mark.parametrize(
    "candidate_mode",
    ["structural-stub", "pinned-qwen-pgvector"],
    ids=["structural-stub", "pinned-qwen-pgvector"],
)
def test_e92_native_selected_control_projects_approved_cell_and_abstains(
    repo: PostgresRepository, api_server: ProjectApiServer,
    engine, monkeypatch: pytest.MonkeyPatch, candidate_mode: str,
) -> None:
    """Exercise visible native projection with structural and real candidate modes.

    The structural mode uses a deterministic candidate stub and is not runtime
    evidence. The pinned-qwen-pgvector mode uses the acquired local snapshot and
    the real approved meaning table; it is skipped until that snapshot is set.
    """
    from eidos import application
    from eidos.pdm.approved_bridge import APPROVED_MEANING_ID
    from eidos.pdm.meaning_catalog import load_approved_catalog
    from eidos.storage.meaning_vectors import MeaningVectorSearchHit
    from eidos.hlm.embedding import LocalQwenEmbedding
    from eidos.storage.meaning_vectors import sync_approved_meaning_vectors

    source_bytes, rights_manifest = _e92_authored_control_export()
    monkeypatch.setitem(api_server.app.state._state, "synthetic_rights_manifest", rights_manifest)

    class StructuralQwenStub:
        def embed(self, _text: str) -> tuple[float, ...]:
            return (1.0,) + (0.0,) * 1023

    catalog = load_approved_catalog(ROOT / "docs/ontology/base-meanings")
    if candidate_mode == "structural-stub":
        monkeypatch.setitem(api_server.app.state._state, "qwen_embedder", StructuralQwenStub())
        monkeypatch.setattr(
            application,
            "_search_approved_meanings",
            lambda _repository, _vector: (MeaningVectorSearchHit(APPROVED_MEANING_ID, 0.87),),
        )
    else:
        snapshot = os.environ.get("EIDOS_QWEN_SNAPSHOT")
        if not snapshot:
            pytest.skip("pinned Qwen snapshot has not been configured for this runtime")
        embedder = LocalQwenEmbedding(Path(snapshot))
        sync_approved_meaning_vectors(
            engine, catalog, embedder, meaning_ids=(APPROVED_MEANING_ID,),
        )
        monkeypatch.setitem(api_server.app.state._state, "qwen_embedder", embedder)
    request_id = f"e92-approved-control-{uuid4()}"
    imported, headers, import_body = _post_json(
        api_server,
        "/v1/native/import",
        {
            "request_id": request_id,
            "export_namespace": "eidos-authored-e92-local-v1",
            "import_intent": "eidos-v07-m5-control-preference",
            "files": [{
                "filename": "e92-control-preference.json",
                "content_base64": base64.b64encode(source_bytes).decode("ascii"),
            }],
        },
        api_server.token_a,
    )
    assert imported == 200 and headers["cache-control"] == "no-store", import_body
    assert [item["disposition"] for item in import_body["outcomes"]] == ["accepted"] * 4
    selection = repo.set_active_import_selection(_TENANT_A, [(request_id, 0)])

    visible_project = {
        "conversation_choice": 1,
        "selection_generation": selection.generation,
        "start_date": "2026-01-06",
        "end_date": "2026-01-06",
        "timezone_name": "UTC",
    }
    demo_cookie = _demo_cookie(api_server)
    options_status, _, options = _demo_json(api_server, "/v1/evidence/options", demo_cookie)
    assert options_status == 200
    assert options["selection_generation"] == selection.generation
    assert [item["choice"] for item in options["conversations"]] == [1]
    cross_origin, _, _ = _demo_json(
        api_server, "/v1/snapshots/project", demo_cookie,
        body=visible_project, origin="http://unrelated.invalid",
    )
    assert cross_origin == 403
    other_mutation, _, _ = _demo_json(
        api_server, "/v1/native/import", demo_cookie, body={},
    )
    assert other_mutation == 403
    unauthenticated, unauth_headers, _ = _post_json(
        api_server, "/v1/snapshots/project", visible_project, None,
    )
    foreign, foreign_headers, _ = _post_json(
        api_server, "/v1/snapshots/project", visible_project, api_server.token_b,
    )
    assert unauthenticated == 401 and unauth_headers["cache-control"] == "no-store"
    assert foreign == 404 and foreign_headers["cache-control"] == "no-store"
    status, headers, projected = _demo_json(
        api_server, "/v1/snapshots/project", demo_cookie, body=visible_project,
    )
    assert status == 200 and headers["cache-control"] == "no-store", projected
    cells = {cell["slot_id"]: cell for cell in projected["summary"]["cell_states"]}
    assert APPROVED_MEANING_ID in cells
    assert cells[APPROVED_MEANING_ID]["observation_count"] == 1
    assert cells[APPROVED_MEANING_ID]["brightness"] < 0.99
    assert projected["summary"]["map_version"] == catalog.map_version
    assert projected["summary"]["crosswalk_version"] == "pdm-crosswalk:v0.7-m5-control-preference:v1"
    positive_status = repo.get_request_item_status(_TENANT_A, request_id, 0)
    assert positive_status is not None and positive_status.import_id is not None
    persisted_projection = repo.get_pdm_projection(
        _TENANT_A, positive_status.import_id,
        map_version=catalog.map_version,
        crosswalk_version="pdm-crosswalk:v0.7-m5-control-preference:v1",
    )
    assert persisted_projection is not None and len(persisted_projection.memberships) == 1
    stored_snapshot = repo.get_moonphase_snapshot(
        _TENANT_A, projected["stored_snapshot_id"], request_id, 0,
    )
    assert stored_snapshot is not None and stored_snapshot.cell_states[0].slot_id == APPROVED_MEANING_ID
    current_path = "/v1/moonphase/current?" + urlencode({
        "conversation_choice": 1, "selection_generation": selection.generation,
    })
    current_status, current_headers, current_body = _demo_json(
        api_server, current_path, demo_cookie,
    )
    assert current_status == 200 and current_headers["cache-control"] == "no-store", current_body
    assert current_body["active_cell_count"] == 1
    assert current_body["cell_states"][0]["slot_id"] == APPROVED_MEANING_ID
    cell_status, cell_headers, cell_body = _demo_json(
        api_server,
        "/v1/moonphase/current/cells/" + quote(APPROVED_MEANING_ID, safe="")
        + "?" + urlencode({"conversation_choice": 1, "selection_generation": selection.generation}),
        demo_cookie,
    )
    assert cell_status == 200 and cell_headers["cache-control"] == "no-store", cell_body
    assert cell_body["status"] == "observed"
    assert len(cell_body["evidence"]) == 1
    assert cell_body["evidence"][0]["exact_text"] == "저는 순서를 조절할 수 있어서 이 방식이 좋아요."
    assert cell_body["evidence"][0]["text_sha256"] == hashlib.sha256(
        "저는 순서를 조절할 수 있어서 이 방식이 좋아요.".encode(),
    ).hexdigest()
    assert "evidence_id" not in cell_body["evidence"][0]
    replay_status, replay_headers, replay = _post_json(
        api_server, "/v1/snapshots/project", visible_project, api_server.token_a,
    )
    assert replay_status == 200 and replay_headers["cache-control"] == "no-store"
    assert replay["replayed"] is True
    assert replay["stored_snapshot_id"] == projected["stored_snapshot_id"]
    assert "저는 순서를 조절할 수 있어서 이 방식이 좋아요." not in json.dumps(projected, ensure_ascii=False)
    assert "native-evidence:" not in json.dumps(projected)
    forged, forged_headers, _ = _post_json(
        api_server,
        "/v1/snapshots/project",
        {**visible_project, "request_id": request_id, "item_order": 0},
        api_server.token_a,
    )
    assert forged == 422 and forged_headers["cache-control"] == "no-store"

    for item_order in (1, 2, 3):
        selection = repo.set_active_import_selection(_TENANT_A, [(request_id, item_order)])
        if item_order == 1:
            stale, stale_headers, _ = _post_json(
                api_server, "/v1/snapshots/project", visible_project, api_server.token_a,
            )
            assert stale == 404 and stale_headers["cache-control"] == "no-store"
        abstained, abstain_headers, result = _post_json(
            api_server,
            "/v1/snapshots/project",
            {**visible_project, "selection_generation": selection.generation},
            api_server.token_a,
        )
        assert abstained == 200 and abstain_headers["cache-control"] == "no-store", result
        assert APPROVED_MEANING_ID not in {
            cell["slot_id"] for cell in result["summary"]["cell_states"]
        }
        abstained_status = repo.get_request_item_status(_TENANT_A, request_id, item_order)
        assert abstained_status is not None and abstained_status.import_id is not None
        abstained_projection = repo.get_pdm_projection(
            _TENANT_A, abstained_status.import_id,
            map_version=catalog.map_version,
            crosswalk_version="pdm-crosswalk:v0.7-m5-control-preference:v1",
        )
        assert abstained_projection is not None
        assert abstained_projection.memberships == ()
        assert len(abstained_projection.unassigned) == 1
    monkeypatch.setitem(api_server.app.state._state, "synthetic_rights_manifest", b"altered manifest")
    rights_denied, rights_headers, _ = _post_json(
        api_server,
        "/v1/snapshots/project",
        {**visible_project, "selection_generation": selection.generation},
        api_server.token_a,
    )
    assert rights_denied == 404 and rights_headers["cache-control"] == "no-store"

    delete = Request(
        f"{api_server.base_url}/v1/requests/{request_id}/items/3",
        headers={"Authorization": f"Bearer {api_server.token_a}"},
        method="DELETE",
    )
    try:
        deleted = urlopen(delete, timeout=10)
    except HTTPError as error:
        deleted = error
    assert deleted.status == 204
    monkeypatch.setitem(api_server.app.state._state, "synthetic_rights_manifest", rights_manifest)
    after_delete, after_delete_headers, _ = _post_json(
        api_server,
        "/v1/snapshots/project",
        {**visible_project, "selection_generation": selection.generation},
        api_server.token_a,
    )
    assert after_delete == 404 and after_delete_headers["cache-control"] == "no-store"

    # Deleting the selected positive conversation must also fence its earlier
    # approved cell, evidence and lineage, while the other native items survive.
    repo.set_active_import_selection(_TENANT_A, [(request_id, 0)])
    positive_delete = Request(
        f"{api_server.base_url}/v1/requests/{request_id}/items/0",
        headers={"Authorization": f"Bearer {api_server.token_a}"},
        method="DELETE",
    )
    try:
        deleted_positive = urlopen(positive_delete, timeout=10)
    except HTTPError as error:
        deleted_positive = error
    assert deleted_positive.status == 204
    assert repo.get_moonphase_snapshot(
        _TENANT_A, projected["stored_snapshot_id"], request_id, 0,
    ) is None
    assert repo.get_snapshot_cell_evidence(
        _TENANT_A, projected["stored_snapshot_id"], request_id, 0, APPROVED_MEANING_ID,
    ) is None
    assert repo.get_snapshot_cell_lineage(
        _TENANT_A, projected["stored_snapshot_id"], request_id, 0,
        APPROVED_MEANING_ID, stored_snapshot.cell_states[0].evidence_ids[0],
    ) is None
    stale_current, stale_headers, _ = _demo_json(api_server, current_path, demo_cookie)
    assert stale_current == 404 and stale_headers["cache-control"] == "no-store"


def test_e92_local_rights_manifest_is_accepted_only_at_its_exact_hash(
    database_url: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
) -> None:
    from eidos.api.app import create_app

    _source, manifest = _e92_authored_control_export()
    manifest_path = tmp_path / "e92-rights.json"
    manifest_path.write_bytes(manifest)
    token = secrets.token_urlsafe(32)
    monkeypatch.setenv("EIDOS_DATABASE_URL", database_url)
    monkeypatch.setenv("EIDOS_API_PRINCIPALS_JSON", json.dumps({token: _TENANT_A}))
    monkeypatch.setenv("EIDOS_SYNTHETIC_RIGHTS_MANIFEST", str(manifest_path))
    monkeypatch.delenv("EIDOS_QWEN_SNAPSHOT", raising=False)
    app = create_app()
    assert app.state.synthetic_rights_manifest == manifest
    app.state.repository._engine.dispose()

    manifest_path.write_bytes(manifest + b" ")
    with pytest.raises(RuntimeError, match="not approved"):
        create_app()
