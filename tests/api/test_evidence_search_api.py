from __future__ import annotations

import hashlib
import importlib
import json
import os
import secrets
import socket
import subprocess
import sys
import time
from dataclasses import replace
from datetime import date, datetime
from http.cookies import SimpleCookie
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import Request, urlopen
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text

from eidos.hlm import resolve_fixture_candidate
from eidos.api.schemas import EvidenceSearchResponse
from eidos.api.search_metrics import SearchMetrics
from eidos.ingestion import parse_document, parse_native_exports
from eidos.pdm import observation_from_evidence
from eidos.pdm.crosswalk import (
    CROSSWALK_VERSION,
    MAP_VERSION,
    OBSERVATION_RULE_VERSION,
    project_fixture_crosswalk,
)
from historical_rows import seed_historical_snapshot
from eidos.storage.repository import PostgresRepository

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests/environment"))
from db_guard import read_env_file, validate_config  # noqa: E402

_TENANT_A = f"api-search-a-{uuid4()}"
_TENANT_B = f"api-search-b-{uuid4()}"
_TENANTS = {_TENANT_A, _TENANT_B}
_SOURCE_ID = "synthetic:canonical-conversation"
_SOURCE_REVISION = "1"
_SOURCE_SHA256 = "cf931440ba044d7246b10a726f3fbad6ec98e092528e50f1ee5f4eb372242cc2"
_NATIVE_RIGHTS_PATH = ROOT / "tests/storage/fixtures/native_span_rights_v2.json"
_NATIVE_RIGHTS_SHA256 = "e6c23c54c561f9dc5122f0ba8e188abf53043775fd3e43ec6ef7f5582f93e8ca"
_NATIVE_EMBEDDING_VERSION = "synthetic-sha-v1"
_NATIVE_EVIDENCE_ID = "native-evidence:native-api-conversation:native-api-user:part:0"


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
    environment = {
        **os.environ,
        "EIDOS_DATABASE_URL": database_url,
        "EIDOS_API_PRINCIPALS_JSON": json.dumps(
            {token_a: _TENANT_A, token_b: _TENANT_B}, separators=(",", ":")
        ),
        "EIDOS_API_DEMO_SESSION_TOKEN": token_a,
        "EIDOS_API_DEMO_TENANT": _TENANT_A,
        "EIDOS_SEARCH_METRICS_ENABLED": "true",
        "EIDOS_SYNTHETIC_RIGHTS_MANIFEST": str(_NATIVE_RIGHTS_PATH),
        "PYTHONPATH": str(ROOT / "src"),
    }
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    process = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "eidos.api.app:app", "--host", "127.0.0.1",
         "--port", str(port), "--no-access-log", "--log-level", "warning"],
        cwd=ROOT, env=environment, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
    )
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline:
        if process.poll() is not None:
            stdout, stderr = process.communicate()
            raise RuntimeError(f"Uvicorn failed to start: {stdout}\n{stderr}")
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=0.2):
                break
        except OSError:
            time.sleep(0.05)
    else:
        process.terminate()
        stdout, stderr = process.communicate(timeout=5)
        raise RuntimeError(f"Uvicorn did not bind loopback: {stdout}\n{stderr}")
    try:
        yield {
            "base_url": f"http://127.0.0.1:{port}", "token_a": token_a,
            "token_b": token_b, "demo_session_token": token_a,
        }
    finally:
        process.terminate()
        try:
            process.communicate(timeout=5)
        except subprocess.TimeoutExpired:
            process.kill()
            process.communicate(timeout=5)


@pytest.fixture
def repo(engine):
    yield PostgresRepository(engine)
    for tenant in _TENANTS:
        with engine.begin() as connection:
            connection.execute(text("SELECT set_config('eidos.tenant_id', :tenant, true)"), {"tenant": tenant})
            for table in (
                "eidos_moonphase_selection_refs", "eidos_moonphase_snapshots",
                "eidos_active_import_selection_refs", "eidos_native_span_index",
                "eidos_active_import_selections", "eidos_native_span_rights",
                "eidos_import_request_items", "eidos_import_requests", "eidos_pdm_memberships",
                "eidos_pdm_unassigned", "eidos_pdm_import_observation_refs", "eidos_pdm_observations",
                "eidos_imports", "eidos_source_identity_fences",
            ):
                connection.execute(text(f"DELETE FROM {table} WHERE tenant_id=:tenant"), {"tenant": tenant})


def _seed(repo: PostgresRepository, tenant: str, request_id: str) -> None:
    payload = (ROOT / "tests/fixtures/m1_synthetic.json").read_bytes()
    conversation = parse_document(payload)
    repo.prepare_request(tenant, request_id, [payload])
    assert repo.process_request(tenant, request_id, [payload]).status == "completed"
    imported = repo.get_request_import(tenant, request_id, 0)
    assert imported is not None
    messages = {message.source_message_id: message for message in conversation.messages}
    observations = tuple(
        observation for span in conversation.evidence_spans
        if (observation := observation_from_evidence(
            messages[span.source_message_id], span,
            resolver=resolve_fixture_candidate, observation_id=f"pdm-observation:{span.evidence_id}", observation_type="direct_user",
            observation_version=OBSERVATION_RULE_VERSION, source_id=conversation.provenance.source_id,
            source_revision=conversation.provenance.source_revision,
        )) is not None
    )
    projection = project_fixture_crosswalk(observations)
    repo.persist_pdm_projection(
        tenant, imported["import"]["import_id"], projection,
        map_version=MAP_VERSION, crosswalk_version=CROSSWALK_VERSION,
    )
    repo.set_active_import_selection(tenant, [(request_id, 0)])


def _seed_indexed_native_music(repo: PostgresRepository, tenant: str, request_id: str) -> dict[str, str]:
    rights_bytes = _NATIVE_RIGHTS_PATH.read_bytes()
    assert hashlib.sha256(rights_bytes).hexdigest() == _NATIVE_RIGHTS_SHA256
    manifest = json.loads(rights_bytes)
    assert set(manifest["operations"]) == {
        "local_read", "transform", "embed", "index", "query", "rebuild", "delete",
    }
    source_entry = next(
        source for source in manifest["sources"] if source["path"].endswith("native_m1_music.json")
    )
    source_bytes = (ROOT / source_entry["path"]).read_bytes()
    assert hashlib.sha256(source_bytes).hexdigest() == source_entry["sha256"]
    batch = parse_native_exports(
        [(source_entry["path"], source_bytes)], export_namespace="eidos-m1-span-rights-v1",
        import_intent="eidos-m1-span-index-test-v1",
    )
    conversation = batch.conversations[0]
    repo.prepare_native_request(tenant, request_id, batch.conversations)
    assert repo.process_native_request(tenant, request_id, batch.conversations).status == "completed"
    selection = repo.set_active_import_selection(tenant, [(request_id, 0)])
    imported = repo.get_request_import(tenant, request_id, 0)
    assert imported is not None
    evidence = repo.get_request_evidence(tenant, request_id, 0)[0]
    assert evidence["evidence_id"] == _NATIVE_EVIDENCE_ID
    seed_historical_snapshot(
        repo, tenant_id=tenant, request_id=request_id, item_order=0,
        start_date=date(2026, 1, 1), end_date=date(2026, 1, 2), timezone_name="UTC",
    )
    repo.index_evidence_span(
        tenant, request_id, 0, evidence["evidence_id"], embedding_version=_NATIVE_EMBEDDING_VERSION,
        vector=[0.125, -0.25, 0.5, 0.75], rights_manifest_bytes=rights_bytes,
    )
    return {
        "request_id": request_id,
        "import_id": str(imported["import"]["import_id"]),
        "source_id": conversation.provenance.source_id,
        "source_revision": conversation.provenance.source_revision,
        "source_sha256": imported["request_provenance"]["source_sha256"],
        "selection_generation": str(selection.generation),
    }


