from __future__ import annotations

import json
import os
import secrets
import socket
import subprocess
import sys
import time
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import Request, urlopen
from uuid import uuid4

import pytest
from sqlalchemy import create_engine, text

from eidos.hlm import resolve_fixture_candidate
from eidos.ingestion import parse_document
from eidos.moonphase import aggregate_fixture, utc_bounds_for_local_dates
from eidos.pdm import observation_from_evidence
from eidos.pdm.crosswalk import (
    CROSSWALK_VERSION,
    MAP_VERSION,
    OBSERVATION_RULE_VERSION,
    project_fixture_crosswalk,
)
from historical_rows import seed_historical_snapshot
from eidos.application import import_native_exports
from eidos.storage import PostgresRepository

ROOT = Path(__file__).resolve().parents[2]
NATIVE_MUSIC_PATH = ROOT / "tests/storage/fixtures/native_m1_music.json"
NATIVE_RIGHTS_PATH = ROOT / "tests/storage/fixtures/native_span_rights_v2.json"
sys.path.insert(0, str(ROOT / "tests/environment"))
from db_guard import read_env_file, validate_config  # noqa: E402

_TENANT_A = "api-test-tenant-a"
_TENANT_B = "api-test-tenant-b"
_TENANTS = {_TENANT_A, _TENANT_B}


@dataclass(frozen=True, slots=True)
class ApiServer:
    base_url: str
    token_a: str = field(repr=False)
    token_b: str = field(repr=False)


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
        [
            sys.executable,
            "-m",
            "uvicorn",
            "eidos.api.app:app",
            "--host",
            "127.0.0.1",
            "--port",
            str(port),
            "--no-access-log",
            "--log-level",
            "warning",
        ],
        cwd=ROOT,
        env=environment,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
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
        yield ApiServer(
            base_url=f"http://127.0.0.1:{port}",
            token_a=token_a,
            token_b=token_b,
        )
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
                "eidos_moonphase_snapshots",
                "eidos_active_import_selection_refs",
                "eidos_active_import_selections",
                "eidos_native_span_index",
                "eidos_native_span_rights",
                "eidos_import_request_items",
                "eidos_import_requests",
                "eidos_pdm_memberships",
                "eidos_pdm_unassigned",
                "eidos_pdm_import_observation_refs",
                "eidos_pdm_observations",
                "eidos_imports",
                "eidos_source_identity_fences",
            ):
                connection.execute(text(f"DELETE FROM {table} WHERE tenant_id=:tenant"), {"tenant": tenant})


def _seed_projection(repo: PostgresRepository, tenant: str) -> tuple[str, object, object, object]:
    payload = (ROOT / "tests/fixtures/m1_synthetic.json").read_bytes()
    request_id = f"api-request-{uuid4()}"
    repo.prepare_request(tenant, request_id, [payload])
    assert repo.process_request(tenant, request_id, [payload]).status == "completed"
    imported = repo.get_request_import(tenant, request_id, 0)
    assert imported is not None
    conversation = parse_document(payload)
    messages = {message.source_message_id: message for message in conversation.messages}
    observations = tuple(
        observation
        for span in conversation.evidence_spans
        if (observation := observation_from_evidence(
            messages[span.source_message_id],
            span,
            resolver=resolve_fixture_candidate, observation_id=f"pdm-observation:{span.evidence_id}",
            observation_type="direct_user",
            observation_version=OBSERVATION_RULE_VERSION,
            source_id=conversation.provenance.source_id,
            source_revision=conversation.provenance.source_revision,
        )) is not None
    )
    projection = project_fixture_crosswalk(observations)
    import_id = imported["import"]["import_id"]
    repo.persist_pdm_projection(
        tenant,
        import_id,
        projection,
        map_version=MAP_VERSION,
        crosswalk_version=CROSSWALK_VERSION,
    )
    return request_id, import_id, projection, conversation


