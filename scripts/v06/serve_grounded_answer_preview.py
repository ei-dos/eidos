"""Serve a loopback-only v0.6 M5 preview backed by one synthetic exact index."""

from __future__ import annotations

from http.server import BaseHTTPRequestHandler, HTTPServer
import json
from pathlib import Path
import sys
from typing import Any

from scripts.v06.build_grounded_answer_preview_data import build_lookup_preview_data


ROOT = Path(__file__).resolve().parents[2]
STATIC_FILES = {
    "/": (ROOT / "prototypes/v06/index.html", "text/html; charset=utf-8"),
    "/app.js": (ROOT / "prototypes/v06/app.js", "text/javascript; charset=utf-8"),
    "/styles.css": (ROOT / "prototypes/v06/styles.css", "text/css; charset=utf-8"),
    "/preview-data.js": (ROOT / "prototypes/v06/preview-data.js", "text/javascript; charset=utf-8"),
}
MAX_REQUEST_BYTES = 4096
MAX_QUERY_CODEPOINTS = 512


class PreviewRequestHandler(BaseHTTPRequestHandler):
    """Serve fixed assets and content-free responses from the synthetic M4 API."""

    def _reject_nonlocal_request(self) -> bool:
        expected_host = f"127.0.0.1:{self.server.server_port}"
        hosts = self.headers.get_all("Host", [])
        origins = self.headers.get_all("Origin", [])
        valid_host = len(hosts) == 1 and hosts[0] == expected_host
        valid_origin = (
            not origins and self.command == "GET"
        ) or (
            len(origins) == 1
            and origins[0] == f"http://{expected_host}"
        )
        if valid_host and valid_origin:
            return False
        self._send_json(403, {"error": "LOCAL_REQUEST_REQUIRED"})
        return True

    def do_GET(self) -> None:
        if self._reject_nonlocal_request():
            return
        asset = STATIC_FILES.get(self.path)
        if asset is None:
            self._send_json(404, {"error": "NOT_FOUND"})
            return
        path, content_type = asset
        self._send_bytes(200, path.read_bytes(), content_type)

    def do_POST(self) -> None:
        if self._reject_nonlocal_request():
            return
        if self.path != "/api/lookup":
            self._send_json(404, {"error": "NOT_FOUND"})
            return
        if self.headers.get_content_type() != "application/json":
            self._send_json(415, {"error": "JSON_REQUIRED"})
            return
        try:
            content_length = int(self.headers.get("Content-Length", ""))
        except ValueError:
            self._send_json(400, {"error": "REQUEST_INVALID"})
            return
        if content_length < 1 or content_length > MAX_REQUEST_BYTES:
            self._send_json(413, {"error": "REQUEST_SIZE_INVALID"})
            return
        try:
            payload = json.loads(self.rfile.read(content_length))
        except (json.JSONDecodeError, UnicodeDecodeError):
            self._send_json(400, {"error": "REQUEST_INVALID"})
            return
        if (
            not isinstance(payload, dict)
            or set(payload) != {"query"}
            or not isinstance(payload["query"], str)
            or len(payload["query"]) > MAX_QUERY_CODEPOINTS
        ):
            self._send_json(400, {"error": "REQUEST_INVALID"})
            return
        try:
            result = build_lookup_preview_data(payload["query"])
        except (OSError, ValueError, TypeError):
            self._send_json(500, {"error": "SYNTHETIC_PREVIEW_UNAVAILABLE"})
            return
        self._send_json(200, result)

    def log_message(self, _format: str, *_args: Any) -> None:
        """Do not write request paths, query content, or client data to logs."""

    def _send_json(self, status: int, value: dict[str, Any]) -> None:
        body = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
        self._send_bytes(status, body, "application/json; charset=utf-8")

    def _send_bytes(self, status: int, body: bytes, content_type: str) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(body)


def create_server() -> HTTPServer:
    """Bind only to loopback; port zero lets the OS choose an unused port."""
    return HTTPServer(("127.0.0.1", 0), PreviewRequestHandler)


def main() -> int:
    server = create_server()
    print(f"Local synthetic M5 preview: http://127.0.0.1:{server.server_port}/", flush=True)
    print("Scope: exact candidate lookup only; NOT_EVALUATED; no query logging", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
