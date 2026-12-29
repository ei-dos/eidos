from __future__ import annotations

import importlib
import json
import time
from datetime import datetime, timezone
from types import SimpleNamespace
from uuid import UUID

from fastapi import FastAPI
from fastapi.testclient import TestClient

from eidos.api.dependencies import _repository
from eidos.api.routes.ingestion import register_import_routes
from eidos.api.routes.moonphase import register_moonphase_routes
from eidos.api.routes.session import register_session_routes
from eidos.moonphase import Snapshot


class _SyntheticPilotIdentityStore:
    def __init__(self) -> None:
        self.accounts = {
            "pilot-user-a": ("correct synthetic password A", "tenant-a", "user"),
            "pilot-user-b": ("correct synthetic password B", "tenant-b", "user"),
            "pilot-developer-admin": (
                "correct synthetic Admin password", "eidos-v08-admin", "developer_admin",
            ),
        }
        self.sessions: dict[str, SimpleNamespace] = {}
        self.issued: list[dict[str, str]] = []

    def authenticate(self, *, user_id: str, password: str) -> str | None:
        account = self.accounts.get(user_id)
        if account is None or account[0] != password:
            return None
        token = f"synthetic-session-{user_id}"
        self.sessions[token] = SimpleNamespace(
            tenant_id=account[1], user_id=user_id,
            profile_id="eidos-v08-local-pilot", role=account[2],
            expires_at=time.monotonic() + 3600,
        )
        return token

    def resolve_session(
        self, token: str, *, tenant_id: str | None = None, profile_id: str | None = None,
    ) -> SimpleNamespace | None:
        principal = self.sessions.get(token)
        if principal is None or principal.expires_at <= time.monotonic():
            return None
        if tenant_id is not None and principal.tenant_id != tenant_id:
            return None
        if profile_id is not None and principal.profile_id != profile_id:
            return None
        return principal

    def revoke_session(
        self, token: str, *, tenant_id: str | None = None, profile_id: str | None = None,
    ) -> bool:
        principal = self.resolve_session(token, tenant_id=tenant_id, profile_id=profile_id)
        if principal is None:
            return False
        self.sessions.pop(token, None)
        return True

    def issue_user(
        self, *, issuer_token: str, issuer_tenant_id: str, tenant_id: str,
        profile_id: str, user_id: str, password: str,
    ) -> None:
        issuer = self.resolve_session(
            issuer_token, tenant_id=issuer_tenant_id, profile_id=profile_id,
        )
        if issuer is None or issuer.role != "developer_admin":
            raise AssertionError("only the synthetic developer Admin may issue accounts")
        self.issued.append({
            "tenant_id": tenant_id,
            "profile_id": profile_id,
            "user_id": user_id,
        })
        self.accounts[user_id] = (password, tenant_id, "user")


class _TenantRepository:
    _imports = {
        "tenant-a": ("request-a", UUID("00000000-0000-4000-8000-000000000001"), "snapshot-a"),
        "tenant-b": ("request-b", UUID("00000000-0000-4000-8000-000000000002"), "snapshot-b"),
    }

    @staticmethod
    def _snapshot(snapshot_id: str, month: int) -> Snapshot:
        return Snapshot(
            snapshot_id=snapshot_id,
            selection_version="synthetic-selection-v1",
            map_version="legacy-synthetic-map-v1",
            crosswalk_version="legacy-synthetic-crosswalk-v1",
            formula_version="legacy-synthetic-formula-v1",
            geometry_version="legacy-synthetic-geometry-v1",
            start_utc=datetime(2026, month, 1, tzinfo=timezone.utc),
            end_utc=datetime(2026, month, 2, tzinfo=timezone.utc),
            timezone_name="UTC",
            observation_rule_versions=(),
            cell_states=(),
            unassigned=(),
            unknown_time_observation_count=0,
        )

    def get_active_import_selection(self, tenant_id: str):
        selected = self._imports.get(tenant_id)
        if selected is None:
            return None
        request_id, import_id, _snapshot_id = selected
        return SimpleNamespace(generation=1, aliases=((request_id, 0, import_id),))

    def get_request(self, tenant_id: str, request_id: str):
        selected = self._imports.get(tenant_id)
        if selected is None or selected[0] != request_id:
            return None
        return {"items": [{
            "item_order": 0, "import_id": selected[1],
            "source_id": "legacy:synthetic-pilot", "source_revision": "synthetic-v1",
        }]}

    def get_request_import(self, tenant_id: str, request_id: str, item_order: int):
        selected = self._imports.get(tenant_id)
        if selected is None or (request_id, item_order) != (selected[0], 0):
            return None
        return {
            "import": {
                "import_id": selected[1],
                "source_id": "legacy:synthetic-pilot",
                "source_revision": "synthetic-v1",
            },
            "request_provenance": {"source_sha256": "a" * 64},
        }

    def find_current_moonphase_snapshot_id(
        self, tenant_id: str, request_id: str, item_order: int, _import_id: str,
        **_kwargs: object,
    ) -> str | None:
        selected = self._imports.get(tenant_id)
        if selected is None or (request_id, item_order) != (selected[0], 0):
            return None
        return selected[2]

    def get_moonphase_snapshot(
        self, tenant_id: str, stored_snapshot_id: str, request_id: str, item_order: int,
    ) -> Snapshot | None:
        selected = self._imports.get(tenant_id)
        if selected is None or (request_id, item_order, stored_snapshot_id) != (
            selected[0], 0, selected[2],
        ):
            return None
        return self._snapshot(selected[2], 1 if tenant_id == "tenant-a" else 2)

    @staticmethod
    def get_request_item_status(tenant_id: str, request_id: str, item_order: int):
        if (tenant_id, request_id, item_order) not in {
            ("tenant-a", "request-a", 0), ("tenant-b", "request-b", 0),
        }:
            return None
        return SimpleNamespace(
            request_id=request_id,
            item_order=item_order,
            request_phase="completed",
            job_phase="completed",
            item_outcome="accepted",
            reason_code=None,
            selected=False,
            selection_generation=None,
            import_id=None,
            contract_version=None,
            parser_version=None,
        )


