from __future__ import annotations

from http.client import HTTPConnection
import json
from pathlib import Path
import tempfile
import threading
import unittest

from eidos.demo.local_backend import make_server


class LocalDemoBackendTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.state_path = Path(self.temp_dir.name) / "state.json"
        self.server = make_server(port=0, state_path=self.state_path)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.port = self.server.server_address[1]

    def tearDown(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=2)
        self.temp_dir.cleanup()

    def request(self, method: str, path: str, body: dict | None = None, headers: dict | None = None):
        connection = HTTPConnection("127.0.0.1", self.port, timeout=3)
        encoded = None if body is None else json.dumps(body).encode("utf-8")
        request_headers = {"Host": f"127.0.0.1:{self.port}"}
        if encoded is not None:
            request_headers["Content-Type"] = "application/json"
        request_headers.update(headers or {})
        connection.request(method, path, body=encoded, headers=request_headers)
        response = connection.getresponse()
        payload = response.read()
        connection.close()
        content_type = response.getheader("Content-Type", "")
        if not payload:
            decoded = None
        elif content_type.startswith("application/json"):
            decoded = json.loads(payload)
        else:
            decoded = payload.decode("utf-8")
        return response.status, decoded

    def test_initialize_persists_expected_shape_and_answer_reset_round_trip(self) -> None:
        status, initialized = self.request("POST", "/api/initialize")
        self.assertEqual(status, 200)
        self.assertEqual(initialized["status"], "ready")
        journey = initialized["journey"]
        self.assertEqual(set(journey), {
            "fixture_id", "user_id", "source_import_id", "source", "pdm_observation",
            "ulm_mapping", "moonphase", "registry_version",
        })
        self.assertEqual(journey["source"]["role"], "user")
        self.assertEqual(journey["ulm_mapping"]["mapping_confidence"], 1.0)
        self.assertEqual(journey["ulm_mapping"]["concept_label"], "Morning walk")
        self.assertEqual(journey["source"]["text"][
            journey["pdm_observation"]["evidence"]["start_offset"]:
            journey["pdm_observation"]["evidence"]["end_offset"]
        ], journey["pdm_observation"]["evidence"]["exact_text"])

        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=2)
        self.server = make_server(port=0, state_path=self.state_path)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.port = self.server.server_address[1]
        state_status, state = self.request("GET", "/api/state")
        self.assertEqual(state_status, 200)
        self.assertEqual(state, initialized)

        answer_status, answer = self.request(
            "POST", "/api/answer", {"question": "What do I enjoy about morning walks?"}
        )
        self.assertEqual(answer_status, 200)
        self.assertEqual(answer["status"], "answered")
        self.assertEqual(answer["evidence"]["exact_text"], journey["source"]["text"])

        reset_status, reset = self.request("POST", "/api/reset")
        self.assertEqual(reset_status, 200)
        self.assertEqual(reset, {"status": "empty", "journey": None})
        state_status, empty_state = self.request("GET", "/api/state")
        self.assertEqual(state_status, 200)
        self.assertEqual(empty_state, reset)

    def test_rejects_non_loopback_host_and_origin(self) -> None:
        remote_host_status, remote_host = self.request(
            "GET", "/api/state", headers={"Host": "example.com"}
        )
        self.assertEqual(remote_host_status, 403)
        self.assertEqual(remote_host, {"error": "loopback_host_required"})

        remote_origin_status, remote_origin = self.request(
            "GET", "/api/state", headers={"Origin": "https://example.com"}
        )
        self.assertEqual(remote_origin_status, 403)
        self.assertEqual(remote_origin, {"error": "local_origin_required"})

    def test_rejects_non_loopback_bind(self) -> None:
        with self.assertRaisesRegex(ValueError, "LOOPBACK_BIND_REQUIRED"):
            make_server(host="0.0.0.0", port=0, state_path=self.state_path)

    def test_serves_only_allowlisted_m5_assets(self) -> None:
        status, page = self.request("GET", "/")
        self.assertEqual(status, 200)
        self.assertIn(b"<!doctype html>", page.encode("utf-8"))

        status, script = self.request("GET", "/app.js")
        self.assertEqual(status, 200)
        self.assertIn("loadFixtures", script)

        status, fixture = self.request("GET", "/evals/fixtures/m4-synthetic-journey-v1.json")
        self.assertEqual(status, 200)
        self.assertEqual(fixture["fixture_status"], "synthetic_only")

        status, rejected = self.request("GET", "/../AGENTS.md")
        self.assertEqual(status, 404)
        self.assertEqual(rejected, {"error": "not_found"})


if __name__ == "__main__":
    unittest.main()
