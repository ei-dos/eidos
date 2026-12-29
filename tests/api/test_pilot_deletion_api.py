import hashlib
import json
from pathlib import Path
from uuid import NAMESPACE_URL, uuid4, uuid5
from urllib.parse import urlsplit

from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text

from eidos.api.dependencies import _repository
from eidos.api.auth import Principal, current_principal
from eidos.api.routes.ingestion import register_import_routes
from eidos.api.routes.pilot_deletion import register_pilot_deletion_routes
from eidos.ingestion.native import parse_native_exports
from eidos.storage.pilot_deletion import DeletionFileTarget, DeletionImpactPreview
from eidos.storage.external_deletion_ledger import ExternalDeletionLedger
from eidos.storage import NativeRequestItem, PostgresRepository
from eidos.storage.pilot_identity import APPROVED_PILOT_PROFILE_ID, PilotPrincipal

_TENANT = "eidos-v08-user-synthetic-a"
_SESSION = "synthetic-issued-session-token"
_A_SHA = "a" * 64
_B_SHA = "b" * 64


def _file_id(tenant_id: str, digest: str) -> str:
    return uuid5(NAMESPACE_URL, f"eidos-pilot-deletion-file-v1:{tenant_id}:{digest}").hex


class _IdentityStore:
    def __init__(self, principal: PilotPrincipal | None):
        self.principal = principal

    def resolve_session(self, token: str):
        return self.principal if token == _SESSION else None


class _Repository:
    def __init__(self):
        self.files = [
            DeletionFileTarget(_A_SHA, "imports/first-export.json#/0"),
            DeletionFileTarget(_B_SHA, "imports/second-export.json#/0"),
        ]
        self.generation = "1" * 64
        self.tenant_calls = []
        self.deleted = []

    def list_pilot_deletion_files(self, tenant_id: str):
        self.tenant_calls.append(("list", tenant_id))
        return tuple(self.files)

    def preview_file_deletion(self, tenant_id: str, *, source_sha256: str):
        self.tenant_calls.append(("preview_file", tenant_id))
        if source_sha256 not in {item.source_sha256 for item in self.files}:
            return None
        return _preview("file", 1, self.generation)

    def preview_all_data_deletion(self, tenant_id: str):
        self.tenant_calls.append(("preview_all", tenant_id))
        return _preview("all_data", len(self.files), self.generation)

    def confirm_file_deletion(self, tenant_id: str, *, source_sha256: str,
                              expected_generation: str):
        self.tenant_calls.append(("confirm_file", tenant_id))
        if (expected_generation != self.generation
                or source_sha256 not in {item.source_sha256 for item in self.files}):
            return False
        self.files = [item for item in self.files if item.source_sha256 != source_sha256]
        self.deleted.append(source_sha256)
        self.generation = "2" * 64
        return True

    def confirm_all_data_deletion(self, tenant_id: str, *, expected_generation: str):
        self.tenant_calls.append(("confirm_all", tenant_id))
        if expected_generation != self.generation:
            return False
        self.deleted.extend(item.source_sha256 for item in self.files)
        self.files.clear()
        self.generation = "3" * 64
        return True


def _preview(scope: str, file_count: int, generation: str) -> DeletionImpactPreview:
    return DeletionImpactPreview(
        scope=scope, file_count=file_count, request_count=file_count,
        request_item_count=file_count, import_count=file_count,
        retained_import_count=0, quarantine_count=0, active_item_count=file_count,
        job_count=0, pending_outbox_count=0, confirmation_generation=generation,
    )


def _app(principal: PilotPrincipal | None = None):
    app = FastAPI()
    app.state.pilot_identity_store = _IdentityStore(principal or PilotPrincipal(
        session_id=uuid5(NAMESPACE_URL, "synthetic-session"),
        tenant_id=_TENANT, user_id="issued-user-a",
        profile_id=APPROVED_PILOT_PROFILE_ID, role="user",
    ))
    repository = _Repository()
    app.state.repository = repository
    register_pilot_deletion_routes(app)
    app.dependency_overrides[_repository] = lambda: repository
    return app, repository