def test_loopback_native_indexed_music_lookup_returns_exact_e77_evidence(repo, api_server):
    request_id = f"api-native-indexed-{uuid4()}"
    source = _seed_indexed_native_music(repo, _TENANT_A, request_id)
    path = _path(
        request_id, source_id=source["source_id"], source_revision=source["source_revision"],
        source_sha256=source["source_sha256"], embedding_version=_NATIVE_EMBEDDING_VERSION,
    )
    status, headers, body = _request(api_server, path, api_server["token_a"])
    assert status == 200 and headers["cache-control"] == "no-store"
    assert [item["evidence_id"] for item in body["evidence"]] == [_NATIVE_EVIDENCE_ID]
    assert body["evidence"][0]["span_transform_version"] == "whole-validated-span-v1"
    assert body["evidence"][0]["import_id"] == source["import_id"]
    assert body["evidence"][0]["request_id"] == request_id
    assert body["evidence"][0]["item_order"] == 0
    assert "source_locator" not in body["evidence"][0]
    assert body["unknown_time_evidence"] == []
    result_id = body["result_id"]
    assert not ({"rights_manifest", "rights_manifest_bytes", "embedding"} & set(body))

    missing, missing_headers, _ = _request(api_server, path)
    foreign, foreign_headers, _ = _request(api_server, path, api_server["token_b"])
    no_version, no_version_headers, _ = _request(
        api_server,
        _path(request_id, source_id=source["source_id"], source_revision=source["source_revision"],
              source_sha256=source["source_sha256"]),
        api_server["token_a"],
    )
    assert missing == 401 and missing_headers["cache-control"] == "no-store"
    assert foreign == 404 and foreign_headers["cache-control"] == "no-store"
    assert no_version == 422 and no_version_headers["cache-control"] == "no-store"

    assert repo.set_active_import_selection(_TENANT_A, []).generation > int(source["selection_generation"])
    deselected, deselected_headers, _ = _request(api_server, path, api_server["token_a"])
    assert deselected == 404 and deselected_headers["cache-control"] == "no-store"
    repo.set_active_import_selection(_TENANT_A, [(request_id, 0)])
    stale_generation, stale_headers, _ = _request(api_server, path, api_server["token_a"])
    assert stale_generation == 404 and stale_headers["cache-control"] == "no-store"

    repo.index_evidence_span(
        _TENANT_A, request_id, 0, _NATIVE_EVIDENCE_ID,
        embedding_version=_NATIVE_EMBEDDING_VERSION,
        vector=[-0.5, 0.25, 0.125, 0.0], rights_manifest_bytes=_NATIVE_RIGHTS_PATH.read_bytes(),
    )
    current, _, current_body = _request(api_server, path, api_server["token_a"])
    assert current == 200 and current_body["evidence"][0]["evidence_id"] == _NATIVE_EVIDENCE_ID

    assert repo.withdraw_native_span_rights(
        _TENANT_A, source["source_sha256"], rights_manifest_bytes=_NATIVE_RIGHTS_PATH.read_bytes(),
    )
    withdrawn, withdrawn_headers, _ = _request(
        api_server,
        _path(
            request_id, source_id=source["source_id"], source_revision=source["source_revision"],
            source_sha256=source["source_sha256"], embedding_version=_NATIVE_EMBEDDING_VERSION,
            result_id=result_id,
        ),
        api_server["token_a"],
    )
    assert withdrawn == 404 and withdrawn_headers["cache-control"] == "no-store"
    assert repo.delete_source(_TENANT_A, source["source_id"], source["source_revision"])
    deleted, deleted_headers, _ = _request(api_server, path, api_server["token_a"])
    assert deleted == 404 and deleted_headers["cache-control"] == "no-store"


def test_demo_session_loads_current_2d_cell_and_withdrawal_or_deletion_revokes_both(repo, api_server):
    request_id = f"api-visible-moonphase-{uuid4()}"
    source = _seed_indexed_native_music(repo, _TENANT_A, request_id)
    session_status, _, session_cookie = _open_demo_session(api_server, api_server["base_url"])
    assert session_status == 204 and session_cookie is not None
    state_path = "/v1/moonphase/current?" + urlencode({
        "conversation_choice": 1, "selection_generation": source["selection_generation"],
    })
    cell_path = "/v1/moonphase/current/cells/pdm:slot:fixture:preferences:music?" + urlencode({
        "conversation_choice": 1, "selection_generation": source["selection_generation"],
    })
    with repo._engine.begin() as connection:
        connection.execute(text("SELECT set_config('eidos.tenant_id',:tenant,true)"), {"tenant": _TENANT_A})
        snapshots_before = connection.execute(text(
            "SELECT count(*) FROM eidos_moonphase_snapshots WHERE tenant_id=:tenant"
        ), {"tenant": _TENANT_A}).scalar_one()
    state_status, state_headers, state = _request_with_session(
        api_server, state_path, session_cookie.value,
    )
    assert state_status == 200 and state_headers["cache-control"] == "no-store"
    assert state["active_cell_count"] == 1
    assert not ({"request_id", "item_order", "stored_snapshot_id", "active_aliases"} & set(state))
    cell_status, cell_headers, cell = _request_with_session(
        api_server, cell_path, session_cookie.value,
    )
    assert cell_status == 200 and cell_headers["cache-control"] == "no-store"
    assert cell["reason"] == "fixture_direct_support"
    assert cell["evidence"][0]["exact_text"] == "I enjoy listening to music."
    assert not ({"evidence_id", "observation_id", "source_message_id", "content_part_id", "locator"}
                & set(cell["evidence"][0]))
    with repo._engine.begin() as connection:
        connection.execute(text("SELECT set_config('eidos.tenant_id',:tenant,true)"), {"tenant": _TENANT_A})
        snapshots_after = connection.execute(text(
            "SELECT count(*) FROM eidos_moonphase_snapshots WHERE tenant_id=:tenant"
        ), {"tenant": _TENANT_A}).scalar_one()
    assert snapshots_after == snapshots_before

    assert repo.withdraw_native_span_rights(
        _TENANT_A, source["source_sha256"], rights_manifest_bytes=_NATIVE_RIGHTS_PATH.read_bytes(),
    )
    for path in (state_path, cell_path):
        status, headers, _ = _request_with_session(api_server, path, session_cookie.value)
        assert status == 404 and headers["cache-control"] == "no-store"

    deleted_request = f"api-visible-moonphase-deleted-{uuid4()}"
    _seed(repo, _TENANT_A, deleted_request)
    deleted_import = repo.get_request_import(_TENANT_A, deleted_request, 0)
    assert deleted_import is not None
    deleted_source_id = deleted_import["import"]["source_id"]
    deleted_source_revision = deleted_import["import"]["source_revision"]
    projection = seed_historical_snapshot(
        repo, tenant_id=_TENANT_A, request_id=deleted_request, item_order=0,
        start_date=date(2026, 1, 1), end_date=date(2026, 1, 2), timezone_name="UTC",
    )
    assert projection.observation_count > 0
    generation = repo.get_active_import_selection(_TENANT_A).generation
    deleted_state_path = "/v1/moonphase/current?" + urlencode({
        "conversation_choice": 1, "selection_generation": generation,
    })
    deleted_cell_path = "/v1/moonphase/current/cells/pdm:slot:fixture:preferences:music?" + urlencode({
        "conversation_choice": 1, "selection_generation": generation,
    })
    for path in (deleted_state_path, deleted_cell_path):
        status, headers, _ = _request_with_session(api_server, path, session_cookie.value)
        assert status == 200 and headers["cache-control"] == "no-store"
    assert repo.delete_source(
        _TENANT_A, deleted_source_id, deleted_source_revision,
    )
    for path in (deleted_state_path, deleted_cell_path):
        status, headers, _ = _request_with_session(api_server, path, session_cookie.value)
        assert status == 404 and headers["cache-control"] == "no-store"


