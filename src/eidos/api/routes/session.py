"""Authenticated local pilot sessions; optional synthetic fixture session for tests."""
from __future__ import annotations

import secrets
import time
from typing import Literal
from uuid import uuid4

from fastapi import Depends, FastAPI, HTTPException, Request
from pydantic import BaseModel, ConfigDict
from starlette.responses import Response

from eidos.api.auth import (
    Principal,
    current_pilot_principal,
    is_same_origin_loopback_request,
)
from eidos.api.schemas import PilotLoginRequest, PilotUserIssueRequest, PilotUserIssueResponse
from eidos.storage.pilot_identity import (
    APPROVED_PILOT_PROFILE_ID,
    PILOT_ADMIN_TENANT_ID,
    PilotIdentityConflict,
    PilotIdentityError,
    PilotPrincipal,
)

_PILOT_SESSION_COOKIE = "eidos_pilot_session"
_PILOT_SESSION_LIFETIME_SECONDS = 3600


class SessionMeResponse(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    user_id: str
    profile_id: str
    role: Literal["user", "developer_admin"]


def register_session_routes(app: FastAPI, demo_principal: Principal | None) -> None:
    if demo_principal is not None:
        @app.post("/v1/session", status_code=204)
        def create_demo_session(request: Request) -> Response:
            if not is_same_origin_loopback_request(request):
                raise HTTPException(403, "same-origin local session required")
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

    @app.post("/v1/session/login", status_code=204)
    def login_pilot_user(body: PilotLoginRequest, request: Request) -> Response:
        if not is_same_origin_loopback_request(request):
            raise HTTPException(403, "same-origin local session required")
        store = getattr(app.state, "pilot_identity_store", None)
        if store is None:
            raise HTTPException(503, "local pilot login is unavailable")
        try:
            token = store.authenticate(
                user_id=body.user_id,
                password=body.password,
            )
        except PilotIdentityError as exc:
            raise HTTPException(401, "invalid pilot credentials") from exc
        if token is None:
            raise HTTPException(401, "invalid pilot credentials")
        response = Response(status_code=204)
        response.set_cookie(
            _PILOT_SESSION_COOKIE,
            token,
            max_age=_PILOT_SESSION_LIFETIME_SECONDS,
            path="/v1",
            httponly=True,
            secure=request.url.scheme == "https",
            samesite="strict",
        )
        return response

    @app.get("/v1/session/me", response_model=SessionMeResponse)
    def read_current_pilot_session(
        principal: PilotPrincipal = Depends(current_pilot_principal),
    ) -> SessionMeResponse:
        return SessionMeResponse(
            user_id=principal.user_id,
            profile_id=principal.profile_id,
            role=principal.role,
        )

    @app.post("/v1/session/logout", status_code=204)
    def logout_pilot_user(request: Request) -> Response:
        if not is_same_origin_loopback_request(request):
            raise HTTPException(403, "same-origin local session required")
        token = request.cookies.get(_PILOT_SESSION_COOKIE)
        principal: PilotPrincipal = current_pilot_principal(request)
        store = app.state.pilot_identity_store
        if not token or not store.revoke_session(
            token, tenant_id=principal.tenant_id, profile_id=principal.profile_id,
        ):
            raise HTTPException(401, "unauthorized")
        response = Response(status_code=204)
        response.delete_cookie(
            _PILOT_SESSION_COOKIE, path="/v1", httponly=True,
            secure=request.url.scheme == "https", samesite="strict",
        )
        return response

    @app.post(
        "/v1/admin/pilot-users",
        status_code=201,
        response_model=PilotUserIssueResponse,
    )
    def issue_pilot_user(
        body: PilotUserIssueRequest,
        request: Request,
        principal: PilotPrincipal = Depends(current_pilot_principal),
    ) -> PilotUserIssueResponse:
        if not is_same_origin_loopback_request(request):
            raise HTTPException(403, "same-origin local session required")
        if (principal.role != "developer_admin"
                or principal.tenant_id != PILOT_ADMIN_TENANT_ID
                or principal.profile_id != APPROVED_PILOT_PROFILE_ID):
            raise HTTPException(403, "developer Admin permission required")
        token = request.cookies.get(_PILOT_SESSION_COOKIE)
        if not token:
            raise HTTPException(401, "unauthorized")
        target_tenant_id = f"eidos-v08-user-{uuid4().hex}"
        try:
            app.state.pilot_identity_store.issue_user(
                issuer_token=token,
                issuer_tenant_id=principal.tenant_id,
                tenant_id=target_tenant_id,
                profile_id=APPROVED_PILOT_PROFILE_ID,
                user_id=body.user_id,
                password=body.password,
            )
        except PilotIdentityConflict as exc:
            raise HTTPException(409, "pilot account cannot be issued") from exc
        except PilotIdentityError as exc:
            raise HTTPException(403, "developer Admin permission required") from exc
        return PilotUserIssueResponse(user_id=body.user_id)