def _e103_database_url() -> str:
    root = Path(__file__).resolve().parents[2]
    env_path = next(
        (base / ".runtime/eidos-103-synthetic-pg/.env"
         for base in (root, *root.parents)
         if (base / ".runtime/eidos-103-synthetic-pg/.env").is_file()),
        None,
    )
    if env_path is None:
        raise RuntimeError("E103 disposable database config is unavailable")
    values = {}
    for line in env_path.read_text(encoding="utf-8").splitlines():
        if not line or line.lstrip().startswith("#"):
            continue
        key, separator, value = line.partition("=")
        if separator:
            values[key.strip()] = value.strip()
    url = values.get("EIDOS_DATABASE_URL", "")
    parsed = urlsplit(url)
    if (values.get("EIDOS_DB_NAME") != "eidos_m7_e103_test"
            or values.get("EIDOS_DB_USER") != "eidos_m7_e103_app"
            or values.get("EIDOS_DB_PORT") != "55442"
            or parsed.scheme != "postgresql" or parsed.hostname != "127.0.0.1"
            or parsed.port != 55442 or parsed.path != "/eidos_m7_e103_test"
            or parsed.username != "eidos_m7_e103_app"):
        raise RuntimeError("E103 disposable database identity did not match its fixed local target")
    return url.replace("postgresql://", "postgresql+psycopg://", 1)


def _native_items(exports: list[tuple[str, bytes]]) -> tuple[NativeRequestItem, ...]:
    batch = parse_native_exports(
        exports,
        export_namespace="eidos-103-api-file-deletion",
        import_intent="eidos-103-api-file-delete-regression",
    )
    items = []
    for order, outcome in enumerate(batch.outcomes):
        conversation = outcome.conversation
        assert conversation is not None
        provenance = conversation.provenance
        items.append(NativeRequestItem(
            item_order=order,
            disposition=outcome.status,
            source_id=outcome.source_id,
            source_revision=outcome.source_revision,
            source_sha256=outcome.source_sha256_utf8,
            source_locator=outcome.source_locator,
            import_intent=provenance.import_intent,
            parser_version=provenance.parser_version,
            contract_version=provenance.contract_version,
            conversation=conversation,
        ))
    return tuple(items)


def _headers(origin: str = "http://127.0.0.1:8765") -> dict[str, str]:
    return {"Cookie": f"eidos_pilot_session={_SESSION}", "Origin": origin}


def test_issued_user_lists_and_previews_only_owned_files():
    app, repository = _app()
    file_a = _file_id(_TENANT, _A_SHA)
    foreign_file = _file_id("eidos-v08-user-synthetic-b", "c" * 64)
    with TestClient(app, base_url="http://127.0.0.1:8765", client=("127.0.0.1", 54321)) as client:
        files = client.get("/v1/pilot/deletion/files", headers=_headers())
        assert files.status_code == 200, files.text
        assert [entry["display_name"] for entry in files.json()["files"]] == [
            "first-export.json", "second-export.json",
        ]
        assert not any(value in files.text for value in (_A_SHA, _B_SHA, "imports/"))

        preview = client.post(
            f"/v1/pilot/deletion/files/{file_a}/preview", headers=_headers(),
        )
        assert preview.status_code == 200, preview.text
        assert preview.json()["scope"] == "file"
        assert preview.json()["confirmation_generation"] == "1" * 64
        assert "source_sha256" not in preview.json()

        foreign = client.post(
            f"/v1/pilot/deletion/files/{foreign_file}/preview", headers=_headers(),
        )
        assert foreign.status_code == 404
        off_origin = client.post(
            f"/v1/pilot/deletion/files/{file_a}/preview",
            headers=_headers("https://foreign.example"),
        )
        assert off_origin.status_code == 403
        all_data = client.post("/v1/pilot/deletion/all-data/preview", headers=_headers())
        assert all_data.status_code == 200 and all_data.json()["scope"] == "all_data"
        extra_tenant = client.post(
            f"/v1/pilot/deletion/files/{file_a}/confirm",
            headers=_headers(),
            json={"confirmation_generation": "1" * 64, "tenant_id": "foreign"},
        )
        assert extra_tenant.status_code == 422
    assert repository.tenant_calls
    assert all(tenant == _TENANT for _, tenant in repository.tenant_calls)


