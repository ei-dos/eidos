from __future__ import annotations

import base64
import hashlib
import importlib
import json
import os
import secrets
import socket
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from threading import Event, Thread
from urllib.error import HTTPError
from urllib.parse import quote, urlencode
from urllib.request import Request, urlopen
from uuid import uuid4

import pytest
import uvicorn
from sqlalchemy import create_engine, text

from eidos.storage import PostgresRepository

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests/environment"))
from db_guard import read_env_file, validate_config  # noqa: E402
from e92_source import authored_control_export  # noqa: E402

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


def _current_fixture(repo, server, monkeypatch):
    from eidos import application
    from eidos.application import projection
    from eidos.pdm.approved_bridge import APPROVED_MEANING_ID
    from eidos.storage.meaning_vectors import MeaningVectorSearchHit
    source, manifest = authored_control_export()
    req = f"current-projection-{uuid4()}"
    result = application.import_native_exports(
        [("e92-control-preference.json", source)], export_namespace="current-native-test",
        tenant_id=_TENANT_A, request_id=req, repository=repo,
        import_intent="eidos-v07-m5-control-preference")
    assert result.request.status == "completed"
    selection = repo.set_active_import_selection(_TENANT_A, [(req, 0)])
    class Model:
        def embed(self, _text):
            return (1.0,) + (0.0,) * 1023
    model = Model()
    monkeypatch.setitem(server.app.state._state, "qwen_embedder", model)
    monkeypatch.setitem(server.app.state._state, "synthetic_rights_manifest", manifest)
    # V5 retrieves candidates through the reusable, axis-scoped searcher.
    # Keep the candidate deterministic without invoking a model or requiring
    # the complete production vector catalog in the disposable test DB.
    def search_control(_self, query_vector, *, top_k, allowed_axes, min_similarity):
        assert len(query_vector) == 1024
        assert 1 <= top_k <= 100
        if "preferences" not in allowed_axes or .87 < min_similarity:
            return ()
        return (MeaningVectorSearchHit(APPROVED_MEANING_ID, .87),)

    monkeypatch.setattr(projection.ApprovedMeaningVectorSearcher, "search", search_control)
    return req, {"conversation_choice":1,"selection_generation":selection.generation,
        "start_date":"2026-01-06","end_date":"2026-01-06","timezone_name":"UTC"}, model


def test_current_native_period_projection_replay_and_dates(repo, api_server, monkeypatch):
    req, payload, _ = _current_fixture(repo, api_server, monkeypatch)
    first_status, _, first = _post(api_server, payload, api_server.token_a)
    assert first_status == 200 and first["summary"]["active_cell_count"] == 1
    assert first["replayed"] is False
    second_status, _, second = _post(api_server, payload, api_server.token_a)
    assert second_status == 200 and second["replayed"] is True
    assert second["stored_snapshot_id"] == first["stored_snapshot_id"]
    assert second["summary"] == first["summary"]
    dst_status, _, dst = _post(api_server, {**payload, "start_date":"2026-03-08", "end_date":"2026-03-08",
        "timezone_name":"America/New_York"}, api_server.token_a)
    assert dst_status == 200 and dst["summary"]["active_cell_count"] == 0
    assert dst["summary"]["start_utc"].startswith("2026-03-08T05:00:00")
    assert dst["summary"]["end_utc"].startswith("2026-03-09T04:00:00")


