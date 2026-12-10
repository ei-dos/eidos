from __future__ import annotations

import json
import os
from pathlib import Path
import secrets
import socket
import subprocess
import sys
import time
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import Request, urlopen
from uuid import uuid4

import pytest
from sqlalchemy import create_engine, text

from eidos.api.schemas import EvidenceSearchResponse
from eidos.ingestion import parse_document
from eidos.pdm import observation_from_evidence
from eidos.pdm.crosswalk import CROSSWALK_VERSION, MAP_VERSION, OBSERVATION_RULE_VERSION, project_fixture_crosswalk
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
        yield {"base_url": f"http://127.0.0.1:{port}", "token_a": token_a, "token_b": token_b}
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
            observation_id=f"pdm-observation:{span.evidence_id}", observation_type="direct_user",
            observation_version=OBSERVATION_RULE_VERSION, source_id=conversation.provenance.source_id,
            source_revision=conversation.provenance.source_revision,
        )) is not None
    )
    projection = project_fixture_crosswalk(observations)
    repo.persist_pdm_projection(
        tenant, imported["import"]["import_id"], projection,
        map_version=MAP_VERSION, crosswalk_version=CROSSWALK_VERSION,
    )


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