def _store_snapshot(
    repo: PostgresRepository,
    tenant: str,
    request_id: str,
    projection,
    start: date,
    end: date,
    zone: str,
) -> str:
    start_utc, end_utc = utc_bounds_for_local_dates(start, end, zone)
    snapshot = aggregate_fixture(
        projection.observations,
        projection.memberships,
        projection.unassigned,
        selection_version="pdm-selection:m2-fixture:v0.1.0",
        start_utc=start_utc,
        end_utc=end_utc,
        timezone_name=zone,
    )
    return repo.persist_moonphase_snapshot(tenant, snapshot, [(request_id, 0)]).stored_snapshot_id


def _request(
    api_server: ApiServer,
    path: str,
    token: str | None = None,
) -> tuple[int, dict[str, str], dict[str, object]]:
    request = Request(api_server.base_url + path)
    if token is not None:
        request.add_header("Authorization", f"Bearer {token}")
    try:
        response = urlopen(request, timeout=5)
    except HTTPError as error:
        response = error
    body = json.loads(response.read())
    headers = {key.lower(): value for key, value in response.headers.items()}
    return response.status, headers, body


def _write_request(
    api_server: ApiServer, path: str, token: str, payload: dict[str, object]
) -> tuple[int, dict[str, str], dict[str, object]]:
    request = Request(
        api_server.base_url + path,
        data=json.dumps(payload, separators=(",", ":")).encode("utf-8"),
        headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
        method="POST",
    )
    try:
        response = urlopen(request, timeout=5)
    except HTTPError as error:
        response = error
    body = json.loads(response.read())
    return response.status, {key.lower(): value for key, value in response.headers.items()}, body


def _delete_request_item(api_server: ApiServer, path: str, token: str) -> int:
    request = Request(
        api_server.base_url + path,
        headers={"Authorization": f"Bearer {token}"},
        method="DELETE",
    )
    try:
        response = urlopen(request, timeout=5)
    except HTTPError as error:
        response = error
    response.read()
    return response.status


def _native_music_export() -> bytes:
    node_id = "node-native-api-user"
    conversation = {
        "id": "native-api-conversation",
        "create_time": 1767225600.0,
        "update_time": 1767225601.0,
        "current_node": node_id,
        "mapping": {
            "root": {"id": "root", "message": None, "parent": None, "children": [node_id]},
            node_id: {
                "id": node_id,
                "parent": "root",
                "children": [],
                "message": {
                    "id": "native-api-user",
                    "author": {"role": "user"},
                    "create_time": 1767225600.0,
                    "content": {"content_type": "text", "parts": ["I enjoy listening to music."]},
                },
            },
        },
    }
    return json.dumps([conversation], separators=(",", ":")).encode("utf-8")


def test_historical_snapshot_read_and_delete_with_retired_projection_rejected(
    repo: PostgresRepository, api_server: ApiServer
) -> None:
    request_id = f"native-api-request-{uuid4()}"
    source_file = _native_music_export()
    result = import_native_exports(
        [("synthetic/export.json", source_file)],
        export_namespace="caller-controlled-label",
        tenant_id=_TENANT_A,
        request_id=request_id,
        repository=repo,
    )
    assert result.request.status == "completed"
    outcome = result.outcomes[0]
    assert outcome.source_sha256 == __import__("hashlib").sha256(source_file).hexdigest()
    assert outcome.source_locator == "synthetic/export.json#/0"
    selection = repo.set_active_import_selection(_TENANT_A, [(request_id, 0)])
    assert selection.generation > 0
    assert repo.get_request_item_status(_TENANT_A, request_id, 0).selected is True

    projection = seed_historical_snapshot(
        repo,
        tenant_id=_TENANT_A,
        request_id=request_id,
        item_order=0,
        start_date=date(2026, 1, 1),
        end_date=date(2026, 1, 2),
        timezone_name="UTC",
    )
    assert projection.observation_count == 1

    status, headers, projected = _write_request(
        api_server,
        "/v1/snapshots/project",
        api_server.token_a,
        {
            "request_id": request_id,
            "item_order": 0,
            "start_date": "2026-01-01",
            "end_date": "2026-01-02",
            "timezone_name": "UTC",
        },
    )
    assert status == 422
    assert headers["cache-control"] == "no-store"
    snapshot_id = projection.stored_snapshot_id
    status, headers, summary = _request(
        api_server, _summary_path(snapshot_id, request_id), api_server.token_a
    )
    assert status == 200
    assert headers["cache-control"] == "no-store"
    assert summary["active_cell_count"] == 1
    music_slot = "pdm:slot:fixture:preferences:music"
    assert [cell["slot_id"] for cell in summary["cell_states"]] == [music_slot]
    assert summary["cell_states"][0]["observation_count"] == 1

    evidence_path = _evidence_path(snapshot_id, music_slot, request_id)
    status, _, evidence = _request(api_server, evidence_path, api_server.token_a)
    assert status == 200
    assert [item["evidence_id"] for item in evidence["evidence"]] == [
        "native-evidence:native-api-conversation:native-api-user:part:0"
    ]
    assert [item["observation_id"] for item in evidence["evidence"]] == [
        "pdm-observation:native-evidence:native-api-conversation:native-api-user:part:0"
    ]

    assert _delete_request_item(
        api_server, f"/v1/requests/{request_id}/items/0", api_server.token_a
    ) == 204
    status, headers, _ = _write_request(
        api_server,
        "/v1/snapshots/project",
        api_server.token_a,
        {
            "request_id": request_id,
            "item_order": 0,
            "start_date": "2026-01-01",
            "end_date": "2026-01-02",
            "timezone_name": "UTC",
        },
    )
    assert status == 422
    assert headers["cache-control"] == "no-store"
    status, headers, _ = _request(
        api_server, _summary_path(snapshot_id, request_id), api_server.token_a
    )
    assert status == 404
    assert headers["cache-control"] == "no-store"
    status, headers, _ = _request(api_server, evidence_path, api_server.token_a)
    assert status == 404
    assert headers["cache-control"] == "no-store"


