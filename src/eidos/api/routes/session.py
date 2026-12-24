"""Local synthetic session creation (not production login)."""
from __future__ import annotations

import ipaddress
import secrets
import time

from fastapi import FastAPI, HTTPException, Request
from starlette.responses import Response

from eidos.api.auth import Principal


def register_session_routes(app: FastAPI, demo_principal: Principal | None) -> None:
    @app.post("/v1/session", status_code=204)
    def create_demo_session(request: Request) -> Response:
        host = request.url.hostname or ""
        peer = request.client.host if request.client is not None else ""
        try:
            loopback = host.lower() == "localhost" or ipaddress.ip_address(host).is_loopback
        except ValueError:
            loopback = False
        try:
            peer_loopback = peer.lower() == "localhost" or ipaddress.ip_address(peer).is_loopback
        except ValueError:
            peer_loopback = False
        expected_origin = f"{request.url.scheme}://{request.url.netloc}"
        if not loopback or not peer_loopback or request.headers.get("origin") != expected_origin:
            raise HTTPException(403, "same-origin local session required")
        if demo_principal is None:
            raise HTTPException(503, "synthetic demo session is not configured")
        now = time.monotonic()
        for expired_id, (_, expires_at) in tuple(app.state.demo_sessions.items()):
            if expires_at <= now:
                app.state.demo_sessions.pop(expired_id, None)
        if len(app.state.demo_sessions) >= 128:
            raise HTTPException(503, "synthetic demo session capacity is full")
        session_id = secrets.token_urlsafe(32)
        app.state.demo_sessions[session_id] = (demo_principal, now + 3600)
        response = Response(status_code=204)
        response.set_cookie(
            "eidos_demo_session", session_id, max_age=3600, path="/v1",
            httponly=True, secure=request.url.scheme == "https", samesite="strict",
        )
        return response
