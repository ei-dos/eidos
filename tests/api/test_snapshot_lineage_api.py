from __future__ import annotations

import json
import os
import secrets
import socket
import subprocess
import sys
import time
from datetime import date, datetime, timezone
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import Request, urlopen
from uuid import uuid4

import pytest
from sqlalchemy import create_engine, text

from eidos.hlm import resolve_fixture_candidate
from eidos.api.schemas import SnapshotCellLineageResponse
from eidos.ingestion import parse_document
from eidos.moonphase import aggregate_fixture
from eidos.pdm import observation_from_evidence
from eidos.pdm.crosswalk import (
    CROSSWALK_VERSION,
    MAP_VERSION,
    OBSERVATION_RULE_VERSION,
    project_fixture_crosswalk,
)
from historical_rows import seed_historical_selection
from eidos.storage import PostgresRepository

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests/environment"))
from db_guard import read_env_file, validate_config  # noqa: E402

SOURCE_ID = "synthetic:canonical-conversation"
SOURCE_REVISION = "1"
TENANT_A = f"snapshot-lineage-api-a-{uuid4()}"
TENANT_B = f"snapshot-lineage-api-b-{uuid4()}"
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
    environment = {
        **os.environ,
        "EIDOS_DATABASE_URL": database_url,
        "EIDOS_API_PRINCIPALS_JSON": json.dumps(
            {token_a: TENANT_A, token_b: TENANT_B}, separators=(",", ":")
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
    repository = PostgresRepository(engine)
    yield repository
    for tenant in TENANTS:
        with engine.begin() as connection:
            connection.execute(text("SELECT set_config('eidos.tenant_id', :tenant, true)"), {"tenant": tenant})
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
                connection.execute(text(f"DELETE FROM {table} WHERE tenant_id=:tenant"), {"tenant": tenant})


def _seed_alias(repo: PostgresRepository, tenant: str, intent: str) -> str:
    payload = (ROOT / "tests/fixtures/m1_synthetic.json").read_bytes()
    conversation = parse_document(payload, import_intent=intent)
    request_id = f"lineage-api-request-{uuid4()}"
    repo.prepare_request(tenant, request_id, [payload], import_intents=[intent])
    assert repo.process_request(tenant, request_id, [payload], import_intents=[intent]).status == "completed"
    imported = repo.get_request_import(tenant, request_id, 0)
    assert imported is not None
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
    repo.persist_pdm_projection(
        tenant,
        imported["import"]["import_id"],
        projection,
        map_version=MAP_VERSION,
        crosswalk_version=CROSSWALK_VERSION,
    )
    return request_id


def _lineage_path(snapshot_id: str, request_id: str, evidence_id: str,
                  slot_id: str = "pdm:slot:fixture:preferences:music", item_order: int = 0) -> str:
    params = urlencode({"request_id": request_id, "item_order": item_order, "evidence_id": evidence_id})
    return f"/v1/snapshots/{snapshot_id}/cells/{slot_id}/lineage?{params}"


def _get(api_server, path: str, token: str | None, method: str = "GET"):
    request = Request(api_server["base_url"] + path, method=method)
    if token is not None:
        request.add_header("Authorization", f"Bearer {token}")
    try:
        response = urlopen(request, timeout=5)
    except HTTPError as error:
        response = error
    raw = response.read()
    return response.status, {key.lower(): value for key, value in response.headers.items()}, json.loads(raw) if raw else {}


def test_loopback_delete_one_conversation_item_revokes_only_its_api_aliases(repo, api_server):
    request_id = f"e68-api-multi-{uuid4()}"
    _source_a = SOURCE_ID
    source_b = f"synthetic:e68-api-b-{uuid4()}"
    intent = "e68-api-same-intent"
    payload_a = (ROOT / "tests/fixtures/m1_synthetic.json").read_bytes()
    data_b = json.loads(payload_a)
    data_b["source"]["source_id"] = source_b
    data_b["conversation_id"] = f"e68-api-conversation-b-{uuid4()}"
    payload_b = json.dumps(data_b, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    payloads = [payload_a, payload_b]
    conversations = [parse_document(payload, import_intent=intent) for payload in payloads]
    assert conversations[0].provenance.source_id != conversations[1].provenance.source_id
    assert [message.content_parts for message in conversations[0].messages] == [
        message.content_parts for message in conversations[1].messages
    ]

    repo.prepare_request(TENANT_A, request_id, payloads, import_intents=[intent, intent])
    assert repo.process_request(
        TENANT_A, request_id, payloads, import_intents=[intent, intent]
    ).status == "completed"
    projections = []
    for item_order, conversation in enumerate(conversations):
        imported = repo.get_request_import(TENANT_A, request_id, item_order)
        assert imported is not None
        messages = {message.source_message_id: message for message in conversation.messages}
        observations = tuple(
            observation
            for span in conversation.evidence_spans
            if (observation := observation_from_evidence(
                messages[span.source_message_id], span,
                resolver=resolve_fixture_candidate, observation_id=f"pdm-observation:{conversation.provenance.source_id}:{span.evidence_id}",
                observation_type="direct_user", observation_version=OBSERVATION_RULE_VERSION,
                source_id=conversation.provenance.source_id,
                source_revision=conversation.provenance.source_revision,
            )) is not None
        )
        projection = project_fixture_crosswalk(observations)
        repo.persist_pdm_projection(
            TENANT_A, imported["import"]["import_id"], projection,
            map_version=MAP_VERSION, crosswalk_version=CROSSWALK_VERSION,
        )
        projections.append(projection)
    repo.set_active_import_selection(TENANT_A, [(request_id, 0), (request_id, 1)])
    snapshot_model = aggregate_fixture(
        tuple(item for projection in projections for item in projection.observations),
        tuple(item for projection in projections for item in projection.memberships),
        tuple(item for projection in projections for item in projection.unassigned),
        selection_version="pdm-selection:m2-fixture:v0.1.0",
        start_utc=datetime(2026, 1, 1, tzinfo=timezone.utc),
        end_utc=datetime(2026, 1, 2, tzinfo=timezone.utc),
    )
    snapshot = repo.persist_moonphase_snapshot(TENANT_A, snapshot_model, [(request_id, 0), (request_id, 1)])

    def status_path(order: int) -> str:
        return f"/v1/requests/{request_id}/items/{order}/status"

    def snapshot_path(order: int, snapshot_id: str = snapshot.stored_snapshot_id) -> str:
        return f"/v1/snapshots/{snapshot_id}?" + urlencode({"request_id": request_id, "item_order": order})

    def evidence_path(order: int, snapshot_id: str = snapshot.stored_snapshot_id) -> str:
        return (f"/v1/snapshots/{snapshot_id}/cells/pdm:slot:fixture:preferences:music/evidence?"
                + urlencode({"request_id": request_id, "item_order": order}))

    def search_path(order: int) -> str:
        provenance = conversations[order].provenance
        return "/v1/evidence/music-preference?" + urlencode({
            "request_id": request_id, "item_order": order,
            "source_id": provenance.source_id, "source_revision": provenance.source_revision,
            "source_sha256": provenance.source_sha256_utf8,
        })

    delete_path = f"/v1/requests/{request_id}/items/0"
    assert _get(api_server, status_path(0), api_server["token_a"])[0] == 200
    assert _get(api_server, status_path(1), api_server["token_a"])[0] == 200
    assert _get(api_server, snapshot_path(0), api_server["token_a"])[0] == 200
    assert _get(api_server, evidence_path(0), api_server["token_a"])[0] == 200
    assert _get(api_server, _lineage_path(snapshot.stored_snapshot_id, request_id, "E1", item_order=0),
                api_server["token_a"])[0] == 200
    assert _get(api_server, search_path(0), api_server["token_a"])[0] == 200
    assert _get(api_server, delete_path, None, method="DELETE")[0] == 401
    assert _get(api_server, delete_path, api_server["token_b"], method="DELETE")[0] == 404
    assert _get(api_server, f"/v1/requests/{request_id}/items/99", api_server["token_a"],
                method="DELETE")[0] == 404
    assert _get(api_server, status_path(1), api_server["token_a"])[0] == 200

    deleted, headers, _ = _get(api_server, delete_path, api_server["token_a"], method="DELETE")
    assert deleted == 204 and headers["cache-control"] == "no-store"
    assert _get(api_server, delete_path, api_server["token_a"], method="DELETE")[0] == 404
    assert _get(api_server, status_path(0), api_server["token_a"])[0] == 404
    assert _get(api_server, snapshot_path(0), api_server["token_a"])[0] == 404
    assert _get(api_server, evidence_path(0), api_server["token_a"])[0] == 404
    assert _get(api_server, _lineage_path(snapshot.stored_snapshot_id, request_id, "E1", item_order=0),
                api_server["token_a"])[0] == 404
    assert _get(api_server, search_path(0), api_server["token_a"])[0] == 404
    assert _get(api_server, status_path(1), api_server["token_a"])[0] == 200
    refreshed_model = aggregate_fixture(
        projections[1].observations, projections[1].memberships, projections[1].unassigned,
        selection_version="pdm-selection:m2-fixture:v0.1.0",
        start_utc=datetime(2026, 1, 1, tzinfo=timezone.utc),
        end_utc=datetime(2026, 1, 2, tzinfo=timezone.utc),
    )
    refreshed = repo.persist_moonphase_snapshot(TENANT_A, refreshed_model, [(request_id, 1)])
    assert _get(api_server, snapshot_path(1, refreshed.stored_snapshot_id), api_server["token_a"])[0] == 200
    assert _get(api_server, evidence_path(1, refreshed.stored_snapshot_id), api_server["token_a"])[0] == 200
    assert _get(api_server, _lineage_path(refreshed.stored_snapshot_id, request_id, "E1", item_order=1),
                api_server["token_a"])[0] == 200


def test_loopback_snapshot_cell_lineage_auth_versions_staleness_and_disclosure(
    repo: PostgresRepository,
    api_server,
) -> None:
    request_a = _seed_alias(repo, TENANT_A, "development")
    request_b = _seed_alias(repo, TENANT_A, "import-retry")
    repo.set_active_import_selection(TENANT_A, [(request_a, 0), (request_b, 0)])
    snapshot = seed_historical_selection(
        repo,
        tenant_id=TENANT_A,
        start_date=date(2026, 1, 1),
        end_date=date(2026, 1, 2),
        timezone_name="Asia/Seoul",
    )
    path = _lineage_path(snapshot.stored_snapshot_id, request_b, "E1")

    expected = repo.get_snapshot_cell_lineage(
        TENANT_A,
        snapshot.stored_snapshot_id,
        request_b,
        0,
        "pdm:slot:fixture:preferences:music",
        "E1",
    )
    assert expected is not None
    status, headers, body = _get(api_server, path, api_server["token_a"])
    assert status == 200
    assert headers["cache-control"] == "no-store"
    assert body == json.loads(SnapshotCellLineageResponse(**expected).model_dump_json())
    assert "음악을 좋아해." not in json.dumps(body, ensure_ascii=False)
    assert body["snapshot"]["active_selection_generation"] == snapshot.generation
    assert {alias["request_id"] for alias in body["snapshot"]["active_aliases"]} == {request_a, request_b}
    assert body["hlm"]["decision"] == "mapped"
    assert body["hlm"]["concept_id"] == "hlm:concept:preference:music"
    assert body["pdm"]["membership_reason"] == "fixture_direct_support"

    status, headers, _ = _get(api_server, path, None)
    assert status == 401 and headers["cache-control"] == "no-store"
    status, headers, _ = _get(api_server, path, "invalid-token")
    assert status == 401 and headers["cache-control"] == "no-store"
    status, headers, _ = _get(api_server, path, api_server["token_b"])
    assert status == 404 and headers["cache-control"] == "no-store"
    status, headers, _ = _get(api_server, _lineage_path(snapshot.stored_snapshot_id, request_b, "E6"), api_server["token_a"])
    assert status == 404 and headers["cache-control"] == "no-store"
    status, headers, _ = _get(
        api_server,
        _lineage_path(
            snapshot.stored_snapshot_id,
            request_b,
            "E1",
            "pdm:slot:fixture:goals_aspirations:career:data-engineering",
        ),
        api_server["token_a"],
    )
    assert status == 404 and headers["cache-control"] == "no-store"

    repo.set_active_import_selection(TENANT_A, [(request_b, 0)])
    status, headers, _ = _get(api_server, path, api_server["token_a"])
    assert status == 404 and headers["cache-control"] == "no-store"
    repo.set_active_import_selection(TENANT_A, [(request_a, 0), (request_b, 0)])
    status, headers, _ = _get(api_server, path, api_server["token_a"])
    assert status == 404 and headers["cache-control"] == "no-store"

    assert repo.delete_source(TENANT_A, SOURCE_ID, SOURCE_REVISION)
    status, headers, _ = _get(api_server, path, api_server["token_a"])
    assert status == 404 and headers["cache-control"] == "no-store"


def test_loopback_snapshot_lineage_rejects_unobserved_cell_and_missing_parameters(
    repo: PostgresRepository,
    api_server,
) -> None:
    request_a = _seed_alias(repo, TENANT_A, "development")
    request_b = _seed_alias(repo, TENANT_A, "import-retry")
    repo.set_active_import_selection(TENANT_A, [(request_a, 0), (request_b, 0)])
    snapshot = seed_historical_selection(
        repo,
        tenant_id=TENANT_A,
        start_date=date(2026, 1, 10),
        end_date=date(2026, 1, 10),
        timezone_name="UTC",
    )
    status, headers, _ = _get(
        api_server,
        _lineage_path(snapshot.stored_snapshot_id, request_b, "E1"),
        api_server["token_a"],
    )
    assert status == 404 and headers["cache-control"] == "no-store"
    params = urlencode({"request_id": request_b, "item_order": 0})
    path_without_evidence = (
        f"/v1/snapshots/{snapshot.stored_snapshot_id}/cells/"
        f"pdm:slot:fixture:preferences:music/lineage?{params}"
    )
    status, headers, _ = _get(api_server, path_without_evidence, api_server["token_a"])
    assert status == 422 and headers["cache-control"] == "no-store"