def _raw_unicode_request(api_server: ApiServer) -> tuple[int, dict[str, str]]:
    path = "/v1/snapshots/missing?request_id=missing&item_order=0"
    port = int(api_server.base_url.rsplit(":", 1)[1])
    payload = (
        f"GET {path} HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\n"
        f"Authorization: Bearer {'é' * 32}\r\nConnection: close\r\n\r\n"
    ).encode("latin-1")
    with socket.create_connection(("127.0.0.1", port), timeout=5) as connection:
        connection.sendall(payload)
        chunks = []
        while True:
            chunk = connection.recv(4096)
            if not chunk:
                break
            chunks.append(chunk)
    response = b"".join(chunks)
    headers = response.split(b"\r\n\r\n", 1)[0].decode("latin-1").split("\r\n")
    status = int(headers[0].split(" ", 2)[1])
    normalized = {}
    for line in headers[1:]:
        if ":" in line:
            name, value = line.split(":", 1)
            normalized[name.lower()] = value.strip()
    return status, normalized


def _summary_path(snapshot_id: str, request_id: str, item_order: int = 0) -> str:
    return f"/v1/snapshots/{snapshot_id}?{urlencode({'request_id': request_id, 'item_order': item_order})}"


def _evidence_path(snapshot_id: str, slot_id: str, request_id: str) -> str:
    return f"/v1/snapshots/{snapshot_id}/cells/{slot_id}/evidence?{urlencode({'request_id': request_id, 'item_order': 0})}"


