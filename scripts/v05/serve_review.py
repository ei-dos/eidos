"""Serve the local synthetic annotation UI with a validated release binding."""

from __future__ import annotations

from http.server import BaseHTTPRequestHandler, HTTPServer
import json
from pathlib import Path

from eidos.dataset.config import load_dataset_config
from eidos.dataset.pipeline import load_released_source_record
from eidos.dataset.releases import MANIFEST_RELATIVE_PATH, browser_release_descriptor
from eidos.dataset.rights import SYNTHETIC_PURPOSE


REPOSITORY_ROOT = Path(__file__).resolve().parents[2]
UI_ROOT = REPOSITORY_ROOT / "prototypes" / "v05"


def create_server() -> HTTPServer:
    """Validate the pinned fixture, then bind the read-only UI to loopback."""
    loaded = load_released_source_record(
        MANIFEST_RELATIVE_PATH,
        REPOSITORY_ROOT,
        requested_purpose=SYNTHETIC_PURPOSE,
    )
    config = load_dataset_config(loaded.release)
    if config.version not in {"v05-dataset-config-v1", "v05-dataset-config-v2"}:
        raise ValueError("CONFIG_VERSION_UNSUPPORTED")
    descriptor = json.dumps(
        browser_release_descriptor(loaded.release),
        sort_keys=True,
        separators=(",", ":"),
    ).replace("<", "\\u003c")

    class ReviewHandler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            if self.path == "/":
                self._send_html(descriptor)
                return
            assets = {"/app.js": "app.js", "/styles.css": "styles.css"}
            name = assets.get(self.path)
            if name is None:
                self.send_error(404)
                return
            content_type = "text/javascript; charset=utf-8" if name.endswith(".js") else "text/css; charset=utf-8"
            self._send_file(UI_ROOT / name, content_type)

        def _send_html(self, release_descriptor: str) -> None:
            page = (UI_ROOT / "index.html").read_text(encoding="utf-8")
            app_tag = '<script defer src="app.js"></script>'
            if page.count(app_tag) != 1:
                self.send_error(500)
                return
            binding_tag = f"<script>window.__EIDOS_V05_RELEASE_DESCRIPTOR__={release_descriptor};</script>"
            page = page.replace(app_tag, binding_tag + app_tag)
            payload = page.encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(payload)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(payload)

        def _send_file(self, path: Path, content_type: str) -> None:
            try:
                payload = path.read_bytes()
            except OSError:
                self.send_error(404)
                return
            self.send_response(200)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(payload)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(payload)

        def log_message(self, _format: str, *args: object) -> None:
            return

    return HTTPServer(("127.0.0.1", 0), ReviewHandler)


def main() -> None:
    server = create_server()
    print(f"Synthetic review UI: http://127.0.0.1:{server.server_port}/")
    print("Bound to loopback; pinned synthetic release validated; no user data or hosted AI.")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