def test_public_item_delete_is_absent_while_file_delete_remains_available():
    app, repository = _app()
    repository.get_request = lambda tenant_id, request_id: {
        "items": [{"item_order": 0, "source_id": "legacy-synthetic-item",
                   "item_status": "accepted"}],
    }
    repository.delete_request_item = lambda tenant_id, request_id, item_order: True
    register_import_routes(app)
    app.dependency_overrides[current_principal] = lambda: Principal(tenant_id=_TENANT)
    file_a = _file_id(_TENANT, _A_SHA)
    headers = _headers()
    with TestClient(app, base_url="http://127.0.0.1:8765",
                    client=("127.0.0.1", 54321)) as client:
        item_delete = client.delete(
            "/v1/requests/synthetic-request/items/0",
            headers={"Authorization": "Bearer synthetic-authorized-test-token"},
        )
        # The individual-item path is absent; file deletion remains the supported scope.
        assert item_delete.status_code == 404

        preview = client.post(
            f"/v1/pilot/deletion/files/{file_a}/preview", headers=headers,
        )
        assert preview.status_code == 200, preview.text
        confirmed = client.post(
            f"/v1/pilot/deletion/files/{file_a}/confirm", headers=headers,
            json={"confirmation_generation": preview.json()["confirmation_generation"]},
        )
        assert confirmed.status_code == 204


def test_file_and_all_data_confirmation_reject_stale_preview_and_preserve_other_file():
    app, repository = _app()
    from types import SimpleNamespace
    evicted=[]
    app.state.animal_observation_detail_service=SimpleNamespace(invalidate_tenant=lambda tenant:evicted.append(tenant))
    file_a = _file_id(_TENANT, _A_SHA)
    headers = _headers()
    with TestClient(app, base_url="http://127.0.0.1:8765", client=("127.0.0.1", 54321)) as client:
        preview = client.post(f"/v1/pilot/deletion/files/{file_a}/preview", headers=headers)
        assert preview.status_code == 200
        generation = preview.json()["confirmation_generation"]

        repository.generation = "9" * 64
        stale = client.post(
            f"/v1/pilot/deletion/files/{file_a}/confirm", headers=headers,
            json={"confirmation_generation": generation},
        )
        assert stale.status_code == 409 and not repository.deleted
        assert not evicted

        fresh = client.post(f"/v1/pilot/deletion/files/{file_a}/preview", headers=headers)
        confirmed = client.post(
            f"/v1/pilot/deletion/files/{file_a}/confirm", headers=headers,
            json={"confirmation_generation": fresh.json()["confirmation_generation"]},
        )
        assert confirmed.status_code == 204
        remaining = client.get("/v1/pilot/deletion/files", headers=headers)
        assert [entry["file_id"] for entry in remaining.json()["files"]] == [
            _file_id(_TENANT, _B_SHA),
        ]
        assert repository.deleted == [_A_SHA]
        assert evicted == [_TENANT]

        all_data = client.post("/v1/pilot/deletion/all-data/preview", headers=headers)
        all_confirmed = client.post(
            "/v1/pilot/deletion/all-data/confirm", headers=headers,
            json={"confirmation_generation": all_data.json()["confirmation_generation"]},
        )
        assert all_confirmed.status_code == 204
        assert client.get("/v1/pilot/deletion/files", headers=headers).json()["files"] == []
        assert repository.deleted == [_A_SHA, _B_SHA]
        assert evicted == [_TENANT, _TENANT]


def test_stale_session_and_non_user_role_are_denied():
    app, _ = _app()
    app.state.pilot_identity_store.principal = None
    with TestClient(app, base_url="http://127.0.0.1:8765", client=("127.0.0.1", 54321)) as client:
        assert client.get("/v1/pilot/deletion/files", headers=_headers()).status_code == 401

    admin = PilotPrincipal(
        session_id=uuid5(NAMESPACE_URL, "synthetic-admin"),
        tenant_id=_TENANT, user_id="developer-admin",
        profile_id=APPROVED_PILOT_PROFILE_ID, role="developer_admin",
    )
    app, _ = _app(admin)
    with TestClient(app, base_url="http://127.0.0.1:8765", client=("127.0.0.1", 54321)) as client:
        assert client.get("/v1/pilot/deletion/files", headers=_headers()).status_code == 403


