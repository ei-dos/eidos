from __future__ import annotations

import hashlib
import importlib
import json

from fastapi.testclient import TestClient


def _grant(state: str = "active") -> bytes:
    namespace = "eidos-v08-admin-0123456789abcdef0123456789abcdef"
    return json.dumps({
        "grant_version": "eidos-owner-local-rights-v1",
        "grant_id": "synthetic-owner-grant-api-test",
        "status": state,
        "purpose": "owner_local_pilot",
        "scope": "local_only",
        "operations": ["project", "index", "read"],
        "request_namespace": namespace,
        "sources": [
            {"source_sha256": "a" * 64, "file_locator": "owner-a.json"},
            {"source_sha256": "b" * 64, "file_locator": "owner-b.json"},
        ],
    }, sort_keys=True, separators=(",", ":")).encode("utf-8")


def test_snapshot_cell_api_uses_issued_tenant_and_current_owner_grant(tmp_path, monkeypatch) -> None:
    tenant_a, tenant_b = "synthetic-owner-api-tenant-a", "synthetic-owner-api-tenant-b"
    token_a, token_b = "synthetic-owner-api-token-a-000000000000", "synthetic-owner-api-token-b-000000000000"
    grant_path = tmp_path / "synthetic-owner-grant.json"
    active = _grant()
    grant_path.write_bytes(active)
    monkeypatch.setenv("EIDOS_DATABASE_URL", f"sqlite:///{tmp_path / 'api.sqlite'}")
    monkeypatch.setenv("EIDOS_API_PRINCIPALS_JSON", json.dumps({token_a: tenant_a, token_b: tenant_b}))
    monkeypatch.setenv("EIDOS_OWNER_LOCAL_RIGHTS_PATH", str(grant_path))
    monkeypatch.setenv("EIDOS_OWNER_LOCAL_RIGHTS_SHA256", hashlib.sha256(active).hexdigest())
    monkeypatch.setenv("EIDOS_OWNER_PILOT_TENANT_ID", tenant_a)
    monkeypatch.delenv("EIDOS_SYNTHETIC_RIGHTS_MANIFEST", raising=False)
    monkeypatch.delenv("EIDOS_QWEN_SNAPSHOT", raising=False)

    module = importlib.reload(importlib.import_module("eidos.api.app"))
    app = module.app

    class MetadataOnlyRepository:
        payload_reads = 0

        def get_request(self, tenant_id, request_id):
            if tenant_id != tenant_a or request_id != "eidos-v08-admin-0123456789abcdef0123456789abcdef-item-0000":
                return None
            return {"items": [{
                "item_order": 0, "import_id": "synthetic-import",
                "source_id": "chatgpt-native:eidos-v08-admin-0123456789abcdef0123456789abcdef:conversation-a", "source_revision": "synthetic-rev-1",
                "source_sha256": "a" * 64, "source_locator": "owner-a.json#/0",
            }]}

        def get_request_import(self, tenant_id, request_id, item_order):
            self.payload_reads += 1
            return {
                "import": {"import_id": "synthetic-import", "source_id": "chatgpt-native:eidos-v08-admin-0123456789abcdef0123456789abcdef:conversation-a",
                           "source_revision": "synthetic-rev-1"},
                "request_provenance": {"source_sha256": "a" * 64,
                                       "source_locator": "owner-a.json#/0"},
            }

        def get_snapshot_cell_evidence(self, *_args):
            return []

    repository = MetadataOnlyRepository()
    app.state.repository = repository
    route = "/v1/snapshots/synthetic-snapshot/cells/synthetic-slot/evidence?request_id=eidos-v08-admin-0123456789abcdef0123456789abcdef-item-0000&item_order=0"
    with TestClient(app) as client:
        allowed = client.get(route, headers={"Authorization": f"Bearer {token_a}"})
        assert allowed.status_code == 200
        assert allowed.json()["status"] == "unobserved"
        assert client.get(route, headers={"Authorization": f"Bearer {token_b}"}).status_code == 404
        assert client.get(route, headers={"Authorization": "Bearer unknown-owner-token"}).status_code == 401

        changed = _grant("revoked")
        grant_path.write_bytes(changed)
        revoked = client.get(route, headers={"Authorization": f"Bearer {token_a}"})
        assert revoked.status_code == 404

    assert repository.payload_reads == 1


def test_owner_options_allow_deduplicated_file_alias_not_withdrawn(monkeypatch):
    from sqlalchemy import create_engine, event, text
    from eidos.storage import PostgresRepository
    from eidos.storage.repositories import selection
    from eidos.application.owner_local_rights import load_owner_local_grant
    raw = _grant()
    grant = load_owner_local_grant(raw, expected_sha256=hashlib.sha256(raw).hexdigest(),
                                   issued_owner_tenant_id="owner-test")
    namespace = grant.request_namespace
    request_id = namespace + "-item-0000"
    src = "chatgpt-native:" + namespace + ":conversation-a"
    engine = create_engine("sqlite://")
    monkeypatch.setattr(selection, "_set_tenant", lambda *args: None)
    @event.listens_for(engine,"before_cursor_execute",retval=True)
    def omit_pg_lock(conn,cursor,statement,parameters,context,executemany):
        return statement.replace(" FOR SHARE OF sel,i", ""), parameters
    with engine.begin() as cx:
        for ddl in (
            "CREATE TABLE eidos_import_request_items (tenant_id text, request_id text, item_order int, import_id text, source_id text, source_revision text, source_sha256 text, source_locator text, identity_sha256 text)",
            "CREATE TABLE eidos_import_requests (tenant_id text, request_id text, status text)",
            "CREATE TABLE eidos_imports (tenant_id text, import_id text, status text, source_id text, source_revision text, source_sha256 text, identity_sha256 text, source_kind text)",
            "CREATE TABLE eidos_active_import_selections (tenant_id text, generation int)",
            "CREATE TABLE eidos_active_import_selection_refs (tenant_id text, request_id text, item_order int, import_id text)",
            "CREATE TABLE eidos_native_span_rights (tenant_id text, source_sha256 text, state text)",
        ):
            cx.execute(text(ddl))
        args={"tenant":"owner-test","req":request_id,"src":src,"file_a":"a"*64,"file_b":"b"*64}
        for sql in (
            "INSERT INTO eidos_import_request_items VALUES (:tenant,:req,0,'import',:src,'1',:file_b,'owner-b.json#/0','same-identity')",
            "INSERT INTO eidos_import_requests VALUES (:tenant,:req,'completed')",
            "INSERT INTO eidos_imports VALUES (:tenant,'import','accepted',:src,'1',:file_a,'same-identity','person_provided')",
            "INSERT INTO eidos_active_import_selections VALUES (:tenant,7)",
            "INSERT INTO eidos_active_import_selection_refs VALUES (:tenant,:req,0,'import')",
        ): cx.execute(text(sql),args)
    repo=PostgresRepository(engine)
    def allowed(generation=7):
        return repo.current_owner_local_selection_read_allowed("owner-test",request_id,0,selection_generation=generation,owner_local_rights_provider=lambda:grant)
    assert allowed()
    assert not allowed(8)
    with engine.begin() as cx:
        cx.execute(text("INSERT INTO eidos_native_span_rights VALUES ('owner-test',:digest,'withdrawn')"),{"digest":"b"*64})
    assert not allowed()
    engine.dispose()
