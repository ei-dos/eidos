from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
import importlib
import json
import os
from pathlib import Path
import secrets
import socket
import sys
from threading import Event, Thread
import time
from urllib.error import HTTPError
from urllib.parse import urlencode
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
        for name in ("EIDOS_DATABASE_URL", "EIDOS_API_PRINCIPALS_JSON")
    }
    os.environ["EIDOS_DATABASE_URL"] = database_url
    os.environ["EIDOS_API_PRINCIPALS_JSON"] = json.dumps(
        {token_a: _TENANT_A, token_b: _TENANT_B}, separators=(",", ":")
    )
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
                "eidos_moonphase_snapshots",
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
    assert status == 200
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
