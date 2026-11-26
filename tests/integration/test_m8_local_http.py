from __future__ import annotations

import json
from pathlib import Path
import tempfile
from threading import Thread
import unittest
from http.server import ThreadingHTTPServer
from urllib.request import Request, urlopen

from eidos.demo.local_backend import make_server


EXPECTED_EVIDENCE = "I enjoy morning walks."


class LocalDemoHttpAcceptanceTests(unittest.TestCase):
    def test_local_http_journey_reset_and_persisted_restart(self) -> None:
        with tempfile.TemporaryDirectory(prefix="eidos-m8-http-") as temporary_directory:
            state_path = Path(temporary_directory) / "demo-state.json"
            server, server_thread, base_url = self._start_server(state_path)
            try:
                html_content_type, html = self._request_text(base_url, "/")
                self.assertTrue(html_content_type.startswith("text/html"))
                self.assertIn('<main id="main"', html)
                self.assertIn('id="question-form"', html)

                script_content_type, script = self._request_text(base_url, "/app.js")
                self.assertTrue(script_content_type.startswith("text/javascript"))
                self.assertIn('document.getElementById("question-form")', script)

                empty_state = self._request_json(base_url, "/api/state")
                self.assertEqual(empty_state["status"], "empty")

                self._request_json(base_url, "/api/initialize", method="POST")
                state = self._request_json(base_url, "/api/state")
                self.assertEqual(state["status"], "ready")
                journey = state["journey"]
                observation = journey["pdm_observation"]
                evidence = journey["moonphase"]["evidence"]
                source = journey["source"]
                self.assertEqual(observation["source_role"], "user")
                self.assertEqual(evidence["exact_text"], EXPECTED_EVIDENCE)
                self.assertEqual(
                    source["text"][evidence["start_offset"] : evidence["end_offset"]],
                    EXPECTED_EVIDENCE,
                )
                self.assertEqual(observation["event_time"]["kind"], "unknown")
                self.assertEqual(journey["ulm_mapping"]["status"], "mapped")

                supported = self._request_json(
                    base_url,
                    "/api/answer",
                    method="POST",
                    body={"question": "What do I enjoy about morning walks?"},
                )
                self.assertEqual(supported["status"], "answered")
                self.assertEqual(supported["evidence"]["exact_text"], EXPECTED_EVIDENCE)

                unsupported = self._request_json(
                    base_url,
                    "/api/answer",
                    method="POST",
                    body={"question": "Tell me about kayaking."},
                )
                self.assertEqual(unsupported["status"], "abstained")

                unknown_time = self._request_json(
                    base_url,
                    "/api/answer",
                    method="POST",
                    body={"question": "When do I enjoy morning walks?"},
                )
                self.assertEqual(unknown_time["status"], "abstained")
                self.assertEqual(unknown_time["reason"], "unknown_time")

                self._request_json(base_url, "/api/reset", method="POST")
                reset_state = self._request_json(base_url, "/api/state")
                self.assertEqual(reset_state, {"status": "empty", "journey": None})

                self._request_json(base_url, "/api/initialize", method="POST")
                initialized_again = self._request_json(base_url, "/api/state")
                self.assertEqual(initialized_again["status"], "ready")
            finally:
                self._stop_server(server, server_thread)

            restarted_server, restarted_thread, restarted_url = self._start_server(state_path)
            try:
                restored = self._request_json(restarted_url, "/api/state")
                self.assertEqual(restored["status"], "ready")
                self.assertEqual(
                    restored["journey"]["moonphase"]["evidence"]["exact_text"],
                    EXPECTED_EVIDENCE,
                )
                replay = self._request_json(
                    restarted_url,
                    "/api/answer",
                    method="POST",
                    body={"question": "What do I enjoy about morning walks?"},
                )
                self.assertEqual(replay["status"], "answered")
                self.assertEqual(replay["evidence"]["exact_text"], EXPECTED_EVIDENCE)
            finally:
                self._stop_server(restarted_server, restarted_thread)

    @staticmethod
    def _start_server(state_path: Path) -> tuple[ThreadingHTTPServer, Thread, str]:
        server = make_server(host="127.0.0.1", port=0, state_path=state_path)
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        port = server.server_address[1]
        return server, thread, f"http://127.0.0.1:{port}"

    @staticmethod
    def _stop_server(server: ThreadingHTTPServer, thread: Thread) -> None:
        server.shutdown()
        thread.join(timeout=5)
        server.server_close()

    @staticmethod
    def _request_json(
        base_url: str,
        path: str,
        *,
        method: str = "GET",
        body: dict[str, str] | None = None,
    ) -> dict:
        data = json.dumps(body).encode("utf-8") if body is not None else None
        request = Request(
            base_url + path,
            data=data,
            method=method,
            headers={"Content-Type": "application/json"},
        )
        with urlopen(request, timeout=5) as response:
            return json.loads(response.read().decode("utf-8"))

    @staticmethod
    def _request_text(base_url: str, path: str) -> tuple[str, str]:
        with urlopen(base_url + path, timeout=5) as response:
            content_type = response.headers.get("Content-Type", "")
            content = response.read().decode("utf-8")
        return content_type, content


if __name__ == "__main__":
    unittest.main()
