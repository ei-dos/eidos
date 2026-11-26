"""Loopback-only HTTP adapter for the persistent synthetic M4/M6 demo."""

from __future__ import annotations

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import tempfile
from typing import Any
from urllib.parse import urlsplit

from eidos.api.grounded_answers import GroundedAnswerApplication
from eidos.ingestion.synthetic_import_coordinator import TrustedPrincipal
from eidos.worker.m4_synthetic_path import process_m4_synthetic_journey


SOURCE_IMPORT_ID = "synthetic-import-m8-local-demo-v1"
STATE_PATH_ENV = "EIDOS_M8_DEMO_STATE_PATH"
MAX_REQUEST_BYTES = 16 * 1024
_ROOT = Path(__file__).resolve().parents[3]
_M5_ASSETS = {
    "/": ("prototypes/m5/index.html", "text/html; charset=utf-8"),
    "/index.html": ("prototypes/m5/index.html", "text/html; charset=utf-8"),
    "/app.js": ("prototypes/m5/app.js", "text/javascript; charset=utf-8"),
    "/styles.css": ("prototypes/m5/styles.css", "text/css; charset=utf-8"),
    "/evals/fixtures/m4-synthetic-journey-v1.json": (
        "evals/fixtures/m4-synthetic-journey-v1.json", "application/json; charset=utf-8"
    ),
    "/evals/fixtures/ulm-synthetic-v1.json": (
        "evals/fixtures/ulm-synthetic-v1.json", "application/json; charset=utf-8"
    ),
}


def _load_fixture(name: str) -> dict[str, Any]:
    value = json.loads((_ROOT / "evals" / "fixtures" / name).read_text(encoding="utf-8"))
    if not isinstance(value, dict):
        raise ValueError("INVALID_SYNTHETIC_FIXTURE")
    return value


def _journey_record(source: dict[str, Any], registry: dict[str, Any]) -> dict[str, Any]:
    result = process_m4_synthetic_journey(source, registry)
    message = source["message"]
    mapping = result["ulm_mapping"]
    concept_id = mapping.get("concept_id")
    if isinstance(concept_id, str):
        concept = next(
            (item for item in registry["concepts"] if item.get("concept_id") == concept_id),
            None,
        )
        if concept is not None and isinstance(concept.get("label"), str):
            mapping = {**mapping, "concept_label": concept["label"]}
    return {
        "fixture_id": source["fixture_id"],
        "user_id": source["user_id"],
        "source_import_id": SOURCE_IMPORT_ID,
        "source": {
            "message_id": message["id"],
            "content_part_id": message["content_part_id"],
            "role": message["role"],
            "text": message["text"],
        },
        "pdm_observation": result["pdm_observation"],
        "ulm_mapping": mapping,
        "moonphase": result["moonphase"],
        "registry_version": registry["registry_version"],
    }


class _JourneyRepository:
    """Build the M6 row from the persisted, approved M4 synthetic journey."""

    def __init__(self, journey: dict[str, Any] | None) -> None:
        self.journey = journey

    def list_candidate_exploration_records_for_import(
        self, user_id: str, source_import_id: str
    ) -> list[dict[str, Any]]:
        journey = self.journey
        if (
            journey is None
            or journey.get("user_id") != user_id
            or journey.get("source_import_id") != source_import_id
        ):
            return []
        observation = journey["pdm_observation"]
        source = journey["source"]
        evidence = observation["evidence"]
        message = {
            "message_id": source["message_id"],
            "source_message_id": source["message_id"],
            "source_import_id": source_import_id,
            "role": source["role"],
            "event_time": observation["event_time"],
            "source_message_time": observation["event_time"],
            "content_parts": [{
                "content_part_id": source["content_part_id"],
                "type": "text",
                "text": source["text"],
            }],
        }
        candidate = {
            "observation_candidate_id": observation["id"],
            "source_import_id": source_import_id,
            "dimension_id": observation["dimension_id"],
            "claim": observation["claim"],
            "candidate_status": "evidence_validated",
        }
        span = {
            "evidence_span_id": evidence["id"],
            "observation_candidate_id": observation["id"],
            "source_import_id": source_import_id,
            "message_id": source["message_id"],
            "content_part_id": evidence["content_part_id"],
            "start_offset": evidence["start_offset"],
            "end_offset": evidence["end_offset"],
            "validation_status": "valid",
            "attribution_status": "direct_evidence",
            "label_verification": "verified",
        }
        return [{"candidate": candidate, "evidence_spans": [span], "source_messages": [message]}]


