"""Environment-backed bearer-token principals for the local API."""

from __future__ import annotations

import ipaddress
import json
import re
import secrets
import time
from dataclasses import dataclass

from fastapi import Depends, HTTPException, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from eidos.storage.pilot_identity import PilotPrincipal


@dataclass(frozen=True, slots=True)
class Principal:
    """Trusted tenant identity resolved exclusively from server configuration."""

    tenant_id: str
    synthetic_demo: bool = False
    pilot_user_session: bool = False

    @property
    def visible_browser_session(self) -> bool:
        """An authenticated browser selection, not a bearer/legacy storage identity."""
        return self.synthetic_demo or self.pilot_user_session


def _unique_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate principal token")
        result[key] = value
    return result


def load_principals(raw: str | None) -> dict[str, Principal]:
    """Parse token-to-tenant configuration and fail closed on invalid input."""
    if not isinstance(raw, str) or not raw.strip():
        raise RuntimeError("EIDOS_API_PRINCIPALS_JSON must contain token principals")
    try:
        decoded = json.loads(raw, object_pairs_hook=_unique_object)
    except (json.JSONDecodeError, ValueError) as error:
        raise RuntimeError("EIDOS_API_PRINCIPALS_JSON is invalid") from error
    if not isinstance(decoded, dict) or not decoded:
        raise RuntimeError("EIDOS_API_PRINCIPALS_JSON must be a non-empty object")

    principals: dict[str, Principal] = {}
    for token, tenant_id in decoded.items():
        if (
            not isinstance(token, str)
            or not token.isascii()
            or len(token) < 32
            or not isinstance(tenant_id, str)
            or not tenant_id.strip()
        ):
            raise RuntimeError("EIDOS_API_PRINCIPALS_JSON entries are invalid")
        principals[token] = Principal(tenant_id=tenant_id)
    return principals


_bearer = HTTPBearer(auto_error=False)


def is_same_origin_loopback_request(request: Request) -> bool:
    host = request.url.hostname or ""
    peer = request.client.host if request.client is not None else ""
    try:
        host_loopback = host.lower() == "localhost" or ipaddress.ip_address(host).is_loopback
        peer_loopback = peer.lower() == "localhost" or ipaddress.ip_address(peer).is_loopback
    except ValueError:
        return False
    expected_origin = f"{request.url.scheme}://{request.url.netloc}"
    return host_loopback and peer_loopback and request.headers.get("origin") == expected_origin


def current_pilot_principal(request: Request) -> PilotPrincipal:
    token = request.cookies.get("eidos_pilot_session")
    store = getattr(request.app.state, "pilot_identity_store", None)
    if not token or store is None:
        raise HTTPException(401, "unauthorized", headers={"WWW-Authenticate": "Bearer"})
    principal = store.resolve_session(token)
    if principal is None:
        raise HTTPException(401, "unauthorized", headers={"WWW-Authenticate": "Bearer"})
    return principal


def current_principal(
    request: Request,
    credentials: HTTPAuthorizationCredentials | None = Depends(_bearer),
) -> Principal:
    """Authenticate without accepting tenant identity from request data."""
    if credentials is None:
        # An explicit invalid Authorization header must never silently downgrade
        # to a cookie identity. An expired pilot cookie must not fall through to
        # a previously issued synthetic session from a different tenant.
        if "authorization" in request.headers:
            raise HTTPException(401, "unauthorized", headers={"WWW-Authenticate": "Bearer"})
        pilot_token = request.cookies.get("eidos_pilot_session")
        if pilot_token is not None:
            pilot = current_pilot_principal(request)
            if pilot.role != "user":
                raise HTTPException(403, "pilot user session required")
            pilot_safe_reads = (
                (request.method == "GET" and (
                    request.url.path in {
                        "/v1/evidence/options",
                        "/v1/moonphase/current",
                        "/v1/moonphase/journey",
                        "/v1/moonphase/geometry",
                        "/v1/moonphase/directional-geometry",
                        "/v1/moonphase/current/directional",
                    }
                    or re.fullmatch(r"/v1/moonphase/current/animals/[a-z0-9_]+/detail", request.url.path)
                    or re.fullmatch(r"/v1/moonphase/current/cells/.+", request.url.path)
                ))
                or (request.method == "POST" and request.url.path == "/v1/evidence/search")
            )
            if not pilot_safe_reads:
                raise HTTPException(403, "pilot session cannot access this operation")
            return Principal(tenant_id=pilot.tenant_id, pilot_user_session=True)
        session_id = request.cookies.get("eidos_demo_session")
        sessions = getattr(request.app.state, "demo_sessions", {})
        session = sessions.get(session_id) if session_id else None
        if session is not None:
            principal, expires_at = session
            if expires_at > time.monotonic():
                same_origin_projection = (
                    request.method == "POST"
                    and request.url.path == "/v1/snapshots/project"
                    and principal.synthetic_demo
                    and is_same_origin_loopback_request(request)
                )
                safe_reads = (
                    (request.method == "GET" and (
                        request.url.path in {
                            "/v1/evidence/options",
                            "/v1/evidence/music-preference",
                            "/v1/moonphase/current",
                            "/v1/moonphase/journey",
                            "/v1/moonphase/geometry",
                            "/v1/moonphase/directional-geometry",
                            "/v1/moonphase/current/directional",
                        }
                        or re.fullmatch(r"/v1/requests/[^/]+/items/\d+", request.url.path)
                        or re.fullmatch(r"/v1/moonphase/current/animals/[a-z0-9_]+/detail", request.url.path)
                        or re.fullmatch(r"/v1/moonphase/current/cells/.+", request.url.path)
                        or re.fullmatch(r"/v1/snapshots/[^/]+", request.url.path)
                        or re.fullmatch(r"/v1/snapshots/[^/]+/cells/[^/]+/(evidence|lineage)", request.url.path)
                    ))
                    or (request.method == "POST" and request.url.path == "/v1/evidence/search")
                    or same_origin_projection
                )
                if not safe_reads:
                    raise HTTPException(403, "demo session cannot access this operation")
                return principal
            sessions.pop(session_id, None)
        raise HTTPException(401, "unauthorized", headers={"WWW-Authenticate": "Bearer"})
    if credentials.scheme.lower() != "bearer":
        raise HTTPException(401, "unauthorized", headers={"WWW-Authenticate": "Bearer"})
    if not credentials.credentials.isascii():
        raise HTTPException(401, "unauthorized", headers={"WWW-Authenticate": "Bearer"})

    match: Principal | None = None
    for token, principal in request.app.state.principals.items():
        if secrets.compare_digest(credentials.credentials, token):
            match = principal
    if match is None:
        raise HTTPException(401, "unauthorized", headers={"WWW-Authenticate": "Bearer"})
    return match