def test_demo_current_snapshot_fails_closed_on_ambiguity_and_selection_change(repo, api_server):
    request_id = f"api-visible-moonphase-ambiguous-{uuid4()}"
    source = _seed_indexed_native_music(repo, _TENANT_A, request_id)
    session_status, _, session_cookie = _open_demo_session(api_server, api_server["base_url"])
    assert session_status == 204 and session_cookie is not None
    seed_historical_snapshot(
        repo, tenant_id=_TENANT_A, request_id=request_id, item_order=0,
        start_date=date(2026, 1, 2), end_date=date(2026, 1, 3), timezone_name="UTC",
    )
    state_prefix = "/v1/moonphase/current?"
    authenticated = urlencode({
        "conversation_choice": 1, "selection_generation": source["selection_generation"],
    })
    no_cookie, no_cookie_headers, _ = _request(api_server, state_prefix + authenticated)
    bearer_status, bearer_headers, _ = _request(
        api_server, state_prefix + authenticated, api_server["token_a"],
    )
    assert no_cookie == 401 and no_cookie_headers["cache-control"] == "no-store"
    assert bearer_status == 403 and bearer_headers["cache-control"] == "no-store"
    one_bound, one_bound_headers, _ = _request_with_session(
        api_server,
        state_prefix + urlencode({
            "conversation_choice": 1, "selection_generation": source["selection_generation"],
            "start_utc": "2026-01-01T00:00:00Z",
        }),
        session_cookie.value,
    )
    assert one_bound == 422 and one_bound_headers["cache-control"] == "no-store"
    ambiguous = urlencode({
        "conversation_choice": 1, "selection_generation": source["selection_generation"],
    })
    status, headers, _ = _request_with_session(
        api_server, state_prefix + ambiguous, session_cookie.value,
    )
    assert status == 404 and headers["cache-control"] == "no-store"

    exact_bounds = urlencode({
        "conversation_choice": 1,
        "selection_generation": source["selection_generation"],
        "start_utc": "2026-01-01T00:00:00Z",
        "end_utc": "2026-01-03T00:00:00Z",
    })
    current, current_headers, current_body = _request_with_session(
        api_server, state_prefix + exact_bounds, session_cookie.value,
    )
    assert current == 200 and current_headers["cache-control"] == "no-store", current_body

    assert repo.set_active_import_selection(_TENANT_A, []).generation > int(source["selection_generation"])
    stale, stale_headers, _ = _request_with_session(
        api_server, state_prefix + exact_bounds, session_cookie.value,
    )
    assert stale == 404 and stale_headers["cache-control"] == "no-store"


def test_bounded_native_cell_ignores_out_of_window_and_unknown_indexed_spans(
    monkeypatch, database_url, repo, api_server,
):
    request_id = f"api-visible-moonphase-time-parity-{uuid4()}"
    source = _seed_indexed_native_music(repo, _TENANT_A, request_id)
    token = secrets.token_urlsafe(32)
    monkeypatch.setenv("EIDOS_DATABASE_URL", database_url)
    monkeypatch.setenv("EIDOS_API_PRINCIPALS_JSON", json.dumps({token: _TENANT_A}))
    monkeypatch.setenv("EIDOS_API_DEMO_SESSION_TOKEN", token)
    monkeypatch.setenv("EIDOS_API_DEMO_TENANT", _TENANT_A)

    original_search = PostgresRepository.search_music_preference_evidence
    search_bounds = []

    def include_other_synthetic_times(repository, *args, **kwargs):
        result = original_search(repository, *args, **kwargs)
        search_bounds.append((kwargs.get("start_utc"), kwargs.get("end_utc")))
        if result is None or kwargs.get("start_utc") is not None or not result.evidence:
            return result
        outside_time = dict(result.evidence[0])
        outside_time["evidence_id"] = "synthetic-known-time-outside-snapshot"
        unknown_time = dict(result.evidence[0])
        unknown_time["evidence_id"] = "synthetic-unknown-time-span"
        return replace(
            result,
            evidence=(*result.evidence, outside_time),
            unknown_time_evidence=(unknown_time,),
        )

    monkeypatch.setattr(PostgresRepository, "search_music_preference_evidence", include_other_synthetic_times)
    module = importlib.reload(importlib.import_module("eidos.api.app"))
    with TestClient(
        module.app, base_url=api_server["base_url"], client=("127.0.0.1", 43211),
    ) as client:
        assert client.post(
            "/v1/session", headers={"Origin": api_server["base_url"]},
        ).status_code == 204
        selectors = urlencode({
            "conversation_choice": 1, "selection_generation": source["selection_generation"],
        })
        state_response = client.get("/v1/moonphase/current?" + selectors)
        assert state_response.status_code == 200, state_response.text
        state = state_response.json()
        cell_response = client.get(
            "/v1/moonphase/current/cells/pdm:slot:fixture:preferences:music?" + selectors,
        )
        assert cell_response.status_code == 200, cell_response.text
        cell = cell_response.json()
        assert cell["status"] == "observed"
        assert [span["exact_text"] for span in cell["evidence"]] == ["I enjoy listening to music."]
        start = datetime.fromisoformat(state["start_utc"].replace("Z", "+00:00"))
        end = datetime.fromisoformat(state["end_utc"].replace("Z", "+00:00"))
        assert (start, end) in search_bounds

        assert repo.withdraw_native_span_rights(
            _TENANT_A, source["source_sha256"], rights_manifest_bytes=_NATIVE_RIGHTS_PATH.read_bytes(),
        )
        denied = client.get(
            "/v1/moonphase/current/cells/pdm:slot:fixture:preferences:music?" + selectors,
        )
        assert denied.status_code == 404


def test_loopback_native_music_api_delete_revokes_live_source(repo, api_server):
    request_id = f"api-native-delete-live-{uuid4()}"
    source = _seed_indexed_native_music(repo, _TENANT_A, request_id)
    path = _path(
        request_id, source_id=source["source_id"], source_revision=source["source_revision"],
        source_sha256=source["source_sha256"], embedding_version=_NATIVE_EMBEDDING_VERSION,
    )
    before, before_headers, body = _request(api_server, path, api_server["token_a"])
    assert before == 200 and before_headers["cache-control"] == "no-store"
    assert [item["evidence_id"] for item in body["evidence"]] == [_NATIVE_EVIDENCE_ID]
    result_id = body["result_id"]

    delete_request = Request(
        f"{api_server['base_url']}/v1/requests/{request_id}/items/0", method="DELETE"
    )
    delete_request.add_header("Authorization", f"Bearer {api_server['token_a']}")
    try:
        delete_response = urlopen(delete_request, timeout=5)
    except HTTPError as error:
        delete_response = error
    delete_headers = {key.lower(): value for key, value in delete_response.headers.items()}
    assert delete_response.status == 204 and delete_headers["cache-control"] == "no-store"

    with repo._engine.begin() as connection:
        connection.execute(text("SELECT set_config('eidos.tenant_id',:tenant,true)"), {"tenant": _TENANT_A})
        rights_state = connection.execute(text(
            "SELECT state FROM eidos_native_span_rights WHERE tenant_id=:tenant "
            "AND source_sha256=:source AND rights_manifest_sha256=:rights"
        ), {"tenant": _TENANT_A, "source": source["source_sha256"],
            "rights": _NATIVE_RIGHTS_SHA256}).scalar_one()
    assert rights_state == "active"

    after, after_headers, _ = _request(
        api_server,
        _path(
            request_id, source_id=source["source_id"], source_revision=source["source_revision"],
            source_sha256=source["source_sha256"], embedding_version=_NATIVE_EMBEDDING_VERSION,
            result_id=result_id,
        ),
        api_server["token_a"],
    )
    assert after == 404 and after_headers["cache-control"] == "no-store"


