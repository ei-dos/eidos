from __future__ import annotations

import json
import socket
import threading
import time
from types import SimpleNamespace
from uuid import uuid4

import pytest
import uvicorn
from fastapi import FastAPI
from fastapi.testclient import TestClient

from eidos.api.routes.session import register_session_routes
from eidos.operator_cli import main as operator_main
from eidos.storage.pilot_identity import (
    APPROVED_PILOT_PROFILE_ID,
    PILOT_ADMIN_TENANT_ID,
)


class _SyntheticIdentityStore:
    def __init__(self):
        self.accounts = {
            "synthetic-admin": ("synthetic Admin password 123", PILOT_ADMIN_TENANT_ID,
                                "developer_admin"),
            "synthetic-user": ("synthetic user password 123", "eidos-v08-user-synthetic",
                               "user"),
        }
        self.sessions: dict[str, SimpleNamespace] = {}

    def authenticate(self, *, user_id: str, password: str) -> str | None:
        account = self.accounts.get(user_id)
        if account is None or account[0] != password:
            return None
        token = f"synthetic-session-{uuid4().hex}"
        self.sessions[token] = SimpleNamespace(
            user_id=user_id, tenant_id=account[1], profile_id=APPROVED_PILOT_PROFILE_ID,
            role=account[2], expires_at=time.monotonic() + 3600,
        )
        return token

    def resolve_session(self, token: str, *, tenant_id=None, profile_id=None):
        principal = self.sessions.get(token)
        if principal is None or principal.expires_at <= time.monotonic():
            return None
        if tenant_id is not None and principal.tenant_id != tenant_id:
            return None
        if profile_id is not None and principal.profile_id != profile_id:
            return None
        return principal

    def revoke_session(self, token: str, *, tenant_id=None, profile_id=None) -> bool:
        if self.resolve_session(token, tenant_id=tenant_id, profile_id=profile_id) is None:
            return False
        self.sessions.pop(token, None)
        return True

    def issue_user(self, *, issuer_token, issuer_tenant_id, tenant_id, profile_id,
                   user_id, password) -> None:
        issuer = self.resolve_session(
            issuer_token, tenant_id=issuer_tenant_id, profile_id=profile_id,
        )
        if issuer is None or issuer.role != "developer_admin":
            raise ValueError("Admin session required")
        self.accounts[user_id] = (password, tenant_id, "user")


def _app() -> FastAPI:
    app = FastAPI()
    app.state.demo_sessions = {}
    app.state.pilot_identity_store = _SyntheticIdentityStore()
    register_session_routes(app, demo_principal=None)
    return app


def test_session_me_reports_server_role_and_user_is_denied_admin_mutation():
    app = _app()
    with TestClient(
        app, base_url="http://127.0.0.1", client=("127.0.0.1", 48210),
    ) as client:
        assert client.get("/v1/session/me").status_code == 401
        login = client.post(
            "/v1/session/login",
            json={"user_id": "synthetic-user", "password": "synthetic user password 123"},
            headers={"Origin": "http://127.0.0.1"},
        )
        assert login.status_code == 204
        me = client.get("/v1/session/me")
        assert me.status_code == 200
        assert me.json() == {
            "user_id": "synthetic-user",
            "profile_id": APPROVED_PILOT_PROFILE_ID,
            "role": "user",
        }
        assert "tenant_id" not in me.json()
        denied = client.post(
            "/v1/admin/pilot-users",
            json={"user_id": "synthetic-issued", "password": "synthetic issued password"},
            headers={"Origin": "http://127.0.0.1"},
        )
        assert denied.status_code == 403


def _start_loopback_server(app: FastAPI):
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(
        app, host="127.0.0.1", port=port, log_level="warning", access_log=False,
    ))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline and not server.started:
        if not thread.is_alive():
            raise RuntimeError("synthetic operator API exited before startup")
        time.sleep(0.01)
    if not server.started:
        server.should_exit = True
        thread.join(timeout=2)
        raise RuntimeError("synthetic operator API did not start")
    return server, thread, f"http://127.0.0.1:{port}"


def test_operator_cli_issues_and_reads_back_a_synthetic_user(monkeypatch, capsys):
    app = _app()
    server, thread, base_url = _start_loopback_server(app)
    passwords = iter(("synthetic Admin password 123", "synthetic issued password 123",
                      "synthetic issued password 123", "synthetic issued password 123"))
    monkeypatch.setattr("eidos.operator_cli.getpass.getpass", lambda _prompt: next(passwords))
    try:
        issued = operator_main([
            "--base-url", base_url, "--operator-user", "synthetic-admin",
            "issue-user", "--user-id", "synthetic-issued",
        ])
        assert issued == 0
        issue_output = json.loads(capsys.readouterr().out)
        assert issue_output == {
            "issued_user_id": "synthetic-issued", "operator_role": "developer_admin",
        }

        readback = operator_main([
            "--base-url", base_url, "--operator-user", "synthetic-issued", "whoami",
        ])
        assert readback == 0
        assert json.loads(capsys.readouterr().out) == {
            "user_id": "synthetic-issued",
            "profile_id": APPROVED_PILOT_PROFILE_ID,
            "role": "user",
        }
        denied = operator_main([
            "--base-url", base_url, "--operator-user", "synthetic-issued",
            "issue-user", "--user-id", "synthetic-other",
        ])
        assert denied == 3
        assert "Developer Admin role required." in capsys.readouterr().err
    finally:
        server.should_exit = True
        thread.join(timeout=5)
        assert not thread.is_alive()


def test_operator_cli_rejects_non_loopback_service_without_prompting(monkeypatch):
    monkeypatch.setattr(
        "eidos.operator_cli.getpass.getpass",
        lambda _prompt: pytest.fail("credentials must not be requested for remote hosts"),
    )
    with pytest.raises(SystemExit) as error:
        operator_main([
            "--base-url", "http://203.0.113.8:8000", "--operator-user", "synthetic-admin",
            "whoami",
        ])
    assert error.value.code == 2
