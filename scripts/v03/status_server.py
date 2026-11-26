"""Serve the local v0.3 operator page and its content-free status projection."""

from __future__ import annotations

from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import re
from urllib.parse import urlsplit

PROJECT_ROOT = Path(os.environ.get("EIDOS_PROJECT_ROOT", "/opt/airflow/project"))
ARTIFACT_ROOT = Path(os.environ.get("EIDOS_ARTIFACT_ROOT", "/opt/airflow"))
WEB_ROOT = PROJECT_ROOT / "prototypes" / "v03"
STATUS_FILE = ARTIFACT_ROOT / "artifacts" / "v03" / "operator-status" / "latest-attempt.json"
SAFE_IDENTIFIER = re.compile(r"^[A-Za-z0-9_.:-]{1,160}$")
SAFE_HASH = re.compile(r"^[0-9a-f]{64}$")
SAFE_KEY = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
ATTEMPT_STATES = {"not_run", "running", "succeeded", "partial_success", "failed", "cancelled"}
STAGE_STATES = {"not_run", "queued", "running", "succeeded", "failed", "up_for_retry", "cancelled"}
ERROR_CATEGORIES = {"input_validation", "schema_validation", "transient_infrastructure", "permanent_processing", "cancelled"}


def _timestamp(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return None
    return parsed.isoformat().replace("+00:00", "Z")


def _safe_identifier(value: object) -> str | None:
    if isinstance(value, str) and SAFE_IDENTIFIER.fullmatch(value):
        return value
    return None


def _safe_counts(value: object) -> dict[str, object] | None:
    if not isinstance(value, dict):
        return None
    result: dict[str, object] = {}
    for key, count in value.items():
        if not isinstance(key, str) or not SAFE_KEY.fullmatch(key):
            continue
        if isinstance(count, int) and not isinstance(count, bool) and 0 <= count <= 10_000_000:
            result[key] = count
        elif isinstance(count, dict):
            nested = {
                nested_key: nested_count
                for nested_key, nested_count in count.items()
                if isinstance(nested_key, str)
                and SAFE_KEY.fullmatch(nested_key)
                and isinstance(nested_count, int)
                and not isinstance(nested_count, bool)
                and 0 <= nested_count <= 10_000_000
            }
            result[key] = nested
    return result


def status_payload() -> dict[str, object]:
    try:
        source = json.loads(STATUS_FILE.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError):
        source = {}
    source_attempt = source.get("latest_attempt", {}) if isinstance(source, dict) else {}
    if not isinstance(source_attempt, dict):
        source_attempt = {}
    states = source_attempt.get("stage_states", {})
    if not isinstance(states, dict):
        states = {}
    safe_states = {
        stage: states.get(stage) if isinstance(states.get(stage), str) and states.get(stage) in STAGE_STATES else "not_run"
        for stage in ("validate_release", "aggregate", "validate_artifact", "publish")
    }
    state = source_attempt.get("state")
    safe_error = source_attempt.get("safe_error_category")
    attempt: dict[str, object] = {
        "attempt_id": _safe_identifier(source_attempt.get("attempt_id")),
        "run_key": source_attempt.get("run_key") if isinstance(source_attempt.get("run_key"), str) and SAFE_HASH.fullmatch(source_attempt["run_key"]) else None,
        "release_id": source_attempt.get("release_id") if _safe_identifier(source_attempt.get("release_id")) else None,
        "state": state if isinstance(state, str) and state in ATTEMPT_STATES else "not_run",
        "attempt_number": source_attempt.get("attempt_number") if isinstance(source_attempt.get("attempt_number"), int) and source_attempt["attempt_number"] > 0 else 1,
        "started_at": _timestamp(source_attempt.get("started_at")),
        "finished_at": _timestamp(source_attempt.get("finished_at")),
        "stage_states": safe_states,
        "safe_error_category": safe_error if isinstance(safe_error, str) and safe_error in ERROR_CATEGORIES else None,
    }
    counts = _safe_counts(source_attempt.get("aggregate_counts"))
    if counts is not None:
        attempt["aggregate_counts"] = counts
    source_success = source.get("last_successful_artifact") if isinstance(source, dict) else None
    successful: dict[str, str] | None = None
    if isinstance(source_success, dict):
        release_id = _safe_identifier(source_success.get("release_id"))
        run_key = source_success.get("run_key")
        schema = source_success.get("artifact_schema_version")
        version = source_success.get("artifact_version")
        checksum = source_success.get("artifact_checksum")
        published_at = _timestamp(source_success.get("published_at"))
        if (
            release_id
            and isinstance(run_key, str) and SAFE_HASH.fullmatch(run_key)
            and _safe_identifier(schema)
            and _safe_identifier(version)
            and isinstance(checksum, str) and SAFE_HASH.fullmatch(checksum)
            and published_at
        ):
            successful = {
                "release_id": release_id,
                "run_key": run_key,
                "artifact_schema_version": schema,
                "artifact_version": version,
                "artifact_checksum": checksum,
                "published_at": published_at,
            }
    return {"schema_version": 1, "latest_attempt": attempt, "last_successful_artifact": successful}


class StatusHandler(BaseHTTPRequestHandler):
    """Small allowlisted HTTP surface with no request-path logging."""

    server_version = "EIDOS-v03-local"
    sys_version = ""

    def log_message(self, format: str, *args: object) -> None:
        return

    def _send(self, body: bytes, content_type: str) -> None:
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:
        path = urlsplit(self.path).path
        if path == "/api/v03/batch/status":
            body = json.dumps(status_payload(), separators=(",", ":")).encode("utf-8")
            self._send(body, "application/json; charset=utf-8")
            return
        assets = {
            "/": ("index.html", "text/html; charset=utf-8"),
            "/index.html": ("index.html", "text/html; charset=utf-8"),
            "/app.js": ("app.js", "text/javascript; charset=utf-8"),
            "/styles.css": ("styles.css", "text/css; charset=utf-8"),
        }
        asset = assets.get(path)
        if asset is None:
            self.send_error(404)
            return
        file_path = (WEB_ROOT / asset[0]).resolve()
        if file_path.parent != WEB_ROOT.resolve() or not file_path.is_file():
            self.send_error(404)
            return
        self._send(file_path.read_bytes(), asset[1])


def serve(host: str = "127.0.0.1", port: int = 8767) -> None:
    if not WEB_ROOT.is_dir():
        raise RuntimeError("V03_UI_NOT_FOUND")
    ThreadingHTTPServer((host, port), StatusHandler).serve_forever()


if __name__ == "__main__":
    bind_host = os.environ.get("V03_STATUS_HOST", "127.0.0.1")
    bind_port = int(os.environ.get("V03_STATUS_PORT", "8767"))
    serve(bind_host, bind_port)
