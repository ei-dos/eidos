from __future__ import annotations

from datetime import datetime, timedelta, timezone
from io import BytesIO
import json
from pathlib import Path
import unittest
from unittest.mock import patch
from zipfile import ZIP_DEFLATED, ZipFile

from eidos.api.imports import API_IMPORT_CANCEL_ROUTE, API_IMPORT_ROUTE, ImportApplication
from eidos.ingestion.synthetic_import_coordinator import (
    ConsentGrant,
    TrustedPrincipal,
    accept_synthetic_upload,
)
from eidos.ingestion.synthetic_export_adapter import SYNTHETIC_EXPORT_MEMBER
from eidos.ingestion.synthetic import ImportFormatError
from eidos.ingestion.upload_preflight import UploadPreflightLimits, UploadPreflightRejected
from eidos.storage.repositories import RecordConflict, RecordNotFound


USER = "trusted-tenant"
PRINCIPAL = TrustedPrincipal(USER, True)
LIMITS = UploadPreflightLimits(20_000, 8, 8_000, 12_000, 100)
FIXTURE = Path(__file__).resolve().parents[2] / "evals/fixtures/synthetic-export-adapter-v1.json"


def archive(text: str = "stable") -> bytes:
    value = json.loads(FIXTURE.read_text(encoding="utf-8"))
    value["conversations"][0]["messages"][0]["content_parts"][0]["text"] = text
    output = BytesIO()
    with ZipFile(output, "w", ZIP_DEFLATED) as zipped:
        zipped.writestr(SYNTHETIC_EXPORT_MEMBER, json.dumps(value).encode())
    return output.getvalue()


class Consent:
    def verify(self, principal, required_scope):
        return ConsentGrant("synthetic-consent-id", "synthetic-v1", (required_scope,))


class Adapter:
    synthetic_fixture_only = True
    version = "synthetic-adapter-v1"


class Storage:
    def __init__(self):
        self.accept_calls = 0
        self.requests = {}
        self.imports = {}
        self.last_route = None
        self.receipt_reads = 0
        self.receipt_status_override = None
        self.force_receipt_status = None
        self.expire_receipt = False
        self.hide_receipt = False
        self.cancel_requests = {}
        self.last_cancel_route = None

    def accept_import_and_enqueue_jobs(self, user_id, record, *, route, request_idempotency_key, jobs):
        self.accept_calls += 1
        self.last_route = route
        key = (user_id, route, request_idempotency_key)
        digest = record["source_content_hash"]
        prior = self.requests.get(key)
        if prior:
            if prior[0] != digest:
                raise RecordConflict("IDEMPOTENCY_KEY_REUSED_WITH_DIFFERENT_REQUEST")
            return prior[1] | {"disposition": "replay"}
        result = {
            "source_import_id": record["source_import_id"],
            "job_ids": ["synthetic-job-id"],
            "disposition": "new",
            "import_status": "processing",
        }
        self.requests[key] = (digest, result)
        self.imports[result["source_import_id"]] = {
            "status": "processing",
            "accepted_at": datetime(2026, 11, 25, 1, 2, 3, tzinfo=timezone.utc),
            "consent_version": "synthetic-v1",
            "schema_version": "1",
        }
        return result

    def get_import_acceptance_receipt(self, user_id, source_import_id):
        self.receipt_reads += 1
        stored = self.imports.get(source_import_id)
        if (
            stored is None or self.hide_receipt or self.expire_receipt
            or stored["status"] in {"deletion_pending", "deleted"}
            or self.receipt_status_override in {"deletion_pending", "deleted"}
        ):
            return None
        return {
            "source_import_id": source_import_id,
            "job_id": "synthetic-job-id",
            "status": self.force_receipt_status or self.receipt_status_override or stored["status"],
            "consent_version": stored["consent_version"],
            "schema_version": stored["schema_version"],
            "accepted_at": stored["accepted_at"],
            "source_content_hash": "must-not-escape",
            "source_locator": "must-not-escape",
        }

    def get_import_status(self, user_id, source_import_id):
        if user_id != USER or source_import_id not in self.imports:
            return None
        return {
            "source_import_id": source_import_id,
            "status": self.imports[source_import_id]["status"],
            "updated_at": datetime(2026, 11, 25, 10, 2, 3, tzinfo=timezone(timedelta(hours=9))),
            "counts": {"accepted": 0, "rejected": 0, "unsupported": 0, "quarantined": 0},
            "job_state_counts": {"queued": 1, "running": 0, "retryable_failed": 0,
                                 "terminal_failed": 0, "succeeded": 0, "cancelled": 0},
            "safe_error_categories": ["input_validation", "unsafe-secret-must-drop"],
            "source_content_hash": "must-not-escape",
            "user_id": "must-not-escape",
        }

    def cancel_source_import(self, user_id, source_import_id, *, idempotency_key, route):
        if user_id != USER or source_import_id not in self.imports:
            raise RecordNotFound("SOURCE_IMPORT_NOT_FOUND")
        self.last_cancel_route = route
        key = (user_id, route, idempotency_key)
        prior = self.cancel_requests.get(key)
        if prior is not None and prior[0] != source_import_id:
            raise RecordConflict("IDEMPOTENCY_KEY_REUSED_WITH_DIFFERENT_REQUEST")
        stored = self.imports[source_import_id]
        if stored["status"] in {"created", "validating", "processing"}:
            stored["status"] = "cancelled"
        result = {
            "source_import_id": source_import_id,
            "status": stored["status"],
            "updated_at": datetime(2026, 11, 25, 10, 2, 3, tzinfo=timezone.utc),
        }
        self.cancel_requests[key] = (source_import_id, result)
        return result