def test_current_native_auth_selection_and_retired_write_contract(repo, api_server, monkeypatch):
    req, valid, _ = _current_fixture(repo, api_server, monkeypatch)
    for token, expected in ((None,401),(api_server.token_b,404)):
        status, headers, _ = _post(api_server, valid, token)
        assert status == expected and headers["cache-control"] == "no-store"
    for invalid in ({**valid,"start_date":"2026-02-30"},
        {**valid,"end_date":"2026-01-05"}, {**valid,"timezone_name":"Mars/Olympus"},
        {"request_id":req,"item_order":0,"start_date":"2026-01-06","end_date":"2026-01-06","timezone_name":"UTC"}):
        status, headers, _ = _post(api_server, invalid, api_server.token_a)
        assert status == 422 and headers["cache-control"] == "no-store"
    status, _, result = _post(api_server, valid, api_server.token_a)
    assert status == 200
    stale_path = "/v1/snapshots/" + result["stored_snapshot_id"] + "?" + urlencode({"request_id":req,"item_order":0})
    from eidos.application import delete_import_request_item
    assert delete_import_request_item(repo, tenant_id=_TENANT_A, request_id=req,item_order=0)
    status, headers, _ = _post(api_server, valid, api_server.token_a)
    assert status == 404 and headers["cache-control"] == "no-store"
    status, headers, _ = _get(api_server, stale_path, api_server.token_a)
    assert status == 404 and headers["cache-control"] == "no-store"


def test_current_native_delete_race_does_not_publish_snapshot(repo, engine, api_server, monkeypatch):
    req, payload, model = _current_fixture(repo, api_server, monkeypatch)
    entered, release = Event(), Event()
    real_embed = model.embed
    def pause(text):
        entered.set()
        assert release.wait(timeout=8)
        return real_embed(text)
    monkeypatch.setattr(model,"embed",pause)
    from eidos.application import delete_import_request_item
    with ThreadPoolExecutor(max_workers=1) as workers:
        future = workers.submit(_post, api_server, payload, api_server.token_a)
        assert entered.wait(timeout=8)
        assert delete_import_request_item(repo,tenant_id=_TENANT_A,request_id=req,item_order=0)
        release.set()
        status,headers,_ = future.result(timeout=15)
    assert status == 404 and headers["cache-control"] == "no-store"
    with engine.begin() as connection:
        connection.execute(text("SELECT set_config('eidos.tenant_id', :tenant, true)"), {"tenant":_TENANT_A})
        assert connection.execute(text("SELECT count(*) FROM eidos_moonphase_snapshots WHERE tenant_id=:tenant"),{"tenant":_TENANT_A}).scalar_one()==0


def test_current_native_rejects_altered_evidence_and_source_before_projection(repo, engine, api_server, monkeypatch):
    from copy import deepcopy
    req, payload, model = _current_fixture(repo, api_server, monkeypatch)
    original = repo.get_request_import(_TENANT_A, req, 0)
    assert original is not None
    service_repo = api_server.app.state.repository
    original_get = service_repo.get_request_import
    variants = ("text", "role", "part_id", "part_type", "offset", "digest", "source")
    def forbidden(_text):
        raise AssertionError("corrupt evidence reached the model")
    monkeypatch.setattr(model, "embed", forbidden)
    for variant in variants:
        altered = deepcopy(original)
        if variant == "text": altered["messages"][0]["text_content"] = "corrupted"
        elif variant == "role": altered["messages"][0]["role"] = "assistant"
        elif variant == "part_id": altered["messages"][0]["content_part_id"] = "incorrect-part"
        elif variant == "part_type": altered["messages"][0]["part_type"] = "markdown"
        elif variant == "offset": altered["evidence"][0]["start_offset"] = 1
        elif variant == "digest": altered["evidence"][0]["text_sha256"] = "0" * 64
        else: altered["import"]["source_id"] = "chatgpt-native:forged-source"
        monkeypatch.setattr(service_repo, "get_request_import",
            lambda tenant,request,item,*,row=altered: row if request==req else original_get(tenant,request,item))
        status, headers, _ = _post(api_server, payload, api_server.token_a)
        assert status in (404,422), variant
        assert headers["cache-control"] == "no-store"
    monkeypatch.setattr(service_repo, "get_request_import", original_get)
    with engine.begin() as connection:
        connection.execute(text("SELECT set_config('eidos.tenant_id', :tenant, true)"), {"tenant":_TENANT_A})
        assert connection.execute(text("SELECT count(*) FROM eidos_moonphase_snapshots WHERE tenant_id=:tenant"),{"tenant":_TENANT_A}).scalar_one()==0