def _pilot_api_app(
    *, demo_principal=None, principals: dict[str, object] | None = None,
) -> tuple[FastAPI, _SyntheticPilotIdentityStore]:
    app = FastAPI()
    app.state.principals = principals or {}
    app.state.demo_sessions = {}
    store = _SyntheticPilotIdentityStore()
    app.state.pilot_identity_store = store
    app.dependency_overrides[_repository] = _TenantRepository
    register_session_routes(app, demo_principal)
    register_import_routes(app)
    register_moonphase_routes(app, None, "unused-synthetic-version")
    return app, store


def test_pilot_cookie_reads_only_its_tenant_and_logout_revokes_it() -> None:
    app, _store = _pilot_api_app()

    with TestClient(
        app, base_url="http://127.0.0.1", client=("127.0.0.1", 48129),
    ) as client:
        invalid = client.post(
            "/v1/session/login",
            json={"user_id": "pilot-user-a", "password": "not the account password"},
            headers={"Origin": "http://127.0.0.1"},
        )
        assert invalid.status_code == 401
        login = client.post(
            "/v1/session/login",
            json={"user_id": "pilot-user-a", "password": "correct synthetic password A"},
            headers={"Origin": "http://127.0.0.1"},
        )
        assert login.status_code == 204
        assert "eidos_pilot_session=" in login.headers["set-cookie"]
        assert "HttpOnly" in login.headers["set-cookie"]
        assert "SameSite=strict" in login.headers["set-cookie"]
        assert "tenant-a" not in login.headers["set-cookie"]

        own_state = client.get(
            "/v1/moonphase/current?conversation_choice=1&selection_generation=1",
        )
        foreign_choice = client.get(
            "/v1/moonphase/current?conversation_choice=2&selection_generation=1",
        )
        assert own_state.status_code == 200
        assert own_state.json()["start_utc"].startswith("2026-01-01")
        assert foreign_choice.status_code == 404
        assert not ({"request_id", "item_order", "stored_snapshot_id"} & set(own_state.json()))

        user_admin = client.post(
            "/v1/admin/pilot-users",
            json={"user_id": "pilot-user-c", "password": "another synthetic password"},
            headers={"Origin": "http://127.0.0.1"},
        )
        assert user_admin.status_code == 403
        user_import = client.post(
            "/v1/native/import",
            json={
                "request_id": "pilot-user-import",
                "export_namespace": "synthetic-test",
                "import_intent": "pilot-user-import",
                "files": [{"filename": "synthetic.json", "content_base64": "YQ=="}],
            },
            headers={"Origin": "http://127.0.0.1"},
        )
        assert user_import.status_code == 403

        logout = client.post("/v1/session/logout", headers={"Origin": "http://127.0.0.1"})
        assert logout.status_code == 204
        assert client.get(
            "/v1/moonphase/current?conversation_choice=1&selection_generation=1",
        ).status_code == 401