def test_guarded_postgres_api_delete_of_a_preserves_overlapping_b(tmp_path, monkeypatch):
    external_ledger = tmp_path / "e103-api-deletion-ledger.json"
    ExternalDeletionLedger(external_ledger).initialize()
    monkeypatch.setenv("EIDOS_DELETION_LEDGER_PATH", str(external_ledger))
    engine = create_engine(_e103_database_url(), pool_pre_ping=True)
    tenant_id = f"e103-api-delete-{uuid4().hex}"
    request_id = f"e103-api-overlap-{uuid4().hex}"
    fixture_root = Path(__file__).resolve().parents[1] / "ingestion/fixtures/native_chatgpt"
    raw_a = json.loads((fixture_root / "export-a/conversations.json").read_bytes())[0]
    raw_b = json.loads((fixture_root / "export-b/conversations.json").read_bytes())[0]
    payload_a = json.dumps([raw_a, raw_b], ensure_ascii=False,
                           separators=(",", ":")).encode("utf-8")
    payload_b = json.dumps([raw_b], ensure_ascii=False,
                           separators=(",", ":")).encode("utf-8")
    digest_a, digest_b = hashlib.sha256(payload_a).hexdigest(), hashlib.sha256(payload_b).hexdigest()
    items = _native_items([("synthetic-a.json", payload_a), ("synthetic-b.json", payload_b)])
    repository = PostgresRepository(engine)
    principal = PilotPrincipal(
        session_id=uuid5(NAMESPACE_URL, tenant_id), tenant_id=tenant_id,
        user_id="issued-user-a", profile_id=APPROVED_PILOT_PROFILE_ID, role="user",
    )
    app = FastAPI()
    app.state.pilot_identity_store = _IdentityStore(principal)
    app.state.repository = repository
    register_pilot_deletion_routes(app)
    app.dependency_overrides[_repository] = lambda: repository
    try:
        repository.prepare_native_request(tenant_id, request_id, items)
        assert repository.process_native_request(tenant_id, request_id, items).status == "completed"
        repository.set_active_import_selection(tenant_id, [(request_id, 0), (request_id, 1), (request_id, 2)])
        with TestClient(app, base_url="http://127.0.0.1:8765",
                        client=("127.0.0.1", 54321)) as client:
            listed = client.get("/v1/pilot/deletion/files", headers=_headers())
            assert listed.status_code == 200, listed.text
            file_a = next(file for file in listed.json()["files"]
                          if file["display_name"] == "synthetic-a.json")
            assert any(file["display_name"] == "synthetic-b.json" for file in listed.json()["files"])
            assert digest_a not in listed.text and digest_b not in listed.text

            preview = client.post(
                f"/v1/pilot/deletion/files/{file_a['file_id']}/preview", headers=_headers(),
            )
            assert preview.status_code == 200, preview.text
            assert preview.json()["file_count"] == 1
            assert preview.json()["request_item_count"] == 2
            assert preview.json()["confirmation_generation"]
            confirmed = client.post(
                f"/v1/pilot/deletion/files/{file_a['file_id']}/confirm",
                headers=_headers(),
                json={"confirmation_generation": preview.json()["confirmation_generation"]},
            )
            assert confirmed.status_code == 204, confirmed.text
            remaining = client.get("/v1/pilot/deletion/files", headers=_headers())
            assert remaining.status_code == 200, remaining.text
            assert [file["display_name"] for file in remaining.json()["files"]] == [
                "synthetic-b.json",
            ]
            assert repository.get_request_import(tenant_id, request_id, 0) is None
            assert repository.get_request_import(tenant_id, request_id, 1) is None
            survivor = repository.get_request_import(tenant_id, request_id, 2)
            assert survivor is not None and survivor["import"]["conversation_id"] == raw_b["id"]
    finally:
        with engine.begin() as connection:
            connection.execute(text("SELECT set_config('eidos.tenant_id',:tenant,true)"),
                               {"tenant": tenant_id})
            for table in (
                "eidos_active_import_selection_refs", "eidos_active_import_selections",
                "eidos_import_jobs", "eidos_import_outbox", "eidos_import_request_items",
                "eidos_import_requests", "eidos_parser_quarantine_records", "eidos_imports",
                "eidos_source_identity_fences", "eidos_deletion_ledger",
            ):
                connection.execute(text(f"DELETE FROM {table} WHERE tenant_id=:tenant"),
                                   {"tenant": tenant_id})
        engine.dispose()
