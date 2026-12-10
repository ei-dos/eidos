from __future__ import annotations

import importlib
from pathlib import Path
import secrets
import socket
from threading import Thread
import time
from urllib.error import HTTPError
from urllib.request import urlopen

import pytest
import uvicorn
from starlette.routing import Mount


@pytest.fixture
def loopback_ui(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    token = secrets.token_urlsafe(32)
    monkeypatch.setenv("EIDOS_DATABASE_URL", "postgresql+psycopg://unused:unused@127.0.0.1/unused")
    monkeypatch.setenv("EIDOS_API_PRINCIPALS_JSON", f'{{"{token}":"synthetic-ui-tenant"}}')
    api_module = importlib.import_module("eidos.api.app")
    app = api_module.app
    ui_mount = next(
        route for route in app.routes if isinstance(route, Mount) and route.path == "/ui"
    )
    previous_static_app = ui_mount.app
    previous_directory = previous_static_app.directory
    previous_directories = previous_static_app.all_directories

    asset_directory = tmp_path / "dist"
    asset_directory.mkdir()
    index = b"<!doctype html><title>Synthetic UI asset</title>"
    (asset_directory / "index.html").write_bytes(index)
    (tmp_path / "secret.txt").write_text("outside static root", encoding="utf-8")
    (asset_directory / "escape.txt").symlink_to(tmp_path / "secret.txt")
    missing_directory = tmp_path / "missing-build"
    ui_mount.app.directory = missing_directory
    ui_mount.app.all_directories = [str(missing_directory)]

    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    server = uvicorn.Server(
        uvicorn.Config(app, host="127.0.0.1", port=port, log_level="error")
    )
    thread = Thread(target=server.run, name="eidos-ui-test-server", daemon=True)
    thread.start()
    deadline = time.monotonic() + 10
    try:
        while time.monotonic() < deadline and not server.started:
            if not thread.is_alive():
                raise RuntimeError("Loopback Uvicorn exited before startup")
            time.sleep(0.02)
        if not server.started:
            raise RuntimeError("Loopback Uvicorn did not start")
        yield (
            f"http://127.0.0.1:{port}",
            token,
            index,
            ui_mount,
            previous_static_app,
            asset_directory,
        )
    finally:
        server.should_exit = True
        thread.join(timeout=5)
        ui_mount.app = previous_static_app
        previous_static_app.directory = previous_directory
        previous_static_app.all_directories = previous_directories
        if thread.is_alive():
            raise RuntimeError("Loopback Uvicorn did not stop")
        # create_app's lifespan disposes this app's engine on server shutdown.


def _get(base_url: str, path: str) -> tuple[int, dict[str, str], bytes]:
    try:
        response = urlopen(base_url + path, timeout=5)
    except HTTPError as error:
        response = error
    return (
        response.status,
        {key.lower(): value for key, value in response.headers.items()},
        response.read(),
    )


def test_same_origin_ui_assets_are_safe_and_no_store(loopback_ui) -> None:
    (
        base_url,
        token,
        expected_asset,
        ui_mount,
        production_static_app,
        asset_directory,
    ) = loopback_ui

    status, headers, _ = _get(base_url, "/ui/")
    assert status == 404
    assert headers["cache-control"] == "no-store"

    assert ui_mount.app is production_static_app
    production_static_app.directory = asset_directory
    production_static_app.all_directories = [str(asset_directory)]

    status, headers, body = _get(base_url, "/ui/")
    assert status == 200
    assert headers["cache-control"] == "no-store"
    assert body == expected_asset
    assert token.encode() not in body
    assert b"synthetic-ui-tenant" not in body

    for path in ("/ui/missing.js", "/ui/%2e%2e/secret.txt", "/ui/escape.txt"):
        status, headers, body = _get(base_url, path)
        assert status == 404
        assert headers["cache-control"] == "no-store"
        assert body != b"outside static root"