def test_session_me_requires_active_cookie_and_reports_issued_user_role() -> None:
    app, _store = _pilot_api_app()
    with TestClient(
        app, base_url="http://127.0.0.1", client=("127.0.0.1", 48135),
    ) as client:
        anonymous = client.get("/v1/session/me")
        assert anonymous.status_code == 401

        login = client.post(
            "/v1/session/login",
            json={"user_id": "pilot-user-a", "password": "correct synthetic password A"},
            headers={"Origin": "http://127.0.0.1"},
        )
        assert login.status_code == 204
        current = client.get("/v1/session/me")
        assert current.status_code == 200
        assert current.json() == {
            "user_id": "pilot-user-a",
            "profile_id": "eidos-v08-local-pilot",
            "role": "user",
        }
        assert "tenant_id" not in current.json()
        denied = client.post(
            "/v1/admin/pilot-users",
            json={"user_id": "pilot-user-c", "password": "another synthetic password"},
            headers={"Origin": "http://127.0.0.1"},
        )
        assert denied.status_code == 403


def test_pilot_login_rejects_a_remote_peer_even_with_loopback_host_and_origin() -> None:
    app, _store = _pilot_api_app()
    with TestClient(
        app, base_url="http://127.0.0.1", client=("198.51.100.24", 48134),
    ) as client:
        response = client.post(
            "/v1/session/login",
            json={"user_id": "pilot-user-a", "password": "correct synthetic password A"},
            headers={"Origin": "http://127.0.0.1"},
        )
    assert response.status_code == 403
    assert "eidos_pilot_session" not in response.headers.get("set-cookie", "")


def test_developer_admin_issues_only_server_tenant_fenced_pilot_accounts() -> None:
    app, store = _pilot_api_app()
    with TestClient(
        app, base_url="http://127.0.0.1", client=("127.0.0.1", 48130),
    ) as client:
        login = client.post(
            "/v1/session/login",
            json={
                "user_id": "pilot-developer-admin",
                "password": "correct synthetic Admin password",
            },
            headers={"Origin": "http://127.0.0.1"},
        )
        assert login.status_code == 204
        extra_tenant_selector = client.post(
            "/v1/admin/pilot-users",
            json={
                "user_id": "pilot-user-c",
                "password": "another synthetic password",
                "tenant_id": "caller-controlled-tenant",
            },
            headers={"Origin": "http://127.0.0.1"},
        )
        assert extra_tenant_selector.status_code == 422
        issued = client.post(
            "/v1/admin/pilot-users",
            json={"user_id": "pilot-user-c", "password": "another synthetic password"},
            headers={"Origin": "http://127.0.0.1"},
        )
        assert issued.status_code == 201
        assert issued.json() == {"user_id": "pilot-user-c"}
        assert "tenant_id" not in issued.text
        assert "another synthetic password" not in issued.text

    assert len(store.issued) == 1
    assert store.issued[0]["tenant_id"].startswith("eidos-v08-user-")
    assert store.issued[0]["tenant_id"] != "caller-controlled-tenant"
    assert store.issued[0]["profile_id"] == "eidos-v08-local-pilot"


def test_expired_pilot_cookie_is_denied_without_rebinding_identity() -> None:
    app, store = _pilot_api_app()
    with TestClient(
        app, base_url="http://127.0.0.1", client=("127.0.0.1", 48131),
    ) as client:
        login = client.post(
            "/v1/session/login",
            json={"user_id": "pilot-user-a", "password": "correct synthetic password A"},
            headers={"Origin": "http://127.0.0.1"},
        )
        assert login.status_code == 204
        token = client.cookies.get("eidos_pilot_session")
        assert token is not None
        store.sessions[token].expires_at = time.monotonic() - 1
        assert client.get(
            "/v1/moonphase/current?conversation_choice=1&selection_generation=1",
        ).status_code == 401


def test_existing_bearer_and_demo_session_paths_remain_separate() -> None:
    from eidos.api.auth import Principal

    bearer = "existing-personal-bearer-token"
    app, _store = _pilot_api_app(
        principals={bearer: Principal("tenant-a")},
        demo_principal=Principal("demo-tenant", synthetic_demo=True),
    )
    with TestClient(
        app, base_url="http://127.0.0.1", client=("127.0.0.1", 48132),
    ) as client:
        bearer_read = client.get(
            "/v1/requests/request-a/items/0/status",
            headers={"Authorization": f"Bearer {bearer}"},
        )
        assert bearer_read.status_code == 200
        demo = client.post("/v1/session", headers={"Origin": "http://127.0.0.1"})
        assert demo.status_code == 204
        assert "eidos_demo_session=" in demo.headers["set-cookie"]
        assert "eidos_pilot_session=" not in demo.headers["set-cookie"]
        pilot_login = client.post(
            "/v1/session/login",
            json={"user_id": "pilot-user-a", "password": "correct synthetic password A"},
            headers={"Origin": "http://127.0.0.1"},
        )
        assert pilot_login.status_code == 204
        assert client.get(
            "/v1/moonphase/current?conversation_choice=1&selection_generation=1",
        ).status_code == 200


