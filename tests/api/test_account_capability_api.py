"""Exercise the actual ASGI session capability route without external clients."""
import asyncio
import json
from types import SimpleNamespace

from fastapi import FastAPI

from eidos.api.routes.session import register_session_routes
from eidos.storage.pilot_identity import APPROVED_PILOT_PROFILE_ID, PILOT_ADMIN_TENANT_ID


def test_current_account_capability_is_server_verified():
    users = {
        "normal": SimpleNamespace(user_id="synthetic-user", role="user", tenant_id="synthetic-tenant", profile_id=APPROVED_PILOT_PROFILE_ID),
        "admin": SimpleNamespace(user_id="synthetic-admin", role="developer_admin", tenant_id=PILOT_ADMIN_TENANT_ID, profile_id=APPROVED_PILOT_PROFILE_ID),
        "wrong-tenant": SimpleNamespace(user_id="synthetic-wrong", role="developer_admin", tenant_id="unapproved", profile_id=APPROVED_PILOT_PROFILE_ID),
    }
    app = FastAPI()
    app.state.pilot_identity_store = SimpleNamespace(resolve_session=users.get)
    register_session_routes(app, None)

    async def get(token=None):
        messages = []
        async def receive():
            return {"type": "http.request", "body": b"", "more_body": False}
        async def send(message):
            messages.append(message)
        headers = [(b"host", b"127.0.0.1")]
        if token:
            headers.append((b"cookie", f"eidos_pilot_session={token}".encode()))
        await app({"type":"http", "asgi":{"version":"3.0"}, "http_version":"1.1",
                   "method":"GET", "scheme":"http", "path":"/v1/session/me",
                   "raw_path":b"/v1/session/me", "root_path":"", "query_string":b"",
                   "headers":headers, "client":("127.0.0.1",48129), "server":("127.0.0.1",80)}, receive, send)
        start = messages[0]
        return start["status"], dict(start["headers"]), json.loads(b"".join(m.get("body",b"") for m in messages[1:]))

    assert asyncio.run(get())[0] == 401
    for token, allowed in (("normal",False),("admin",True),("wrong-tenant",False)):
        status, headers, payload = asyncio.run(get(token))
        assert status == 200
        assert headers[b"cache-control"] == b"no-store"
        assert payload == {"user_id":users[token].user_id,"can_admin":allowed}
    assert asyncio.run(get("invalid"))[0] == 401
