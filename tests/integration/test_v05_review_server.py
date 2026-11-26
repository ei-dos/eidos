"""Loopback smoke for the release-bound synthetic review UI."""

from __future__ import annotations

from http.client import HTTPConnection
from threading import Thread
import unittest

from scripts.v05.serve_review import create_server


class V05ReviewServerTests(unittest.TestCase):
    def test_serves_ui_with_loader_validated_release_binding(self) -> None:
        server = create_server()
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            connection = HTTPConnection("127.0.0.1", server.server_port, timeout=5)
            connection.request("GET", "/")
            response = connection.getresponse()
            page = response.read().decode("utf-8")
            self.assertEqual(response.status, 200)
            self.assertIn("window.__EIDOS_V05_RELEASE_DESCRIPTOR__=", page)
            self.assertIn('"release_id":"eidos-v05-project-synthetic-v1"', page)
            descriptor = page.split("window.__EIDOS_V05_RELEASE_DESCRIPTOR__=", 1)[1].split(";</script>", 1)[0]
            self.assertNotIn("I enjoy 산책🙂.", descriptor)
            connection.close()

            connection = HTTPConnection("127.0.0.1", server.server_port, timeout=5)
            connection.request("GET", "/app.js")
            response = connection.getresponse()
            app = response.read().decode("utf-8")
            self.assertEqual(response.status, 200)
            self.assertIn("window.__v05ReviewDemo", app)
            connection.close()
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=5)


if __name__ == "__main__":
    unittest.main()
