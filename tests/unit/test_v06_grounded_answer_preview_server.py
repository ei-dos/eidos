"""Local loopback checks for the synthetic v0.6 M5 exact-phrase path."""

from __future__ import annotations

import hashlib
import json
from threading import Thread
import unittest
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from scripts.v06.build_grounded_answer_preview_data import build_preview_data
from scripts.v06.serve_grounded_answer_preview import create_server


class GroundedAnswerPreviewServerTests(unittest.TestCase):
    def setUp(self) -> None:
        self.server = create_server()
        self.thread = Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.base_url = f"http://127.0.0.1:{self.server.server_port}"

    def tearDown(self) -> None:
        self.server.shutdown()
        self.thread.join(timeout=3)
        self.server.server_close()
        self.assertFalse(self.thread.is_alive())

    def _lookup(self, query: str) -> bytes:
        request = Request(
            self.base_url + "/api/lookup",
            data=json.dumps({"query": query}).encode("utf-8"),
            headers={"Content-Type": "application/json", "Origin": self.base_url},
            method="POST",
        )
        with urlopen(request, timeout=3) as response:
            self.assertEqual(response.status, 200)
            self.assertEqual(response.headers.get_content_type(), "application/json")
            self.assertEqual(response.headers.get("Cache-Control"), "no-store")
            return response.read()

    def test_assets_and_local_api_return_candidate_or_content_free_miss(self) -> None:
        with urlopen(self.base_url + "/", timeout=3) as response:
            page = response.read().decode("utf-8")
        with urlopen(self.base_url + "/app.js", timeout=3) as response:
            app = response.read().decode("utf-8")
        self.assertIn('id="question-form"', page)
        self.assertIn('fetch("/api/lookup"', app)

        exact_query = build_preview_data()["exact_phrase"]
        hit = json.loads(self._lookup(exact_query))
        self.assertEqual(hit["schema_version"], "eidos.v06.m5-local-lookup-response.v1")
        self.assertEqual(hit["source_origin"]["fixture_status"], "synthetic_only")
        self.assertEqual(hit["index_origin"]["preparation_status"], "PREPARATION_ONLY")
        self.assertEqual(hit["candidate_envelope"]["status"], "candidate_evidence")
        self.assertEqual(
            hit["candidate_envelope"]["exact_term_sha256"],
            hashlib.sha256(exact_query.encode("utf-8")).hexdigest(),
        )
        self.assertEqual(hit["candidate_envelope"]["semantic_support"], "NOT_EVALUATED")
        self.assertIsNone(hit["candidate_envelope"]["candidates"][0]["source_time"])
        self.assertEqual(hit["candidate_envelope"]["candidates"][0]["source_time_status"], "unknown")

        miss_query = "not an exact phrase"
        miss_bytes = self._lookup(miss_query)
        miss = json.loads(miss_bytes)
        self.assertEqual(miss["candidate_envelope"]["status"], "abstained")
        self.assertEqual(miss["candidate_envelope"]["abstention_reason"], "NO_EXACT_HIT")
        self.assertEqual(miss["candidate_envelope"]["candidates"], [])
        self.assertEqual(
            miss["candidate_envelope"]["exact_term_sha256"],
            hashlib.sha256(miss_query.encode("utf-8")).hexdigest(),
        )
        self.assertNotIn(miss_query.encode("utf-8"), miss_bytes)

    def test_repeated_lookup_is_deterministic(self) -> None:
        exact_query = build_preview_data()["exact_phrase"]
        first = self._lookup(exact_query)
        replay = self._lookup(exact_query)
        self.assertEqual(first, replay)

    def test_invalid_or_oversized_requests_are_rejected_without_echo(self) -> None:
        for body, content_type, expected_status in (
            (b"{}", "application/json", 400),
            (json.dumps({"query": "x" * 513}).encode("utf-8"), "application/json", 400),
            (b"not json", "application/json", 400),
            (b"{}", "text/plain", 415),
        ):
            request = Request(
                self.base_url + "/api/lookup",
                data=body,
                headers={"Content-Type": content_type, "Origin": self.base_url},
                method="POST",
            )
            with self.subTest(expected_status=expected_status):
                with self.assertRaises(HTTPError) as error:
                    urlopen(request, timeout=3)
                try:
                    self.assertEqual(error.exception.code, expected_status)
                    self.assertNotIn(b"x" * 32, error.exception.read())
                finally:
                    error.exception.close()

    def test_host_and_origin_must_match_the_loopback_preview_url(self) -> None:
        request_body = json.dumps({"query": "exact phrase"}).encode("utf-8")
        expected_error = b'{"error":"LOCAL_REQUEST_REQUIRED"}'
        expected_host = self.base_url.removeprefix("http://")
        rejected_headers = (
            {"Host": f"attacker.example:{self.server.server_port}", "Origin": self.base_url},
            {"Host": expected_host, "Origin": "http://attacker.example"},
            {"Host": expected_host, "Origin": f"http://127.0.0.1:{self.server.server_port + 1}"},
            {"Host": expected_host},
        )

        for headers in rejected_headers:
            request = Request(
                self.base_url + "/api/lookup",
                data=request_body,
                headers={"Content-Type": "application/json", **headers},
                method="POST",
            )
            with self.subTest(headers=headers):
                with self.assertRaises(HTTPError) as error:
                    urlopen(request, timeout=3)
                try:
                    self.assertEqual(error.exception.code, 403)
                    response_body = error.exception.read()
                    self.assertEqual(response_body, expected_error)
                    self.assertNotIn(b"attacker.example", response_body)
                finally:
                    error.exception.close()


if __name__ == "__main__":
    unittest.main()