def _path(request_id: str, **params: str | int) -> str:
    query = {
        "request_id": request_id,
        "item_order": 0,
        "source_id": _SOURCE_ID,
        "source_revision": _SOURCE_REVISION,
        "source_sha256": _SOURCE_SHA256,
        **params,
    }
    return "/v1/evidence/music-preference?" + urlencode(query)


def _request(api_server, path: str, token: str | None = None):
    request = Request(api_server["base_url"] + path)
    if token is not None:
        request.add_header("Authorization", f"Bearer {token}")
    try:
        response = urlopen(request, timeout=5)
    except HTTPError as error:
        response = error
    return response.status, {key.lower(): value for key, value in response.headers.items()}, json.loads(response.read())


def _open_demo_session(api_server, origin: str | None = None):
    request = Request(api_server["base_url"] + "/v1/session", method="POST")
    if origin is not None:
        request.add_header("Origin", origin)
    try:
        response = urlopen(request, timeout=5)
    except HTTPError as error:
        response = error
    headers = {key.lower(): value for key, value in response.headers.items()}
    cookie = SimpleCookie()
    if "set-cookie" in headers:
        cookie.load(headers["set-cookie"])
    return response.status, headers, cookie.get("eidos_demo_session")


def _request_with_session(api_server, path: str, session_cookie: str):
    request = Request(api_server["base_url"] + path)
    request.add_header("Cookie", f"eidos_demo_session={session_cookie}")
    try:
        response = urlopen(request, timeout=5)
    except HTTPError as error:
        response = error
    return response.status, {key.lower(): value for key, value in response.headers.items()}, json.loads(response.read())


def _post_json_with_session(api_server, path: str, session_cookie: str, body: dict):
    request = Request(api_server["base_url"] + path, data=json.dumps(body).encode(), method="POST")
    request.add_header("Content-Type", "application/json")
    request.add_header("Cookie", f"eidos_demo_session={session_cookie}")
    try:
        response = urlopen(request, timeout=5)
    except HTTPError as error:
        response = error
    return response.status, {key.lower(): value for key, value in response.headers.items()}, json.loads(response.read())


def test_authenticated_visible_lexical_search_fuses_and_fails_closed(
    repo, api_server, database_url, monkeypatch,
):
    request_id = f"api-visible-fusion-{uuid4()}"
    source = _seed_indexed_native_music(repo, _TENANT_A, request_id)
    evidence = repo.get_request_evidence(_TENANT_A, request_id, 0)[0]
    rights_bytes = _NATIVE_RIGHTS_PATH.read_bytes()
    version = "local-lexical-hash-v1"
    from eidos.storage.repository import _local_lexical_hash_vector

    repo.index_evidence_span(
        _TENANT_A, request_id, 0, evidence["evidence_id"], embedding_version=version,
        vector=_local_lexical_hash_vector(evidence["exact_text"], version),
        rights_manifest_bytes=rights_bytes,
    )
    status, _, session_cookie = _open_demo_session(api_server, api_server["base_url"])
    assert status == 204 and session_cookie is not None
    selection = repo.get_active_import_selection(_TENANT_A)
    assert selection is not None
    body = {"conversation_choice": 1, "selection_generation": selection.generation,
            "query_text": "I enjoy hearing music"}
    response_status, headers, body_out = _post_json_with_session(
        api_server, "/v1/evidence/search", session_cookie.value, body,
    )
    assert response_status == 200 and headers["cache-control"] == "no-store"
    assert headers["x-eidos-search-status"] == "direct"
    assert float(headers["x-eidos-search-duration-ms"]) >= 0
    assert headers["x-eidos-search-call-count"] == "1"
    assert body_out["decision"] == "direct" and len(body_out["matches"]) == 1
    assert body_out["matches"][0]["slot_id"] == "pdm:slot:fixture:preferences:music"
    assert body_out["matches"][0]["match_number"] == 1
    assert body_out["matches"][0]["similarity"] == pytest.approx(0.6708, abs=0.0001)
    assert not ({"evidence_id", "request_id", "import_id", "source_message_id", "source_path"}
                & set(body_out["matches"][0]))
    assert body_out["matches"][0]["brightness"] == 67

    candidate_status, candidate_headers, candidate = _post_json_with_session(
        api_server, "/v1/evidence/search", session_cookie.value,
        {**body, "query_text": "music"},
    )
    assert candidate_status == 200 and candidate["decision"] == "candidate"
    assert len(candidate["matches"]) == 1 and candidate["matches"][0]["direct_match"] is False
    assert candidate_headers["x-eidos-search-status"] == "candidate"
    assert float(candidate_headers["x-eidos-search-duration-ms"]) >= 0
    assert candidate_headers["x-eidos-search-call-count"] == "1"

    vector_status, vector_headers, vector_only = _post_json_with_session(
        api_server, "/v1/evidence/search", session_cookie.value,
        {**body, "query_text": "zterm11"},
    )
    assert vector_status == 200 and vector_only["decision"] == "candidate"
    assert len(vector_only["matches"]) == 1
    assert vector_only["matches"][0]["slot_id"] is None
    assert vector_only["matches"][0]["match_number"] == 1
    assert vector_only["matches"][0]["direct_match"] is False
    assert vector_only["matches"][0]["similarity"] >= 0.35
    assert vector_only["matches"][0]["brightness"] > 0
    assert vector_headers["x-eidos-search-status"] == "candidate"
    assert float(vector_headers["x-eidos-search-duration-ms"]) >= 0
    assert vector_headers["x-eidos-search-call-count"] == "1"

    abstain_status, abstain_headers, abstain = _post_json_with_session(
        api_server, "/v1/evidence/search", session_cookie.value,
        {**body, "query_text": "quasar"},
    )
    assert abstain_status == 200 and abstain["decision"] == "abstain" and abstain["matches"] == []
    assert abstain_headers["x-eidos-search-status"] == "abstain"
    assert float(abstain_headers["x-eidos-search-duration-ms"]) >= 0
    assert abstain_headers["x-eidos-search-call-count"] == "1"

    sample_token = secrets.token_urlsafe(32)
    for key, value in {
        "EIDOS_DATABASE_URL": database_url,
        "EIDOS_API_PRINCIPALS_JSON": json.dumps({sample_token: _TENANT_A}),
        "EIDOS_API_DEMO_SESSION_TOKEN": sample_token,
        "EIDOS_API_DEMO_TENANT": _TENANT_A,
        "EIDOS_SYNTHETIC_RIGHTS_MANIFEST": str(_NATIVE_RIGHTS_PATH),
    }.items():
        monkeypatch.setenv(key, value)
    from eidos.api.app import create_app

    def run_fusion_sample(enabled: bool) -> tuple[list[dict], list[float], dict]:
        monkeypatch.setenv("EIDOS_SEARCH_METRICS_ENABLED", "true" if enabled else "false")
        app = create_app()
        bodies: list[dict] = []
        elapsed_ms: list[float] = []
        with TestClient(
            app, base_url="http://127.0.0.1", client=("127.0.0.1", 51322),
        ) as client:
            opened = client.post("/v1/session", headers={"Origin": "http://127.0.0.1"})
            assert opened.status_code == 204
            for _ in range(9):
                started_at = time.perf_counter()
                response = client.post("/v1/evidence/search", json=body)
                elapsed_ms.append((time.perf_counter() - started_at) * 1000.0)
                assert response.status_code == response_status
                bodies.append(response.json())
                has_metric_headers = any(
                    key.startswith("x-eidos-search-") for key in response.headers
                )
                assert has_metric_headers is enabled
        return bodies, elapsed_ms, app.state.search_metrics.snapshot()

    measured, measured_ms, enabled_totals = run_fusion_sample(True)
    unmeasured, unmeasured_ms, disabled_totals = run_fusion_sample(False)
    assert measured == unmeasured == [body_out] * 9
    assert enabled_totals["direct"]["call_count"] == 9
    assert disabled_totals["direct"]["call_count"] == 0
    print(
        "bounded fusion API sample n=9: "
        f"collection_on_median_ms={sorted(measured_ms)[4]:.3f}, "
        f"collection_off_median_ms={sorted(unmeasured_ms)[4]:.3f}, "
        f"calls_on={enabled_totals['direct']['call_count']}, "
        f"calls_off={disabled_totals['direct']['call_count']}, cost=0"
    )

    no_auth = Request(api_server["base_url"] + "/v1/evidence/search",
                      data=json.dumps(body).encode(), method="POST")
    no_auth.add_header("Content-Type", "application/json")
    try:
        no_auth_response = urlopen(no_auth, timeout=5)
    except HTTPError as error:
        no_auth_response = error
    assert no_auth_response.status == 401

    stale_status, stale_headers, _ = _post_json_with_session(
        api_server, "/v1/evidence/search", session_cookie.value,
        {**body, "selection_generation": selection.generation + 1},
    )
    assert stale_status == 404
    assert stale_headers["x-eidos-search-status"] == "error"

    foreign_request = Request(api_server["base_url"] + "/v1/evidence/search",
                              data=json.dumps(body).encode(), method="POST")
    foreign_request.add_header("Content-Type", "application/json")
    foreign_request.add_header("Authorization", f"Bearer {api_server['token_b']}")
    try:
        foreign_response = urlopen(foreign_request, timeout=5)
    except HTTPError as error:
        foreign_response = error
    assert foreign_response.status == 403
    repo.withdraw_native_span_rights(
        _TENANT_A, source["source_sha256"], rights_manifest_bytes=rights_bytes,
    )
    withdrawn_status, _, withdrawn = _post_json_with_session(
        api_server, "/v1/evidence/search", session_cookie.value, body,
    )
    assert withdrawn_status == 200 and withdrawn["matches"] == []


