from __future__ import annotations

import base64
import hashlib
import math
import struct
import time
from itertools import islice
from types import SimpleNamespace

from fastapi import FastAPI
from fastapi.testclient import TestClient

from eidos.api.auth import Principal
from eidos.api.routes.moonphase import register_moonphase_routes
from eidos.api.routes.session import register_session_routes
from eidos.moonphase.directional import ADDRESS_VERSION, LAYOUT_VERSION, iter_direction_addresses
from eidos.moonphase.geometry import load_approved_geometry
from eidos.paths import ONTOLOGY_CATALOG_ROOT
from eidos.pdm.meaning_catalog import load_approved_catalog


class _SyntheticPilotIdentityStore:
    def __init__(self):
        self.sessions = {}

    def authenticate(self, *, user_id: str, password: str):
        if (user_id, password) != ("geometry-user", "synthetic geometry password"):
            return None
        token = "synthetic-pilot-session"
        self.sessions[token] = SimpleNamespace(
            tenant_id="synthetic-pilot-tenant", user_id=user_id,
            profile_id="eidos-v08-local-pilot", role="user",
            expires_at=time.monotonic() + 3600,
        )
        return token

    def resolve_session(self, token: str):
        principal = self.sessions.get(token)
        if principal is not None and principal.expires_at > time.monotonic():
            return principal
        return None


def test_authenticated_directional_geometry_returns_packed_xyz_and_index_manifest():
    app = FastAPI()
    app.state.demo_sessions = {}
    app.state.principals = {
        "synthetic-geometry-token": Principal("synthetic-geometry", synthetic_demo=True),
        "ordinary-token": Principal("synthetic-ordinary"),
    }
    app.state.pilot_identity_store = _SyntheticPilotIdentityStore()
    register_session_routes(
        app, demo_principal=Principal("synthetic-demo", synthetic_demo=True),
    )
    register_moonphase_routes(app, None, "unused-synthetic-version")

    with TestClient(
        app, base_url="http://127.0.0.1", client=("127.0.0.1", 48218),
    ) as client:
        path = "/v1/moonphase/directional-geometry"
        assert client.get(path).status_code == 401
        assert client.get(path, headers={
            "Authorization": "Bearer ordinary-token",
        }).status_code == 403
        assert client.post("/v1/session", headers={
            "Origin": "http://127.0.0.1",
        }).status_code == 204
        response = client.get(path)
        assert client.get(path, headers={
            "If-None-Match": response.headers["etag"],
        }).status_code == 304

    with TestClient(
        app, base_url="http://127.0.0.1", client=("127.0.0.1", 48219),
    ) as pilot_client:
        assert pilot_client.post(
            "/v1/session/login",
            json={"user_id": "geometry-user", "password": "synthetic geometry password"},
            headers={"Origin": "http://127.0.0.1"},
        ).status_code == 204
        pilot_response = pilot_client.get(path)
        assert pilot_response.status_code == 200

    assert response.status_code == 200
    body = response.json()
    assert body["address_version"] == ADDRESS_VERSION
    assert body["layout_version"] == LAYOUT_VERSION
    assert body["position_count"] == 1_080_000
    assert response.headers["cache-control"] == "private, max-age=0, must-revalidate"
    positions = base64.b64decode(body["positions_f32le_base64"], validate=True)
    assert len(positions) == 1_080_000 * 12
    assert hashlib.sha256(positions).hexdigest() == body["positions_sha256"]
    manifest = body["index_manifest"]
    assert manifest["layout_version"] == LAYOUT_VERSION
    assert len(manifest["meanings"]) == 10_800
    first = manifest["meanings"][0]
    assert first["center_index"] == 0
    assert len(first["spoke_axes"]) == 11
    assert first["spoke_axes"][0]["first_index"] == 1
    assert first["spoke_axes"][-1]["last_index"] == 99
    assert manifest["meanings"][1]["center_index"] == 100
    geometry = load_approved_geometry(load_approved_catalog(ONTOLOGY_CATALOG_ROOT))
    assert first["meaning_id"] == geometry.slots[0].production_id
    assert manifest["meanings"][1]["meaning_id"] == geometry.slots[1].production_id
    sample_addresses = tuple(islice(iter_direction_addresses(geometry), 101))
    for index in (0, 1, 99, 100):
        assert positions[index * 12:(index + 1) * 12] == struct.pack(
            "<fff", *sample_addresses[index].coordinates,
        )
    for index in (0, 1, 99, 100, 1_079_999):
        xyz = struct.unpack_from("<fff", positions, index * 12)
        assert all(math.isfinite(value) for value in xyz)
        assert math.isclose(math.sqrt(sum(value * value for value in xyz)), 1.0, abs_tol=1e-5)