def test_current_native_snapshot_evidence_read_delete_race(repo, api_server, monkeypatch):
    from threading import Barrier
    from eidos.application import delete_import_request_item
    from eidos.pdm.approved_bridge import APPROVED_MEANING_ID

    req, payload, _ = _current_fixture(repo, api_server, monkeypatch)
    status, _, projected = _post(api_server, payload, api_server.token_a)
    assert status == 200
    stored_id = projected["stored_snapshot_id"]
    barrier = Barrier(2)
    def read():
        barrier.wait(timeout=5)
        return repo.get_snapshot_cell_evidence(_TENANT_A, stored_id, req, 0, APPROVED_MEANING_ID)
    def delete():
        barrier.wait(timeout=5)
        return delete_import_request_item(repo, tenant_id=_TENANT_A, request_id=req, item_order=0)
    with ThreadPoolExecutor(max_workers=2) as pool:
        reading = pool.submit(read)
        deleting = pool.submit(delete)
        evidence = reading.result(timeout=10)
        assert deleting.result(timeout=10)
    if evidence is not None:
        assert [row["exact_text"] for row in evidence] == ["저는 순서를 조절할 수 있어서 이 방식이 좋아요."]
    assert repo.get_snapshot_cell_evidence(_TENANT_A, stored_id, req, 0, APPROVED_MEANING_ID) is None
    assert repo.get_moonphase_snapshot(_TENANT_A, stored_id, req, 0) is None