def test_loopback_api_auth_summary_evidence_unobserved_and_staleness(
    repo: PostgresRepository,
    api_server: ApiServer,
) -> None:
    request_id, _, projection, _ = _seed_projection(repo, _TENANT_A)
    snapshot_id = _store_snapshot(
        repo, _TENANT_A, request_id, projection, date(2026, 1, 1), date(2026, 1, 2), "UTC"
    )

    path = _summary_path(snapshot_id, request_id)
    status, headers, summary = _request(api_server, path, api_server.token_a)
    assert status == 200
    assert headers["cache-control"] == "no-store"
    assert summary["active_cell_count"] == 2
    assert summary["unknown_time_observation_count"] == 1
    assert summary["unassigned_count"] == 1
    assert "음악을 좋아해." not in json.dumps(summary, ensure_ascii=False)

    evidence_path = _evidence_path(
        snapshot_id,
        "pdm:slot:fixture:preferences:music",
        request_id,
    )
    status, headers, body = _request(api_server, evidence_path, api_server.token_a)
    assert status == 200
    assert headers["cache-control"] == "no-store"
    assert body["status"] == "observed"
    assert [item["evidence_id"] for item in body["evidence"]] == ["E1", "E3"]
    assert all(item["source_role"] == "user" for item in body["evidence"])
    assert all(item["start_offset"] == 0 and item["end_offset"] == 8 for item in body["evidence"])
    assert all(item["text_sha256"] == "1d28ff0ae2e57bbb181e1dd1157cf41d1c82ec17403d6a1e9bcf752d8eb46350" for item in body["evidence"])
    assert all(item["exact_text"] == "음악을 좋아해." for item in body["evidence"])

    unobserved_path = _evidence_path(
        _store_snapshot(
            repo,
            _TENANT_A,
            request_id,
            projection,
            date(2026, 1, 2),
            date(2026, 1, 2),
            "Asia/Seoul",
        ),
        "pdm:slot:fixture:goals_aspirations:career:data-engineering",
        request_id,
    )
    status, headers, body = _request(api_server, unobserved_path, api_server.token_a)
    assert status == 200
    assert headers["cache-control"] == "no-store"
    assert body == {"status": "unobserved", "evidence": []}

    status, headers, _ = _request(api_server, path)
    assert status == 401
    assert headers["cache-control"] == "no-store"
    status, headers, _ = _request(api_server, path, "invalid-token")
    assert status == 401
    assert headers["cache-control"] == "no-store"
    unicode_status, unicode_headers = _raw_unicode_request(api_server)
    assert unicode_status == 401
    assert unicode_headers["cache-control"] == "no-store"

    # Caller-supplied tenant data is ignored; only the token principal selects scope.
    status, _, _ = _request(api_server, path + "&tenant_id=" + _TENANT_B, api_server.token_a)
    assert status == 200
    status, headers, _ = _request(api_server, path, api_server.token_b)
    assert status == 404
    assert headers["cache-control"] == "no-store"

    missing_slot = _evidence_path(snapshot_id, "invalid-slot", request_id)
    status, headers, _ = _request(api_server, missing_slot, api_server.token_a)
    assert status == 404
    assert headers["cache-control"] == "no-store"

    assert repo.delete_request(_TENANT_A, request_id)
    for stale_path in (path, evidence_path):
        status, headers, _ = _request(api_server, stale_path, api_server.token_a)
        assert status == 404
        assert headers["cache-control"] == "no-store"

    source_request, _, source_projection, _ = _seed_projection(repo, _TENANT_A)
    source_snapshot = _store_snapshot(
        repo,
        _TENANT_A,
        source_request,
        source_projection,
        date(2026, 1, 1),
        date(2026, 1, 2),
        "UTC",
    )
    assert repo.delete_source(_TENANT_A, "synthetic:canonical-conversation", "1")
    stale_path = _summary_path(source_snapshot, source_request)
    status, headers, _ = _request(api_server, stale_path, api_server.token_a)
    assert status == 404
    assert headers["cache-control"] == "no-store"


def test_api_returns_empty_snapshot_and_preserves_timezone_dst_bounds(
    repo: PostgresRepository,
    api_server: ApiServer,
) -> None:
    request_id, _, projection, _ = _seed_projection(repo, _TENANT_A)
    cases = (
        (date(2026, 1, 2), date(2026, 1, 2), "Asia/Seoul", "2026-01-01T15:00:00Z", "2026-01-02T15:00:00Z"),
        (date(2026, 3, 8), date(2026, 3, 8), "America/New_York", "2026-03-08T05:00:00Z", "2026-03-09T04:00:00Z"),
        (date(2026, 11, 1), date(2026, 11, 1), "America/New_York", "2026-11-01T04:00:00Z", "2026-11-02T05:00:00Z"),
    )
    for start, end, zone, expected_start, expected_end in cases:
        snapshot_id = _store_snapshot(repo, _TENANT_A, request_id, projection, start, end, zone)
        status, headers, body = _request(
            api_server,
            _summary_path(snapshot_id, request_id),
            api_server.token_a,
        )
        assert status == 200
        assert headers["cache-control"] == "no-store"
        assert body["start_utc"] == expected_start
        assert body["end_utc"] == expected_end
    assert body["status"] == "empty"
    assert body["cell_states"] == []