def test_create_app_registers_the_shared_pilot_identity_store(monkeypatch) -> None:
    token = "synthetic-existing-bearer-token-1234567890"
    monkeypatch.setenv("EIDOS_DATABASE_URL", "sqlite://")
    monkeypatch.setenv("EIDOS_API_PRINCIPALS_JSON", json.dumps({token: "synthetic-tenant"}))
    monkeypatch.delenv("EIDOS_API_DEMO_SESSION_TOKEN", raising=False)
    monkeypatch.delenv("EIDOS_API_DEMO_TENANT", raising=False)
    monkeypatch.delenv("EIDOS_QWEN_SNAPSHOT", raising=False)
    monkeypatch.delenv("EIDOS_SYNTHETIC_RIGHTS_MANIFEST", raising=False)
    module = importlib.import_module("eidos.api.app")
    engine = SimpleNamespace(dispose=lambda: None)
    store = _SyntheticPilotIdentityStore()
    monkeypatch.setattr(module, "create_engine", lambda _url, **_kwargs: engine)
    monkeypatch.setattr(module, "PostgresRepository", lambda _engine: _TenantRepository())
    monkeypatch.setattr(module, "PilotIdentityStore", lambda _engine: store)
    monkeypatch.setattr(module, "load_projection_runtime", lambda: (None, None))

    app = module.create_app()
    paths = {route.path for route in app.routes if hasattr(route, "path")}
    assert app.state.pilot_identity_store is store
    assert {"/v1/session/login", "/v1/session/logout", "/v1/admin/pilot-users"} <= paths
    assert not {"/v1/session", "/v1/analytics/current", "/v1/batch/operations", "/v1/evidence/music-preference"} & paths


def test_owner_service_rejects_synthetic_session_configuration(monkeypatch) -> None:
    import pytest

    token = "synthetic-existing-bearer-token-1234567890"
    monkeypatch.setenv("EIDOS_DATABASE_URL", "sqlite://")
    monkeypatch.setenv("EIDOS_API_PRINCIPALS_JSON", json.dumps({token: "synthetic-tenant"}))
    monkeypatch.setenv("EIDOS_API_DEMO_SESSION_TOKEN", token)
    monkeypatch.setenv("EIDOS_API_DEMO_TENANT", "synthetic-tenant")
    module = importlib.import_module("eidos.api.app")
    monkeypatch.setattr(module, "load_projection_runtime", lambda: (None, None))
    monkeypatch.setattr(module, "load_owner_local_rights_config", lambda: object())
    with pytest.raises(RuntimeError, match="cannot enable synthetic sessions"):
        module.create_app()


def test_expired_pilot_never_falls_back_to_a_valid_demo_cookie() -> None:
    from eidos.api.auth import Principal
    app, store = _pilot_api_app(demo_principal=Principal("demo-tenant", synthetic_demo=True))
    with TestClient(app, base_url="http://127.0.0.1", client=("127.0.0.1", 48133)) as client:
        headers={"Origin": "http://127.0.0.1"}
        assert client.post("/v1/session", headers=headers).status_code == 204
        assert client.post("/v1/session/login", json={"user_id":"pilot-user-a", "password":"correct synthetic password A"}, headers=headers).status_code == 204
        token=client.cookies.get("eidos_pilot_session")
        store.sessions[token].expires_at=time.monotonic()-1
        assert client.get("/v1/moonphase/geometry").status_code == 401


def test_pilot_admin_cannot_use_ordinary_browser_evidence_routes() -> None:
    app, _store = _pilot_api_app()
    with TestClient(app, base_url="http://127.0.0.1", client=("127.0.0.1",48134)) as client:
        headers={"Origin":"http://127.0.0.1"}
        assert client.post("/v1/session/login",json={"user_id":"pilot-developer-admin","password":"correct synthetic Admin password"},headers=headers).status_code == 204
        assert client.get("/v1/session/me").status_code == 200
        assert client.get("/v1/moonphase/geometry").status_code == 403


def test_pilot_cookie_does_not_authorize_legacy_storage_identifiers_or_invalid_header() -> None:
    app,_store=_pilot_api_app()
    with TestClient(app,base_url="http://127.0.0.1",client=("127.0.0.1",48135)) as client:
        assert client.post("/v1/session/login",json={"user_id":"pilot-user-a","password":"correct synthetic password A"},headers={"Origin":"http://127.0.0.1"}).status_code == 204
        assert client.get("/v1/moonphase/geometry").status_code == 200
        assert client.get("/v1/snapshots/unavailable?request_id=request-a&item_order=0").status_code == 403
        assert client.get("/v1/moonphase/geometry",headers={"Authorization":"Basic invalid"}).status_code == 401