def test_visible_lexical_search_denies_deleted_selection(repo, api_server):
    request_id = f"api-visible-fusion-deleted-{uuid4()}"
    _seed_indexed_native_music(repo, _TENANT_A, request_id)
    status, _, session_cookie = _open_demo_session(api_server, api_server["base_url"])
    assert status == 204 and session_cookie is not None
    selection = repo.get_active_import_selection(_TENANT_A)
    assert selection is not None
    assert repo.delete_request(_TENANT_A, request_id)
    denied, _, body = _post_json_with_session(
        api_server, "/v1/evidence/search", session_cookie.value,
        {"conversation_choice": 1, "selection_generation": selection.generation,
         "query_text": "I enjoy hearing music"},
    )
    assert denied == 404 and "matches" not in body


def test_authenticated_visible_scope_search_uses_no_storage_identifiers(repo, api_server):
    request_id = f"api-visible-scope-{uuid4()}"
    _source = _seed_indexed_native_music(repo, _TENANT_A, request_id)

    session_status, session_headers, session_cookie = _open_demo_session(api_server, api_server["base_url"])
    assert session_status == 204 and session_cookie is not None
    assert session_cookie != api_server["demo_session_token"]
    assert "httponly" in session_headers["set-cookie"].lower()
    assert "samesite=strict" in session_headers["set-cookie"].lower()
    assert api_server["demo_session_token"] not in session_headers["set-cookie"]

    wrong_origin, _, _ = _open_demo_session(api_server, "https://attacker.example")
    assert wrong_origin == 403

    status, headers, scope = _request_with_session(api_server, "/v1/evidence/options", session_cookie.value)
    assert status == 200 and headers["cache-control"] == "no-store"
    assert len(scope["conversations"]) == 1
    visible = scope["conversations"][0]
    assert visible["choice"] == 1
    assert visible["time_options"]
    assert not ({"request_id", "item_order", "import_id", "source_id", "source_revision", "source_sha256"}
                & set(visible))

    no_session, _, _ = _request(api_server, "/v1/evidence/options")
    token_required, _, _ = _request(api_server, "/v1/evidence/options", api_server["token_a"])
    foreign_principal, _, _ = _request(api_server, "/v1/evidence/options", api_server["token_b"])
    assert no_session == 401
    assert token_required == foreign_principal == 403

    time_choice = visible["time_options"][0]
    query_values = {
        "conversation_choice": visible["choice"],
        "selection_generation": scope["selection_generation"],
        "start_utc": time_choice["start_utc"],
        "end_utc": time_choice["end_utc"],
        "query_text": "Do I enjoy music?",
    }
    assert set(query_values) == {
        "conversation_choice", "selection_generation", "start_utc", "end_utc", "query_text",
    }
    query = urlencode(query_values)
    status, headers, body = _request_with_session(
        api_server, "/v1/evidence/music-preference?" + query, session_cookie.value,
    )
    assert status == 200 and headers["cache-control"] == "no-store", body
    assert body["decision"] == "supported"
    assert [item["evidence_id"] for item in body["evidence"]] == [_NATIVE_EVIDENCE_ID]
    assert all(item["source_role"] == "user" for item in body["evidence"])

    unsupported_query = urlencode({
        "conversation_choice": visible["choice"],
        "selection_generation": scope["selection_generation"],
        "start_utc": time_choice["start_utc"],
        "end_utc": time_choice["end_utc"],
        "query_text": "Tell me an unrelated fact about the user",
    })
    unsupported, _, abstention = _request_with_session(
        api_server, "/v1/evidence/music-preference?" + unsupported_query, session_cookie.value,
    )
    assert unsupported == 200 and abstention["decision"] == "abstain"
    assert abstention["reason"] == "unsupported"
    assert abstention["result_id"] is None and abstention["evidence"] == []

    assert repo.set_active_import_selection(_TENANT_A, []).generation > scope["selection_generation"]
    stale_status, stale_headers, _ = _request_with_session(
        api_server, "/v1/evidence/music-preference?" + query, session_cookie.value,
    )
    assert stale_status == 404 and stale_headers["cache-control"] == "no-store"