def test_selected_native_entry_and_shared_rights_policy_fail_closed_without_database():
    from eidos import application

    _source, manifest = authored_control_export()
    provenance = {
        "source_sha256": application.E92_SOURCE_SHA256,
        "source_locator": application.E92_SOURCE_FILENAME + "#/0",
    }
    assert callable(application.project_selected_native)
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
    from eidos.hlm.embedding import LocalQwenEmbedding, MODEL_REVISION
    from eidos.pdm.approved_bridge import APPROVED_MEANING_ID
    from eidos.pdm.meaning_catalog import load_approved_catalog
    from eidos.storage.meaning_vectors import (
        MeaningVectorSearchHit,
        sync_approved_meaning_vectors,
    )

    source_bytes, rights_manifest = authored_control_export()
    monkeypatch.setitem(api_server.app.state._state, "synthetic_rights_manifest", rights_manifest)

    model_calls = []
    class StructuralQwenStub:
        def embed(self, _text: str) -> tuple[float, ...]:
            model_calls.append(_text)
            return (1.0,) + (0.0,) * 1023

    catalog = load_approved_catalog(ROOT / "docs/ontology/base-meanings")
    if candidate_mode == "structural-stub":
        monkeypatch.setitem(api_server.app.state._state, "qwen_embedder", StructuralQwenStub())
        from eidos.application import projection
        monkeypatch.setattr(
            projection,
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
    assert projected["summary"]["crosswalk_version"] == "pdm-crosswalk:approved-catalog-explicit:v1"
    positive_status = repo.get_request_item_status(_TENANT_A, request_id, 0)
    assert positive_status is not None and positive_status.import_id is not None
    persisted_projection = repo.get_pdm_projection(
        _TENANT_A, positive_status.import_id,
        map_version=catalog.map_version,
        crosswalk_version="pdm-crosswalk:approved-catalog-explicit:v1",
    )
    assert persisted_projection is not None and len(persisted_projection.memberships) == 1
    assert persisted_projection.memberships[0].cosine_similarity is not None
    assert persisted_projection.memberships[0].model_revision == MODEL_REVISION
    assert persisted_projection.memberships[0].rule_sha256
    stored_snapshot = repo.get_moonphase_snapshot(
        _TENANT_A, projected["stored_snapshot_id"], request_id, 0,
    )
    assert stored_snapshot is not None and stored_snapshot.cell_states[0].slot_id == APPROVED_MEANING_ID
    evidence_id = stored_snapshot.cell_states[0].evidence_ids[0]
    lineage = repo.get_snapshot_cell_lineage(_TENANT_A, projected["stored_snapshot_id"], request_id, 0,
                                            APPROVED_MEANING_ID,evidence_id)
    assert lineage is not None
    assert lineage["pdm"]["membership_reason"] == "supported_hlm_with_similarity_candidate"
    assert lineage["pdm"]["cosine_similarity"] == persisted_projection.memberships[0].cosine_similarity
    assert lineage["pdm"]["model_revision"] == MODEL_REVISION
    assert cells[APPROVED_MEANING_ID]["display_brightness"] == 50
    assert lineage["evidence"]["text_sha256"] == hashlib.sha256("저는 순서를 조절할 수 있어서 이 방식이 좋아요.".encode()).hexdigest()
    assert repo.get_snapshot_cell_lineage(_TENANT_B, projected["stored_snapshot_id"], request_id, 0,
                                           APPROVED_MEANING_ID,evidence_id) is None
    assert repo.get_snapshot_cell_evidence(_TENANT_B, projected["stored_snapshot_id"], request_id, 0,
                                           APPROVED_MEANING_ID) is None
    current_path = "/v1/moonphase/current?" + urlencode({
        "conversation_choice": 1, "selection_generation": selection.generation,
    })
    current_status, current_headers, current_body = _demo_json(
        api_server, current_path, demo_cookie,
    )
    assert current_status == 200 and current_headers["cache-control"] == "no-store", current_body
    assert current_body["active_cell_count"] == 1
    assert current_body["cell_states"][0]["slot_id"] == APPROVED_MEANING_ID
    from eidos.pdm.meaning_catalog import EXPECTED_AXES
    profiles = current_body["profiles"]
    assert len(profiles) == 12
    assert tuple(item["axis_id"] for item in profiles) == (
        "preferences", *(axis for axis in EXPECTED_AXES if axis != "preferences"),
    )
    assert profiles[0]["active"] is True
    assert all(item["active"] is False for item in profiles[1:])
    geometry_status, geometry_headers, geometry = _demo_json(
        api_server, "/v1/moonphase/geometry", demo_cookie,
    )
    assert geometry_status == 200 and geometry_headers["cache-control"] == "no-store", geometry
    assert geometry["geometry_version"] == current_body["geometry_version"]
    assert len(geometry["slots"]) == 10_800
    assert len({item["slot_id"] for item in geometry["slots"]}) == 10_800
    geometry_unauthenticated, geometry_unauth_headers, _ = _demo_json(
        api_server, "/v1/moonphase/geometry", "",
    )
    assert geometry_unauthenticated == 401
    assert geometry_unauth_headers["cache-control"] == "no-store"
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
    # Revocation of the active source policy denies the existing visible
    # summary and exact evidence, not only a subsequent projection attempt.
    monkeypatch.setitem(api_server.app.state._state,"synthetic_rights_manifest",b"revoked")
    assert _demo_json(api_server,current_path,demo_cookie)[0]==404
    assert _demo_json(api_server,"/v1/moonphase/current/cells/"+quote(APPROVED_MEANING_ID,safe="")
        +"?"+urlencode({"conversation_choice":1,"selection_generation":selection.generation}),demo_cookie)[0]==404
    monkeypatch.setitem(api_server.app.state._state,"synthetic_rights_manifest",rights_manifest)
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

    previous_model_calls = len(model_calls)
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
            crosswalk_version="pdm-crosswalk:approved-catalog-explicit:v1",
        )
        assert abstained_projection is not None
        assert abstained_projection.memberships == ()
        assert len(abstained_projection.unassigned) == 1
    if candidate_mode == "structural-stub":
        assert previous_model_calls == 2 and len(model_calls) == previous_model_calls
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
    assert deleted.status == 404
    assert application.delete_import_request_item(
        repo, tenant_id=_TENANT_A, request_id=request_id, item_order=3,
    )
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
    assert deleted_positive.status == 404
    assert application.delete_import_request_item(
        repo, tenant_id=_TENANT_A, request_id=request_id, item_order=0,
    )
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

    _source, manifest = authored_control_export()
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
