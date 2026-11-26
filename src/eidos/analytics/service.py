"""Read-only loopback service for validated v0.4 aggregate publications."""

from __future__ import annotations

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import re
from typing import Any
from urllib.parse import parse_qs, urlsplit

import duckdb

from eidos.analytics.artifacts import (
    list_published_artifacts,
    load_latest_attempt,
)
from eidos.analytics.quality import validate_aggregate_rows


API_PATH = "/api/v04/analytics"
_SHA256 = re.compile(r"[0-9a-f]{64}\Z")
_ASSETS = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/app.js": ("app.js", "text/javascript; charset=utf-8"),
    "/styles.css": ("styles.css", "text/css; charset=utf-8"),
}


class AnalyticsServiceError(RuntimeError):
    """A content-free local read-service failure."""

    def __init__(self, code: str) -> None:
        self.code = code
        super().__init__(code)


def build_analytics_payload(repository_root: Path, run_key: str | None = None) -> dict[str, object]:
    """Return validated attempt/artifact metadata and aggregate rows only."""
    try:
        root = repository_root.resolve(strict=True)
    except (OSError, RuntimeError):
        raise AnalyticsServiceError("ANALYTICS_STORAGE_UNAVAILABLE") from None
    try:
        latest_attempt = load_latest_attempt(root)
        artifacts = list_published_artifacts(root)
    except Exception:
        raise AnalyticsServiceError("ANALYTICS_STORAGE_UNAVAILABLE") from None

    artifacts = tuple(sorted(artifacts, key=lambda item: (item.published_at, item.run_key), reverse=True))
    available = [_artifact_summary(item) for item in artifacts]
    requested = run_key
    selected = next((item for item in artifacts if item.run_key == requested), None) if requested else (artifacts[0] if artifacts else None)

    attempt = {
        "attempt_id": latest_attempt.get("attempt_id") if latest_attempt else None,
        "run_key": latest_attempt.get("run_key") if latest_attempt else None,
        "state": latest_attempt.get("state", "not_run") if latest_attempt else "not_run",
        "started_at": latest_attempt.get("started_at") if latest_attempt else None,
        "finished_at": latest_attempt.get("finished_at") if latest_attempt else None,
        "safe_error_code": latest_attempt.get("safe_error_code") if latest_attempt else None,
    }
    return {
        "schema_version": 1,
        "latest_attempt": attempt,
        "available_artifacts": available,
        "selected_artifact": _selected_artifact(selected) if selected else None,
    }


def _artifact_summary(artifact: Any) -> dict[str, object]:
    return {
        "release_id": artifact.release_id,
        "run_key": artifact.run_key,
        "manifest_version": artifact.manifest["manifest_version"],
        "schema_version": artifact.schema_version,
        "transform_version": artifact.transform_version,
        "engine_version": artifact.duckdb_version,
        "parquet_checksum": artifact.parquet_sha256,
        "row_count": artifact.row_count,
        "dimensions": list(artifact.dimensions),
        "published_at": artifact.published_at,
        "analysis_period": None,
    }


def _selected_artifact(artifact: Any) -> dict[str, object]:
    connection = duckdb.connect(database=":memory:")
    try:
        relation = connection.read_parquet(str(artifact.artifact_path))
        names = relation.columns
        if set(names) != {
            "source_release_id", "source_sha256", "run_key", "transform_version", "schema_version",
            "dimension", "bucket", "record_count", "denominator",
        }:
            raise AnalyticsServiceError("PUBLISHED_SCHEMA_INVALID")
        rows = [dict(zip(names, values)) for values in relation.fetchall()]
        denominator = int(rows[0]["denominator"]) if rows else 0
        validate_aggregate_rows(rows, denominator)
    except AnalyticsServiceError:
        raise
    except Exception:
        raise AnalyticsServiceError("PUBLISHED_ARTIFACT_UNAVAILABLE") from None
    finally:
        connection.close()
    if len(rows) != artifact.row_count:
        raise AnalyticsServiceError("PUBLISHED_ROW_COUNT_INVALID")
    return {
        **_artifact_summary(artifact),
        "aggregate_rows": rows,
        "denominator": denominator,
        "caveats": [
            "Counts describe the pinned project-owned synthetic release only.",
            "Missing locale and event-time status remain unknown; no cohort inference is supported.",
        ],
    }


def make_handler(repository_root: Path, static_root: Path) -> type[BaseHTTPRequestHandler]:
    """Create a GET-only handler pinned to repository-owned static assets."""
    root = repository_root.resolve(strict=True)
    assets = static_root.resolve(strict=True)
    if assets != (root / "prototypes" / "v04").resolve(strict=True):
        raise AnalyticsServiceError("STATIC_ROOT_NOT_ALLOWED") from None

    class Handler(BaseHTTPRequestHandler):
        server_version = "EIDOS-v04"
        sys_version = ""

        def do_GET(self) -> None:  # noqa: N802 - stdlib handler API
            request = urlsplit(self.path)
            if request.path == API_PATH:
                self._serve_api(parse_qs(request.query, keep_blank_values=True))
                return
            asset = _ASSETS.get(request.path)
            if asset is None:
                self._send_json(404, {"error": "NOT_FOUND"})
                return
            path = assets / asset[0]
            try:
                if path.is_symlink() or path.resolve(strict=True).parent != assets:
                    raise OSError
                body = path.read_bytes()
            except OSError:
                self._send_json(404, {"error": "NOT_FOUND"})
                return
            self.send_response(200)
            self.send_header("Content-Type", asset[1])
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            self.wfile.write(body)

        def _serve_api(self, query: dict[str, list[str]]) -> None:
            if set(query) - {"run_key"} or len(query.get("run_key", [])) > 1:
                self._send_json(400, {"error": "QUERY_INVALID"})
                return
            requested = query.get("run_key", [None])[0]
            if requested is not None and not _SHA256.fullmatch(requested):
                self._send_json(400, {"error": "RUN_KEY_INVALID"})
                return
            try:
                payload = build_analytics_payload(root, requested)
            except AnalyticsServiceError as error:
                self._send_json(503, {"error": error.code})
                return
            self._send_json(200, payload)

        def _send_json(self, status: int, value: dict[str, object]) -> None:
            body = json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, format: str, *args: object) -> None:
            # Request paths and query values are not written to logs.
            return

        def do_POST(self) -> None:  # noqa: N802 - stdlib handler API
            self._send_json(405, {"error": "METHOD_NOT_ALLOWED"})

        do_PUT = do_POST
        do_DELETE = do_POST

    return Handler


def serve_local(repository_root: Path, *, port: int = 8768) -> None:
    """Serve the read-only demo on IPv4 loopback only."""
    if not isinstance(port, int) or isinstance(port, bool) or not 0 <= port <= 65535:
        raise AnalyticsServiceError("PORT_INVALID")
    root = repository_root.resolve(strict=True)
    handler = make_handler(root, root / "prototypes" / "v04")
    server = ThreadingHTTPServer(("127.0.0.1", port), handler)
    try:
        server.serve_forever()
    finally:
        server.server_close()