def test_authenticated_search_metrics_are_allowlisted_and_collection_is_optional(
    repo, api_server, database_url, monkeypatch,
):
    request_id = f"api-search-metrics-{uuid4()}"
    _seed_indexed_native_music(repo, _TENANT_A, request_id)
    status, _, session_cookie = _open_demo_session(api_server, api_server["base_url"])
    assert status == 204 and session_cookie is not None
    selection = repo.get_active_import_selection(_TENANT_A)
    assert selection is not None
    base_query = {
        "conversation_choice": 1,
        "selection_generation": selection.generation,
        "query_text": "Do I enjoy music?",
    }

    direct_status, direct_headers, direct = _request_with_session(
        api_server,
        "/v1/evidence/music-preference?" + urlencode(base_query),
        session_cookie.value,
    )
    assert direct_status == 200 and direct["decision"] == "supported"
    assert direct_headers["x-eidos-search-status"] == "direct"
    assert float(direct_headers["x-eidos-search-duration-ms"]) >= 0
    assert direct_headers["x-eidos-search-call-count"] == "1"
    metric_header_names = {key for key in direct_headers if key.startswith("x-eidos-search-")}
    assert metric_header_names == {
        "x-eidos-search-status", "x-eidos-search-duration-ms", "x-eidos-search-call-count",
    }

    abstain_status, abstain_headers, abstain = _request_with_session(
        api_server,
        "/v1/evidence/music-preference?" + urlencode({**base_query, "query_text": "unrelated fact"}),
        session_cookie.value,
    )
    assert abstain_status == 200 and abstain["decision"] == "abstain"
    assert abstain_headers["x-eidos-search-status"] == "abstain"
    assert float(abstain_headers["x-eidos-search-duration-ms"]) >= 0
    assert abstain_headers["x-eidos-search-call-count"] == "1"

    error_status, error_headers, _ = _request_with_session(
        api_server,
        "/v1/evidence/music-preference?" + urlencode({
            **base_query, "selection_generation": selection.generation + 1,
        }),
        session_cookie.value,
    )
    assert error_status == 404 and error_headers["x-eidos-search-status"] == "error"
    assert float(error_headers["x-eidos-search-duration-ms"]) >= 0
    assert error_headers["x-eidos-search-call-count"] == "1"

    off_token = secrets.token_urlsafe(32)
    monkeypatch.setenv("EIDOS_DATABASE_URL", database_url)
    monkeypatch.setenv("EIDOS_API_PRINCIPALS_JSON", json.dumps({off_token: _TENANT_A}))
    monkeypatch.setenv("EIDOS_API_DEMO_SESSION_TOKEN", off_token)
    monkeypatch.setenv("EIDOS_API_DEMO_TENANT", _TENANT_A)
    from eidos.api.app import create_app

    def run_bounded_sample(enabled: bool) -> tuple[list[dict], list[float], dict]:
        monkeypatch.setenv("EIDOS_SEARCH_METRICS_ENABLED", "true" if enabled else "false")
        app = create_app()
        bodies: list[dict] = []
        elapsed_ms: list[float] = []
        with TestClient(
            app, base_url="http://127.0.0.1", client=("127.0.0.1", 51321),
        ) as client:
            opened = client.post("/v1/session", headers={"Origin": "http://127.0.0.1"})
            assert opened.status_code == 204
            for _ in range(9):
                started_at = time.perf_counter()
                response = client.get(
                    "/v1/evidence/music-preference?" + urlencode(base_query),
                )
                elapsed_ms.append((time.perf_counter() - started_at) * 1000.0)
                assert response.status_code == direct_status
                bodies.append(response.json())
                has_metric_headers = any(
                    key.startswith("x-eidos-search-") for key in response.headers
                )
                assert has_metric_headers is enabled
        return bodies, elapsed_ms, app.state.search_metrics.snapshot()

    measured, measured_ms, enabled_totals = run_bounded_sample(True)
    unmeasured, unmeasured_ms, disabled_totals = run_bounded_sample(False)
    assert measured == unmeasured == [direct] * 9
    assert enabled_totals["direct"]["call_count"] == 9
    assert disabled_totals["direct"]["call_count"] == 0
    assert set(enabled_totals) == {"direct", "candidate", "abstain", "error"}
    assert all(set(value) == {"duration_ms_total", "call_count"} for value in enabled_totals.values())
    assert all(set(value) == {"duration_ms_total", "call_count"} for value in disabled_totals.values())
    print(
        "bounded synthetic API sample n=9: "
        f"collection_on_median_ms={sorted(measured_ms)[4]:.3f}, "
        f"collection_off_median_ms={sorted(unmeasured_ms)[4]:.3f}, "
        f"calls_on={enabled_totals['direct']['call_count']}, "
        f"calls_off={disabled_totals['direct']['call_count']}, cost=0"
    )


def test_search_metric_operator_log_is_aggregate_only(caplog):
    caplog.set_level("INFO", logger="eidos.api.search_metrics")
    metrics = SearchMetrics()
    headers = metrics.record("candidate", metrics.start())
    aggregate = metrics.snapshot()
    assert headers["x-eidos-search-status"] == "candidate"
    assert aggregate["candidate"]["call_count"] == 1
    assert set(aggregate["candidate"]) == {"duration_ms_total", "call_count"}
    record = next(item for item in caplog.records if item.name == "eidos.api.search_metrics")
    assert record.getMessage().startswith("search_metrics status=candidate ")
    assert "duration_ms_total=" in record.getMessage()
    assert "call_count=1" in record.getMessage()
    assert all(secret not in record.getMessage() for secret in (_TENANT_A, _TENANT_B, "music"))


def test_visible_scope_search_denies_withdrawn_and_deleted_sources(repo, api_server):
    request_id = f"api-visible-revocation-{uuid4()}"
    source = _seed_indexed_native_music(repo, _TENANT_A, request_id)
    session_status, _, session_cookie = _open_demo_session(api_server, api_server["base_url"])
    assert session_status == 204 and session_cookie is not None
    _, _, scope = _request_with_session(api_server, "/v1/evidence/options", session_cookie.value)
    choice = scope["conversations"][0]
    time_choice = choice["time_options"][0]
    query = urlencode({
        "conversation_choice": choice["choice"],
        "selection_generation": scope["selection_generation"],
        "start_utc": time_choice["start_utc"],
        "end_utc": time_choice["end_utc"],
        "query_text": "Do I enjoy music?",
    })
    path = "/v1/evidence/music-preference?" + query
    before, _, _ = _request_with_session(api_server, path, session_cookie.value)
    assert before == 200

    assert repo.withdraw_native_span_rights(
        _TENANT_A, source["source_sha256"], rights_manifest_bytes=_NATIVE_RIGHTS_PATH.read_bytes(),
    )
    withdrawn, withdrawn_headers, _ = _request_with_session(api_server, path, session_cookie.value)
    assert withdrawn == 404 and withdrawn_headers["cache-control"] == "no-store"
    assert repo.delete_source(_TENANT_A, source["source_id"], source["source_revision"])
    deleted, deleted_headers, _ = _request_with_session(api_server, path, session_cookie.value)
    assert deleted == 404 and deleted_headers["cache-control"] == "no-store"