def test_native_rights_withdrawal_revokes_legacy_snapshot_routes(repo, api_server) -> None:
    request_id = f"native-rights-withdrawal-{uuid4()}"
    relative_path = "tests/storage/fixtures/native_m1_music.json"
    source_file = NATIVE_MUSIC_PATH.read_bytes()
    rights_bytes = NATIVE_RIGHTS_PATH.read_bytes()
    result = import_native_exports(
        [(relative_path, source_file)], export_namespace="eidos-m1-span-rights-v1",
        tenant_id=_TENANT_A, request_id=request_id, repository=repo,
    )
    assert result.request.status == "completed"
    outcome = result.outcomes[0]
    alias_source_sha = outcome.source_sha256
    selection = repo.set_active_import_selection(_TENANT_A, [(request_id, 0)])
    assert selection.generation > 0
    evidence = repo.get_request_evidence(_TENANT_A, request_id, 0)[0]
    repo.index_evidence_span(
        _TENANT_A, request_id, 0, evidence["evidence_id"], embedding_version="e86-rights-test-v1",
        vector=[1.0, 0.0, 0.0], rights_manifest_bytes=rights_bytes,
    )
    projection = seed_historical_snapshot(
        repo, tenant_id=_TENANT_A, request_id=request_id, item_order=0,
        start_date=date(2026, 1, 1), end_date=date(2026, 1, 2), timezone_name="UTC",
    )
    stored_import = repo.get_request_import(_TENANT_A, request_id, 0)
    assert stored_import is not None
    # Model the overlap shape after the snapshot is built: the canonical import
    # digest differs from the request item's exact full-export digest, whose
    # active rights row remains the authority for this alias.
    rights_doc = json.loads(rights_bytes)
    other_export_sha = next(
        item["sha256"] for item in rights_doc["sources"] if "export-a/conversations.json" in item["path"]
    )
    assert other_export_sha != alias_source_sha
    with repo._engine.begin() as connection:
        connection.execute(text("SELECT set_config('eidos.tenant_id',:tenant,true)"), {"tenant": _TENANT_A})
        connection.execute(text(
            "UPDATE eidos_imports SET source_sha256=:import_sha "
            "WHERE tenant_id=:tenant AND import_id=:import_id"
        ), {"import_sha": other_export_sha, "tenant": _TENANT_A,
            "import_id": str(stored_import["import"]["import_id"])})
        assert connection.execute(text(
            "SELECT ri.source_sha256 <> i.source_sha256 FROM eidos_import_request_items ri "
            "JOIN eidos_imports i ON i.tenant_id=ri.tenant_id AND i.import_id=ri.import_id "
            "WHERE ri.tenant_id=:tenant AND ri.request_id=:request AND ri.item_order=0"
        ), {"tenant": _TENANT_A, "request": request_id}).scalar_one()
    snapshot_id = projection.stored_snapshot_id
    slot_id = "pdm:slot:fixture:preferences:music"
    summary_path = _summary_path(snapshot_id, request_id)
    evidence_path = _evidence_path(snapshot_id, slot_id, request_id)
    lineage_path = (
        f"/v1/snapshots/{snapshot_id}/cells/{slot_id}/lineage?"
        + urlencode({"request_id": request_id, "item_order": 0, "evidence_id": evidence["evidence_id"]})
    )
    assert _request(api_server, summary_path, api_server.token_a)[0] == 200
    assert _request(api_server, evidence_path, api_server.token_a)[0] == 200
    assert _request(api_server, lineage_path, api_server.token_a)[0] == 200
    assert _request(api_server, summary_path, api_server.token_b)[0] == 404

    repo.withdraw_native_span_rights(
        _TENANT_A, alias_source_sha, rights_manifest_bytes=rights_bytes,
    )
    assert _request(api_server, summary_path, api_server.token_a)[0] == 404
    assert _request(api_server, evidence_path, api_server.token_a)[0] == 404
    assert _request(api_server, lineage_path, api_server.token_a)[0] == 404
