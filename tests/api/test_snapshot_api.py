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

from native_search_state import seed_native_search_snapshot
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
        "EIDOS_SYNTHETIC_RIGHTS_MANIFEST": str(NATIVE_RIGHTS_PATH),
        "EIDOS_API_PRINCIPALS_JSON": json.dumps(
            {token_a: _TENANT_A, token_b: _TENANT_B}, separators=(",", ":")
        ),
        "PYTHONPATH": os.pathsep.join(filter(None, (str(ROOT / "src"), os.environ.get("PYTHONPATH")))),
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


def _summary_path(snapshot_id: str, request_id: str, item_order: int = 0) -> str:
    return f"/v1/snapshots/{snapshot_id}?{urlencode({'request_id': request_id, 'item_order': item_order})}"


def _evidence_path(snapshot_id: str, slot_id: str, request_id: str) -> str:
    return f"/v1/snapshots/{snapshot_id}/cells/{slot_id}/evidence?{urlencode({'request_id': request_id, 'item_order': 0})}"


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
    projection = seed_native_search_snapshot(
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