def test_visible_scope_search_denies_deleted_source_while_rights_active(repo, api_server):
    request_id = f"api-visible-delete-{uuid4()}"
    source = _seed_indexed_native_music(repo, _TENANT_A, request_id)
    session_status, _, session_cookie = _open_demo_session(api_server, api_server["base_url"])
    assert session_status == 204 and session_cookie is not None
    _, _, scope = _request_with_session(api_server, "/v1/evidence/options", session_cookie.value)
    choice = scope["conversations"][0]
    time_choice = choice["time_options"][0]
    query = urlencode({
        "conversation_choice": choice["choice"],
        "selection_generation": scope["selection_generation"],
        "start_utc": time_choice["start_utc"],
        "end_utc": time_choice["end_utc"],
        "query_text": "Do I enjoy music?",
    })
    path = "/v1/evidence/music-preference?" + query
    before, _, _ = _request_with_session(api_server, path, session_cookie.value)
    assert before == 200

    delete = Request(
        f"{api_server['base_url']}/v1/requests/{request_id}/items/0", method="DELETE"
    )
    delete.add_header("Cookie", f"eidos_demo_session={session_cookie.value}")
    try:
        deleted_response = urlopen(delete, timeout=5)
    except HTTPError as error:
        deleted_response = error
    assert deleted_response.status == 403
    still_current, _, _ = _request_with_session(api_server, path, session_cookie.value)
    assert still_current == 200

    assert repo.delete_source(_TENANT_A, source["source_id"], source["source_revision"])

    with repo._engine.begin() as connection:
        connection.execute(text("SELECT set_config('eidos.tenant_id',:tenant,true)"), {"tenant": _TENANT_A})
        rights_state = connection.execute(text(
            "SELECT state FROM eidos_native_span_rights WHERE tenant_id=:tenant "
            "AND source_sha256=:source AND rights_manifest_sha256=:rights"
        ), {"tenant": _TENANT_A, "source": source["source_sha256"],
            "rights": _NATIVE_RIGHTS_SHA256}).scalar_one()
    assert rights_state == "active"
    after, headers, _ = _request_with_session(api_server, path, session_cookie.value)
    assert after == 404 and headers["cache-control"] == "no-store"


@pytest.mark.parametrize(
    ("configured_tenant", "client_host", "expected_status"),
    [(_TENANT_A, "203.0.113.8", 403), (None, "127.0.0.1", 503), (_TENANT_B, "127.0.0.1", 503)],
)
def test_demo_session_requires_loopback_peer_and_matching_synthetic_tenant(
    monkeypatch, database_url, configured_tenant, client_host, expected_status,
):
    token = secrets.token_urlsafe(32)
    monkeypatch.setenv("EIDOS_DATABASE_URL", database_url)
    monkeypatch.setenv("EIDOS_API_PRINCIPALS_JSON", json.dumps({token: _TENANT_A}))
    monkeypatch.setenv("EIDOS_API_DEMO_SESSION_TOKEN", token)
    if configured_tenant is None:
        monkeypatch.delenv("EIDOS_API_DEMO_TENANT", raising=False)
    else:
        monkeypatch.setenv("EIDOS_API_DEMO_TENANT", configured_tenant)

    module = importlib.reload(importlib.import_module("eidos.api.app"))
    with TestClient(
        module.app, base_url="http://127.0.0.1", client=(client_host, 43121),
    ) as client:
        response = client.post("/v1/session", headers={"Origin": "http://127.0.0.1"})
    assert response.status_code == expected_status


def test_any_time_option_means_unbounded_known_and_unknown_evidence(repo, api_server):
    request_id = f"api-any-time-{uuid4()}"
    _seed(repo, _TENANT_A, request_id)
    session_status, _, session_cookie = _open_demo_session(api_server, api_server["base_url"])
    assert session_status == 204 and session_cookie is not None
    _, _, scope = _request_with_session(api_server, "/v1/evidence/options", session_cookie.value)
    visible = scope["conversations"][0]
    any_time = next(option for option in visible["time_options"] if option["label"] == "Any time")
    assert any_time["start_utc"] is None and any_time["end_utc"] is None
    assert all(option["label"] != "Unknown time" for option in visible["time_options"])
    query = urlencode({
        "conversation_choice": visible["choice"],
        "selection_generation": scope["selection_generation"],
        "query_text": "Do I enjoy music?",
    })
    status, _, body = _request_with_session(
        api_server, "/v1/evidence/music-preference?" + query, session_cookie.value,
    )
    assert status == 200 and body["decision"] == "supported"
    assert [item["evidence_id"] for item in body["evidence"]] == ["E1", "E3"]
    assert [item["evidence_id"] for item in body["unknown_time_evidence"]] == ["E5"]


def test_loopback_search_preserves_e26_parity_replay_and_unknown_time(repo, api_server):
    request_id = f"api-search-{uuid4()}"
    _seed(repo, _TENANT_A, request_id)
    expected = repo.search_music_preference_evidence(
        _TENANT_A, request_id, 0, source_id=_SOURCE_ID, source_revision=_SOURCE_REVISION,
        source_sha256=_SOURCE_SHA256,
    )
    path = _path(request_id)
    status, headers, body = _request(api_server, path, api_server["token_a"])
    replay_status, _, replay_body = _request(api_server, path, api_server["token_a"])
    assert status == replay_status == 200
    assert headers["cache-control"] == "no-store"
    assert body == EvidenceSearchResponse(
        result_id=expected.result_id,
        decision=expected.decision,
        claim=expected.claim,
        evidence=tuple(expected.evidence),
        unknown_time_evidence=tuple(expected.unknown_time_evidence),
        reason=expected.reason,
    ).model_dump(mode="json")
    assert replay_body == body
    assert [item["evidence_id"] for item in body["evidence"]] == ["E1", "E3"]
    assert [item["evidence_id"] for item in body["unknown_time_evidence"]] == ["E5"]


def test_loopback_dated_filter_and_unknown_only_abstention(repo, api_server):
    request_id = f"api-dated-{uuid4()}"
    _seed(repo, _TENANT_A, request_id)
    status, headers, body = _request(
        api_server,
        _path(request_id, start_utc="2026-01-03T00:00:00Z", end_utc="2026-01-04T00:00:00Z"),
        api_server["token_a"],
    )
    assert status == 200 and headers["cache-control"] == "no-store"
    assert body["decision"] == "abstain" and body["reason"] == "unknown_time_only"
    assert body["evidence"] == []
    assert [item["evidence_id"] for item in body["unknown_time_evidence"]] == ["E5"]


def test_loopback_auth_cross_tenant_stale_and_invalid_bounds_fail_closed(repo, api_server):
    request_id = f"api-guard-{uuid4()}"
    _seed(repo, _TENANT_A, request_id)
    path = _path(request_id)
    missing_status, missing_headers, _ = _request(api_server, path)
    cross_status, cross_headers, _ = _request(api_server, path, api_server["token_b"])
    wrong_source_status, wrong_source_headers, _ = _request(
        api_server, _path(request_id, source_id="synthetic:other-source"), api_server["token_a"]
    )
    invalid_status, invalid_headers, _ = _request(
        api_server, _path(request_id, start_utc="2026-01-01T00:00:00Z"), api_server["token_a"]
    )
    naive_status, naive_headers, _ = _request(
        api_server,
        _path(request_id, start_utc="2026-01-01T00:00:00", end_utc="2026-01-02T00:00:00Z"),
        api_server["token_a"],
    )
    reversed_status, _, _ = _request(
        api_server,
        _path(request_id, start_utc="2026-01-02T00:00:00Z", end_utc="2026-01-01T00:00:00Z"),
        api_server["token_a"],
    )
    assert missing_status == 401 and missing_headers["cache-control"] == "no-store"
    assert cross_status == 404 and cross_headers["cache-control"] == "no-store"
    assert wrong_source_status == 404 and wrong_source_headers["cache-control"] == "no-store"
    assert invalid_status == naive_status == reversed_status == 422
    assert invalid_headers["cache-control"] == naive_headers["cache-control"] == "no-store"
    assert repo.delete_source(_TENANT_A, _SOURCE_ID, _SOURCE_REVISION)
    stale_status, stale_headers, _ = _request(api_server, path, api_server["token_a"])
    assert stale_status == 404 and stale_headers["cache-control"] == "no-store"