class ImportApplicationTests(unittest.TestCase):
    def setUp(self):
        self.storage = Storage()
        self.app = ImportApplication(
            consent_verifier=Consent(), adapter=Adapter(), storage=self.storage,
            preflight_limits=LIMITS,
        )

    def test_api_route_replay_mismatch_and_legacy_route_are_separate(self):
        body = archive()
        first = self.app.post_import(body, principal=PRINCIPAL, idempotency_key="same-key")
        self.assertEqual(first.status_code, 202)
        self.assertEqual(first.body["accepted_at"], "2026-11-25T01:02:03Z")
        self.assertEqual(first.body["job_id"], "synthetic-job-id")
        self.assertEqual(first.body["consent_version"], "synthetic-v1")
        self.assertEqual(first.body["schema_version"], "1")
        self.assertNotIn("job_ids", first.body)
        self.assertEqual(set(first.body), {
            "source_import_id", "job_id", "status", "consent_version", "accepted_at", "schema_version",
        })
        self.assertEqual(self.storage.receipt_reads, 1)
        self.assertEqual(self.storage.last_route, API_IMPORT_ROUTE)
        self.assertNotIn("user_id", first.body)
        self.assertNotIn("source_content_hash", first.body)

        replay = self.app.post_import(body, principal=PRINCIPAL, idempotency_key="same-key")
        self.assertEqual(replay.status_code, 202)
        self.assertEqual(replay.body["source_import_id"], first.body["source_import_id"])
        self.assertEqual(replay.body["accepted_at"], first.body["accepted_at"])
        self.assertEqual(replay.body["consent_version"], first.body["consent_version"])
        self.assertEqual(replay.body["schema_version"], first.body["schema_version"])
        self.assertEqual(self.storage.receipt_reads, 2)

        mismatch = self.app.post_import(archive("changed"), principal=PRINCIPAL, idempotency_key="same-key")
        self.assertEqual(mismatch.status_code, 409)
        self.assertEqual(mismatch.body, {"error": "idempotency_conflict"})

        self.storage.imports[first.body["source_import_id"]]["status"] = "deletion_pending"
        receipt_reads_before = self.storage.receipt_reads
        fenced = self.app.post_import(body, principal=PRINCIPAL, idempotency_key="same-key")
        self.assertEqual(fenced.status_code, 404)
        self.assertEqual(fenced.body, {"error": "not_found"})
        self.assertEqual(self.storage.receipt_reads, receipt_reads_before + 1)

        legacy = accept_synthetic_upload(
            body, trusted_host_context=PRINCIPAL, idempotency_key="same-key",
            principal_resolver=lambda_context(PRINCIPAL), consent_verifier=Consent(),
            adapter=Adapter(), storage=self.storage, preflight_limits=LIMITS,
        )
        self.assertEqual(legacy["disposition"], "new")
        self.assertEqual(self.storage.last_route, "/synthetic-fixture-imports")

    def test_lifecycle_fence_and_missing_safe_projection_return_generic_not_found(self):
        first = self.app.post_import(archive(), principal=PRINCIPAL, idempotency_key="fence-key")
        import_id = first.body["source_import_id"]
        self.storage.receipt_status_override = "deleted"
        receipt_reads = self.storage.receipt_reads
        result = self.app.post_import(archive(), principal=PRINCIPAL, idempotency_key="fence-key")
        self.assertEqual(result.status_code, 404)
        self.assertEqual(result.body, {"error": "not_found"})
        self.assertEqual(self.storage.receipt_reads, receipt_reads + 1)

        self.storage.receipt_status_override = None
        self.storage.hide_receipt = True
        missing_projection = self.app.post_import(
            archive("same request"), principal=PRINCIPAL, idempotency_key="different-key"
        )
        self.assertEqual(missing_projection.status_code, 404)
        self.assertEqual(missing_projection.body, {"error": "not_found"})

        self.storage.hide_receipt = False
        self.storage.expire_receipt = True
        expired = self.app.post_import(archive(), principal=PRINCIPAL, idempotency_key="fence-key")
        self.assertEqual(expired.status_code, 404)
        self.assertEqual(expired.body, {"error": "not_found"})

        self.storage.expire_receipt = False
        self.storage.force_receipt_status = "deletion_pending"
        malformed_fenced_receipt = self.app.post_import(
            archive(), principal=PRINCIPAL, idempotency_key="malformed-receipt"
        )
        self.assertEqual(malformed_fenced_receipt.status_code, 404)
        self.assertEqual(malformed_fenced_receipt.body, {"error": "not_found"})

    def test_get_projects_only_tenant_scoped_safe_fields(self):
        accepted = self.app.post_import(archive(), principal=PRINCIPAL, idempotency_key="status-key")
        result = self.app.get_import(accepted.body["source_import_id"], principal=PRINCIPAL)
        self.assertEqual(result.status_code, 200)
        self.assertEqual(result.body["updated_at"], "2026-11-25T01:02:03Z")
        self.assertEqual(result.body["safe_error_categories"], ["input_validation"])
        self.assertNotIn("source_content_hash", result.body)
        self.assertNotIn("user_id", result.body)
        self.assertEqual(self.app.get_import("missing", principal=PRINCIPAL).status_code, 404)
        other = TrustedPrincipal("other-tenant", True)
        self.assertEqual(self.app.get_import(accepted.body["source_import_id"], principal=other).status_code, 404)

    def test_cancel_import_is_tenant_scoped_idempotent_and_returns_safe_status(self):
        accepted = self.app.post_import(archive(), principal=PRINCIPAL, idempotency_key="cancel-source")
        import_id = accepted.body["source_import_id"]

        cancelled = self.app.post_cancel_import(
            import_id, principal=PRINCIPAL, idempotency_key="cancel-operation"
        )
        self.assertEqual(cancelled.status_code, 200)
        self.assertEqual(cancelled.body, {
            "source_import_id": import_id,
            "status": "cancelled",
            "updated_at": "2026-11-25T10:02:03Z",
        })
        self.assertEqual(self.storage.last_cancel_route, API_IMPORT_CANCEL_ROUTE)
        self.assertEqual(set(cancelled.body), {"source_import_id", "status", "updated_at"})
        self.assertNotIn("source_content_hash", repr(cancelled.body))
        self.assertNotIn("user_id", repr(cancelled.body))

        replay = self.app.post_cancel_import(
            import_id, principal=PRINCIPAL, idempotency_key="cancel-operation"
        )
        self.assertEqual(replay, cancelled)

        other = TrustedPrincipal("other-tenant", True)
        self.assertEqual(self.app.post_cancel_import(
            import_id, principal=other, idempotency_key="other-cancel"
        ).status_code, 404)
        self.assertEqual(self.app.post_cancel_import(
            "missing", principal=PRINCIPAL, idempotency_key="missing-cancel"
        ).body, {"error": "not_found"})
        self.assertEqual(self.app.post_cancel_import(
            "not-a-uuid", principal=PRINCIPAL, idempotency_key="malformed-cancel"
        ).body, {"error": "not_found"})
        self.assertEqual(self.app.post_cancel_import(
            import_id, principal=PRINCIPAL, idempotency_key="x" * 257
        ).body, {"error": "input_validation"})

        retry_after_404 = self.app.post_import(
            archive("retry after 404"), principal=PRINCIPAL, idempotency_key="cancel-after-404-source"
        )
        self.assertEqual(self.app.post_cancel_import(
            retry_after_404.body["source_import_id"],
            principal=PRINCIPAL,
            idempotency_key="missing-cancel",
        ).status_code, 200)

    def test_cancel_import_maps_authentication_and_key_conflict_safely(self):
        accepted_a = self.app.post_import(archive("a"), principal=PRINCIPAL, idempotency_key="cancel-a")
        accepted_b = self.app.post_import(archive("b"), principal=PRINCIPAL, idempotency_key="cancel-b")
        unauthenticated = self.app.post_cancel_import(
            accepted_a.body["source_import_id"],
            principal=TrustedPrincipal(USER, False),
            idempotency_key="unauth-cancel",
        )
        self.assertEqual(unauthenticated.status_code, 401)

        self.app.post_cancel_import(
            accepted_a.body["source_import_id"], principal=PRINCIPAL, idempotency_key="reused-cancel"
        )
        conflict = self.app.post_cancel_import(
            accepted_b.body["source_import_id"], principal=PRINCIPAL,
            idempotency_key="reused-cancel",
        )
        self.assertEqual(conflict.status_code, 409)
        self.assertEqual(conflict.body, {"error": "idempotency_conflict"})

    def test_only_api_and_legacy_synthetic_routes_are_allowed(self):
        with self.assertRaisesRegex(ValueError, "INVALID_IMPORT_ROUTE"):
            accept_synthetic_upload(
                b"", trusted_host_context=PRINCIPAL, idempotency_key="route-key",
                principal_resolver=object(), consent_verifier=object(), adapter=object(),
                storage=self.storage, preflight_limits=LIMITS, route="/client-selected-route",
            )

    def test_request_validation_maps_size_to_413_without_storage_or_internal_details(self):
        limited_app = ImportApplication(
            consent_verifier=Consent(), adapter=Adapter(), storage=self.storage,
            preflight_limits=UploadPreflightLimits(100, 8, 8_000, 12_000, 100),
        )
        payload = archive()
        self.assertGreater(len(payload), 100)
        response = limited_app.post_import(payload, principal=PRINCIPAL, idempotency_key="oversized")
        self.assertEqual(response.status_code, 413)
        self.assertEqual(response.body, {
            "error": "payload_too_large",
            "retryable": False,
            "user_action": "reduce_upload_size",
        })
        self.assertEqual(self.storage.accept_calls, 0)
        self.assertNotIn("ARCHIVE_SIZE_LIMIT_EXCEEDED", repr(response.body))
        self.assertNotIn(payload.decode("latin1"), repr(response.body))

    def test_malformed_and_unsupported_archives_map_to_fixed_422_without_storage(self):
        malformed = b"SYNTHETIC_RAW_BODY_DO_NOT_RETURN"
        malformed_response = self.app.post_import(
            malformed, principal=PRINCIPAL, idempotency_key="malformed"
        )
        other = BytesIO()
        with ZipFile(other, "w") as zipped:
            zipped.writestr("unsupported.json", b"{}")
        unsupported_response = self.app.post_import(
            other.getvalue(), principal=PRINCIPAL, idempotency_key="unsupported"
        )
        expected = {
            "error": "invalid_or_unsupported_input",
            "retryable": False,
            "user_action": "check_archive_format_and_integrity",
        }
        self.assertEqual((malformed_response.status_code, malformed_response.body), (422, expected))
        self.assertEqual((unsupported_response.status_code, unsupported_response.body), (422, expected))
        self.assertEqual(self.storage.accept_calls, 0)
        for internal in ("INVALID_ZIP_ARCHIVE", "SYNTHETIC_EXPORT_MEMBER_NOT_FOUND", malformed.decode()):
            self.assertNotIn(internal, repr(malformed_response.body) + repr(unsupported_response.body))

    def test_non_size_preflight_limit_maps_to_422(self):
        two_members = BytesIO()
        with ZipFile(two_members, "w") as zipped:
            zipped.writestr(SYNTHETIC_EXPORT_MEMBER, b"{}")
            zipped.writestr("note.txt", b"synthetic")
        limited_app = ImportApplication(
            consent_verifier=Consent(), adapter=Adapter(), storage=self.storage,
            preflight_limits=UploadPreflightLimits(20_000, 1, 8_000, 12_000, 100),
        )
        response = limited_app.post_import(
            two_members.getvalue(), principal=PRINCIPAL, idempotency_key="member-count-limit"
        )
        self.assertEqual(response.status_code, 422)
        self.assertEqual(response.body, {
            "error": "invalid_or_unsupported_input",
            "retryable": False,
            "user_action": "check_archive_format_and_integrity",
        })

    def test_preflight_and_metadata_size_error_allowlists_map_to_413(self):
        size_codes = (
            "ARCHIVE_SIZE_LIMIT_EXCEEDED",
            "ARCHIVE_MEMBER_SIZE_LIMIT_EXCEEDED",
            "ARCHIVE_TOTAL_SIZE_LIMIT_EXCEEDED",
            "SYNTHETIC_METADATA_KEY_TOO_LARGE",
            "SYNTHETIC_EXPORT_DATA_TOO_LARGE",
        )
        size_response = {
            "error": "payload_too_large",
            "retryable": False,
            "user_action": "reduce_upload_size",
        }
        for code in size_codes[:3]:
            with self.subTest(preflight_code=code), patch(
                "eidos.api.imports.accept_synthetic_upload",
                side_effect=UploadPreflightRejected((code,)),
            ):
                response = self.app.post_import(
                    b"synthetic", principal=PRINCIPAL, idempotency_key=f"preflight-{code}"
                )
                self.assertEqual((response.status_code, response.body), (413, size_response))

        for code in size_codes[3:]:
            with self.subTest(metadata_code=code), patch(
                "eidos.api.imports.accept_synthetic_upload",
                side_effect=ImportFormatError(code),
            ):
                response = self.app.post_import(
                    b"synthetic", principal=PRINCIPAL, idempotency_key=f"metadata-{code}"
                )
                self.assertEqual((response.status_code, response.body), (413, size_response))

        self.assertEqual(self.storage.accept_calls, 0)

    def test_compression_ratio_preflight_code_remains_422(self):
        with patch(
            "eidos.api.imports.accept_synthetic_upload",
            side_effect=UploadPreflightRejected(("SUSPICIOUS_COMPRESSION_RATIO",)),
        ):
            response = self.app.post_import(
                b"synthetic", principal=PRINCIPAL, idempotency_key="compression-ratio"
            )
        self.assertEqual(response.status_code, 422)
        self.assertEqual(response.body, {
            "error": "invalid_or_unsupported_input",
            "retryable": False,
            "user_action": "check_archive_format_and_integrity",
        })
        self.assertEqual(self.storage.accept_calls, 0)
        self.assertEqual(self.storage.accept_calls, 0)

    def test_unrelated_value_errors_are_not_collapsed_to_validation_response(self):
        class BrokenConsent:
            def verify(self, principal, required_scope):
                raise ValueError("internal consent integration failure")

        app = ImportApplication(
            consent_verifier=BrokenConsent(), adapter=Adapter(), storage=self.storage,
            preflight_limits=LIMITS,
        )
        with self.assertRaisesRegex(ValueError, "internal consent integration failure"):
            app.post_import(archive(), principal=PRINCIPAL, idempotency_key="unexpected-error")
        self.assertEqual(self.storage.accept_calls, 0)

    def test_unauthenticated_principal_still_maps_to_401(self):
        response = self.app.post_import(
            archive(), principal=TrustedPrincipal(USER, False), idempotency_key="unauthenticated"
        )
        self.assertEqual(response.status_code, 401)
        self.assertEqual(response.body, {"error": "principal_required"})
        self.assertEqual(self.storage.accept_calls, 0)


def lambda_context(principal):
    class Resolver:
        def resolve(self, _context):
            return principal
    return Resolver()


if __name__ == "__main__":
    unittest.main()