class SyntheticJourneyStore:
    """Persist only the checked-in synthetic M4 result as local JSON state."""

    def __init__(self, state_path: str | os.PathLike[str] | None = None) -> None:
        configured = state_path or os.environ.get(STATE_PATH_ENV)
        self.path = Path(configured) if configured else Path(tempfile.gettempdir()) / "eidos-m8-local-demo" / "state.json"

    def get_state(self) -> dict[str, Any]:
        journey = self._read_journey()
        return {"status": "ready" if journey is not None else "empty", "journey": journey}

    def initialize(self) -> dict[str, Any]:
        source = _load_fixture("m4-synthetic-journey-v1.json")
        registry = _load_fixture("ulm-synthetic-v1.json")
        if source.get("fixture_status") != "synthetic_only":
            raise ValueError("SYNTHETIC_FIXTURE_REQUIRED")
        journey = _journey_record(source, registry)
        encoded = json.dumps(journey, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", dir=self.path.parent,
            prefix=self.path.name + ".", suffix=".tmp", delete=False,
        ) as temporary:
            temporary.write(encoded)
            temporary_path = Path(temporary.name)
        os.replace(temporary_path, self.path)
        return {"status": "ready", "journey": journey}

    def reset(self) -> dict[str, Any]:
        try:
            self.path.unlink()
        except FileNotFoundError:
            pass
        return {"status": "empty", "journey": None}

    def answer(self, question: str) -> dict[str, Any]:
        journey = self._read_journey()
        application = GroundedAnswerApplication(repository=_JourneyRepository(journey))
        response = application.answer(
            question,
            principal=TrustedPrincipal(
                journey["user_id"] if journey is not None else "synthetic-demo-empty", True
            ),
            source_import_id=SOURCE_IMPORT_ID,
        )
        if response.status_code != 200:
            raise ValueError("INVALID_SYNTHETIC_ANSWER_REQUEST")
        return dict(response.body)

    def _read_journey(self) -> dict[str, Any] | None:
        try:
            value = json.loads(self.path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return None
        if not isinstance(value, dict) or set(value) != {
            "fixture_id", "user_id", "source_import_id", "source", "pdm_observation",
            "ulm_mapping", "moonphase", "registry_version",
        }:
            raise ValueError("INVALID_LOCAL_SYNTHETIC_STATE")
        return value


def _local_origin(origin: str | None) -> str | None:
    if not origin:
        return None
    try:
        parsed = urlsplit(origin)
    except ValueError:
        return None
    if (
        parsed.scheme == "http"
        and parsed.hostname in {"127.0.0.1", "localhost", "::1"}
        and parsed.username is None
        and parsed.password is None
        and parsed.path == ""
        and parsed.query == ""
        and parsed.fragment == ""
    ):
        return origin
    return None


def _local_host(host: str | None) -> bool:
    if not host:
        return False
    try:
        parsed = urlsplit("//" + host)
    except ValueError:
        return False
    return (
        parsed.hostname in {"127.0.0.1", "localhost"}
        and parsed.username is None
        and parsed.password is None
        and parsed.path == ""
        and parsed.query == ""
        and parsed.fragment == ""
    )


def make_server(
    host: str = "127.0.0.1",
    port: int = 8765,
    state_path: str | os.PathLike[str] | None = None,
) -> ThreadingHTTPServer:
    """Create a testable loopback-only server with explicit persistent state path."""
    if host != "127.0.0.1":
        raise ValueError("LOOPBACK_BIND_REQUIRED")
    journey_store = SyntheticJourneyStore(state_path)

    class Handler(BaseHTTPRequestHandler):
        server_version = "EidosSyntheticDemo/1"

        def log_message(self, _format: str, *_args: object) -> None:
            return

        def end_headers(self) -> None:
            origin = _local_origin(self.headers.get("Origin"))
            if origin:
                self.send_header("Access-Control-Allow-Origin", origin)
                self.send_header("Vary", "Origin")
                self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
                self.send_header("Access-Control-Allow-Headers", "Content-Type")
            self.send_header("Cache-Control", "no-store")
            super().end_headers()

        def do_OPTIONS(self) -> None:
            if not self._request_is_local():
                return
            self.send_response(204)
            self.end_headers()

        def do_GET(self) -> None:
            if not self._request_is_local():
                return
            route = urlsplit(self.path).path
            if route in _M5_ASSETS:
                self._send_static(route)
                return
            if route != "/api/state":
                self._send_json(404, {"error": "not_found"})
                return
            try:
                self._send_json(200, journey_store.get_state())
            except (OSError, ValueError, json.JSONDecodeError):
                self._send_json(500, {"error": "local_state_unavailable"})

        def do_POST(self) -> None:
            if not self._request_is_local():
                return
            route = urlsplit(self.path).path
            body = self._read_json_object()
            if body is None:
                return
            try:
                if route == "/api/initialize":
                    self._send_json(200, journey_store.initialize())
                elif route == "/api/reset":
                    self._send_json(200, journey_store.reset())
                elif route == "/api/answer":
                    question = body.get("question")
                    if not isinstance(question, str):
                        self._send_json(400, {"error": "input_validation"})
                    else:
                        self._send_json(200, journey_store.answer(question))
                else:
                    self._send_json(404, {"error": "not_found"})
            except (OSError, ValueError, json.JSONDecodeError):
                self._send_json(500, {"error": "local_demo_operation_failed"})

        def _read_json_object(self) -> dict[str, Any] | None:
            raw_length = self.headers.get("Content-Length", "0")
            try:
                length = int(raw_length)
            except ValueError:
                self._send_json(400, {"error": "input_validation"})
                return None
            if length < 0 or length > MAX_REQUEST_BYTES:
                self._send_json(413, {"error": "payload_too_large"})
                return None
            if length == 0:
                return {}
            try:
                value = json.loads(self.rfile.read(length))
            except (json.JSONDecodeError, UnicodeDecodeError):
                self._send_json(400, {"error": "input_validation"})
                return None
            if not isinstance(value, dict):
                self._send_json(400, {"error": "input_validation"})
                return None
            return value

        def _request_is_local(self) -> bool:
            if not _local_host(self.headers.get("Host")):
                self._send_json(403, {"error": "loopback_host_required"})
                return False
            origin = self.headers.get("Origin")
            if origin is not None and _local_origin(origin) is None:
                self._send_json(403, {"error": "local_origin_required"})
                return False
            return True

        def _send_static(self, route: str) -> None:
            relative_path, content_type = _M5_ASSETS[route]
            try:
                content = (_ROOT / relative_path).read_bytes()
            except OSError:
                self._send_json(500, {"error": "local_demo_asset_unavailable"})
                return
            self.send_response(200)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(content)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(content)

        def _send_json(self, status: int, body: dict[str, Any]) -> None:
            encoded = json.dumps(body, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(encoded)))
            self.end_headers()
            self.wfile.write(encoded)

    return ThreadingHTTPServer((host, port), Handler)


def serve(
    *, host: str = "127.0.0.1", port: int = 8765,
    state_path: str | os.PathLike[str] | None = None,
) -> None:
    """Serve until interrupted, persisting state at the configured local path."""
    server = make_server(host=host, port=port, state_path=state_path)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    serve()
