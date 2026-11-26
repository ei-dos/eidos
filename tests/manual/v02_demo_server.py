"""Loopback-only HTTP harness for the PostgreSQL-backed synthetic v0.2 UI."""

from __future__ import annotations

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import secrets
from urllib.parse import parse_qs, urlsplit

from eidos.api.moonphase import MoonphaseApplication
from eidos.ingestion.synthetic_import_coordinator import TrustedPrincipal
from eidos.storage import CanonicalStorage
from eidos.storage.migrations import apply_migrations
from eidos.worker.moonphase_snapshots import process_moonphase_snapshot
from tests.storage.test_multi_import_selection import _require_disposable_database


ROOT = Path(__file__).resolve().parents[2]
ASSETS = {
    "/": (ROOT / "prototypes/m5/index.html", "text/html; charset=utf-8"),
    "/app.js": (ROOT / "prototypes/m5/app.js", "text/javascript; charset=utf-8"),
    "/styles.css": (ROOT / "prototypes/m5/styles.css", "text/css; charset=utf-8"),
    "/evals/fixtures/m4-synthetic-journey-v1.json": (
        ROOT / "evals/fixtures/m4-synthetic-journey-v1.json", "application/json; charset=utf-8"
    ),
    "/evals/fixtures/ulm-synthetic-v1.json": (
        ROOT / "evals/fixtures/ulm-synthetic-v1.json", "application/json; charset=utf-8"
    ),
}


def main() -> None:
    database_url = os.environ.get("V02_SYNTHETIC_DATABASE_URL")
    tenant_id = os.environ.get("V02_SYNTHETIC_TENANT_ID")
    if not database_url or not tenant_id:
        raise SystemExit("Set V02_SYNTHETIC_DATABASE_URL and V02_SYNTHETIC_TENANT_ID.")
    _require_disposable_database(database_url)
    if not tenant_id.startswith("v02-selection-test-"):
        raise SystemExit("V02_SYNTHETIC_TENANT_ID must come from the test-only fixture seeder.")
    apply_migrations(database_url)
    storage = CanonicalStorage(database_url)
    application = MoonphaseApplication(storage=storage)
    principal = TrustedPrincipal(tenant_id, True)

    class Handler(BaseHTTPRequestHandler):
        server_version = "EidosV02SyntheticHarness/1"

        def log_message(self, _format: str, *_args: object) -> None:
            return

        def do_GET(self) -> None:
            request = urlsplit(self.path)
            asset = ASSETS.get(request.path)
            if asset is not None:
                path, content_type = asset
                self._send_bytes(200, path.read_bytes(), content_type)
                return
            query = parse_qs(request.query, strict_parsing=False)
            if request.path == "/v1/imports":
                cursor = query.get("cursor", [None])[0]
                limit_text = query.get("limit", ["50"])[0]
                try:
                    limit = int(limit_text)
                except ValueError:
                    self._send_json(400, {"error": "input_validation"})
                    return
                self._send_response(application.list_imports(
                    principal=principal, cursor=cursor, limit=limit
                ))
            elif request.path == "/v1/moon":
                self._drain_worker()
                self._send_response(application.get_moonphase(principal=principal))
            else:
                self._send_json(404, {"error": "not_found"})

        def do_PUT(self) -> None:
            if urlsplit(self.path).path != "/v1/moon/import-selection":
                self._send_json(404, {"error": "not_found"})
                return
            body = self._read_body()
            if body is None:
                return
            response = application.replace_selection(
                body, principal=principal,
                idempotency_key=self.headers.get("Idempotency-Key", ""),
            )
            self._drain_worker()
            self._send_response(response)

        def do_POST(self) -> None:
            route = urlsplit(self.path).path
            body = self._read_body()
            if body is None:
                return
            if route == "/v1/moon/answer":
                self._send_response(application.answer(body, principal=principal))
                return
            if route == "/api/reset" and body == {}:
                selection = storage.get_import_selection(tenant_id)
                response = application.replace_selection(
                    {"selected_import_ids": [],
                     "expected_selection_version": selection["selection_version"]},
                    principal=principal,
                    idempotency_key="v02-local-reset-" + secrets.token_urlsafe(18),
                )
                self._drain_worker()
                self._send_response(response)
                return
            self._send_json(404, {"error": "not_found"})

        def _drain_worker(self) -> None:
            for _ in range(100):
                if process_moonphase_snapshot(storage, tenant_id, "v02-local-worker") is None:
                    return

        def _read_body(self) -> dict | None:
            try:
                length = int(self.headers.get("Content-Length", "0"))
            except ValueError:
                self._send_json(400, {"error": "input_validation"})
                return None
            if length < 0 or length > 8192:
                self._send_json(413, {"error": "input_validation"})
                return None
            try:
                value = json.loads(self.rfile.read(length))
            except (json.JSONDecodeError, UnicodeDecodeError):
                self._send_json(400, {"error": "input_validation"})
                return None
            if not isinstance(value, dict):
                self._send_json(400, {"error": "input_validation"})
                return None
            return value

        def _send_response(self, response) -> None:
            self._send_json(response.status_code, response.body)

        def _send_json(self, status: int, value: dict) -> None:
            self._send_bytes(status, json.dumps(value, default=str).encode("utf-8"),
                             "application/json; charset=utf-8")

        def _send_bytes(self, status: int, body: bytes, content_type: str) -> None:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

    server = ThreadingHTTPServer(("127.0.0.1", int(os.environ.get("V02_SYNTHETIC_PORT", "8766"))), Handler)
    print(f"Synthetic v0.2 UI: http://127.0.0.1:{server.server_port}/?v02=1")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