def test_filtered_native_claim_abstains_without_cross_tenant_span_leak(repo, api_server):
    request_a = f"api-filtered-native-a-{uuid4()}"
    request_b = f"api-filtered-native-b-{uuid4()}"
    source_a = _seed_indexed_native_music(repo, _TENANT_A, request_a)
    source_b = _seed_indexed_native_music(repo, _TENANT_B, request_b)

    matching_b, _, body_b = _request(
        api_server,
        _path(
            request_b, source_id=source_b["source_id"], source_revision=source_b["source_revision"],
            source_sha256=source_b["source_sha256"], embedding_version=_NATIVE_EMBEDDING_VERSION,
            start_utc="2026-01-01T00:00:00Z", end_utc="2026-01-02T00:00:00Z",
        ),
        api_server["token_b"],
    )
    assert matching_b == 200
    assert [item["evidence_id"] for item in body_b["evidence"]] == [_NATIVE_EVIDENCE_ID]

    filtered_a, filtered_headers, filtered_body = _request(
        api_server,
        _path(
            request_a, source_id=source_a["source_id"], source_revision=source_a["source_revision"],
            source_sha256=source_a["source_sha256"], embedding_version=_NATIVE_EMBEDDING_VERSION,
            start_utc="2026-01-02T00:00:00Z", end_utc="2026-01-03T00:00:00Z",
        ),
        api_server["token_a"],
    )
    assert filtered_a == 200 and filtered_headers["cache-control"] == "no-store"
    assert filtered_body["decision"] == "abstain" and filtered_body["reason"] == "insufficient"
    assert filtered_body["evidence"] == []

    foreign_request, foreign_headers, _ = _request(
        api_server,
        _path(
            request_b, source_id=source_b["source_id"], source_revision=source_b["source_revision"],
            source_sha256=source_b["source_sha256"], embedding_version=_NATIVE_EMBEDDING_VERSION,
        ),
        api_server["token_a"],
    )
    assert foreign_request == 404 and foreign_headers["cache-control"] == "no-store"


def test_unselected_music_alias_cannot_support_claim_or_read_other_tenant(repo, api_server):
    unselected_request = f"api-unselected-{uuid4()}"
    selected_request = f"api-current-{uuid4()}"
    foreign_request = f"api-foreign-{uuid4()}"
    _seed(repo, _TENANT_A, unselected_request)
    _seed(repo, _TENANT_A, selected_request)
    _seed(repo, _TENANT_B, foreign_request)
    repo.set_active_import_selection(_TENANT_A, [(selected_request, 0)])
    repo.set_active_import_selection(_TENANT_B, [(foreign_request, 0)])

    unselected, unselected_headers, _ = _request(
        api_server, _path(unselected_request), api_server["token_a"]
    )
    foreign_owned, _, foreign_body = _request(
        api_server, _path(foreign_request), api_server["token_b"]
    )
    cross_tenant, cross_tenant_headers, _ = _request(
        api_server, _path(foreign_request), api_server["token_a"]
    )

    assert unselected == 404 and unselected_headers["cache-control"] == "no-store"
    assert foreign_owned == 200 and foreign_body["decision"] == "supported"
    assert cross_tenant == 404 and cross_tenant_headers["cache-control"] == "no-store"


def test_loopback_ambiguous_candidate_abstains_with_reason(repo, api_server):
    request_id = f"api-ambiguous-{uuid4()}"
    _seed(repo, _TENANT_A, request_id)
    with repo._engine.begin() as connection:
        connection.execute(text("SELECT set_config('eidos.tenant_id', :tenant, true)"), {"tenant": _TENANT_A})
        connection.execute(text(
            "DELETE FROM eidos_pdm_memberships WHERE tenant_id=:tenant AND slot_id='pdm:slot:fixture:preferences:music' "
            "AND observation_row_id IN (SELECT observation_row_id FROM eidos_pdm_import_observation_refs "
            "WHERE tenant_id=:tenant AND import_id IN (SELECT import_id FROM eidos_import_request_items "
            "WHERE tenant_id=:tenant AND request_id=:request))"
        ), {"tenant": _TENANT_A, "request": request_id})

    status, headers, body = _request(api_server, _path(request_id), api_server["token_a"])
    assert status == 200 and headers["cache-control"] == "no-store"
    assert body["decision"] == "abstain" and body["reason"] == "ambiguous"
    assert body["evidence"] == [] and body["unknown_time_evidence"] == []


def test_native_search_result_id_replay_and_invalidation(repo, api_server):
    request_id = f"api-native-result-id-{uuid4()}"
    source = _seed_indexed_native_music(repo, _TENANT_A, request_id)
    base = _path(
        request_id, source_id=source["source_id"], source_revision=source["source_revision"],
        source_sha256=source["source_sha256"], embedding_version=_NATIVE_EMBEDDING_VERSION,
    )
    first_status, _, first_body = _request(api_server, base, api_server["token_a"])
    replay_status, _, replay_body = _request(api_server, base, api_server["token_a"])
    assert first_status == replay_status == 200
    result_id = first_body["result_id"]
    assert result_id and replay_body["result_id"] == result_id
    assert replay_body["evidence"] == first_body["evidence"]
    assert [item["evidence_id"] for item in first_body["evidence"]] == [_NATIVE_EVIDENCE_ID]

    repo.set_active_import_selection(_TENANT_A, [])
    deselected_status, _, _ = _request(
        api_server, _path(
            request_id, source_id=source["source_id"], source_revision=source["source_revision"],
            source_sha256=source["source_sha256"], embedding_version=_NATIVE_EMBEDDING_VERSION,
            result_id=result_id,
        ), api_server["token_a"],
    )
    assert deselected_status == 404

    repo.set_active_import_selection(_TENANT_A, [(request_id, 0)])
    repo.index_evidence_span(
        _TENANT_A, request_id, 0, _NATIVE_EVIDENCE_ID, embedding_version="synthetic-sha-v2",
        vector=[-0.5, 0.25, 0.125, 0.0], rights_manifest_bytes=_NATIVE_RIGHTS_PATH.read_bytes(),
    )
    changed_path = _path(
        request_id, source_id=source["source_id"], source_revision=source["source_revision"],
        source_sha256=source["source_sha256"], embedding_version="synthetic-sha-v2",
    )
    changed_status, _, changed_body = _request(api_server, changed_path, api_server["token_a"])
    assert changed_status == 200
    assert changed_body["result_id"] != result_id
    assert changed_body["evidence"] == first_body["evidence"]

    stale_id_status, _, _ = _request(
        api_server,
        _path(
            request_id, source_id=source["source_id"], source_revision=source["source_revision"],
            source_sha256=source["source_sha256"], embedding_version="synthetic-sha-v2", result_id=result_id,
        ),
        api_server["token_a"],
    )
    assert stale_id_status == 404
    assert repo.withdraw_native_span_rights(
        _TENANT_A, source["source_sha256"], rights_manifest_bytes=_NATIVE_RIGHTS_PATH.read_bytes(),
    )
    withdrawn_status, _, _ = _request(
        api_server, _path(
            request_id, source_id=source["source_id"], source_revision=source["source_revision"],
            source_sha256=source["source_sha256"], embedding_version="synthetic-sha-v2",
            result_id=changed_body["result_id"],
        ), api_server["token_a"],
    )
    assert withdrawn_status == 404
