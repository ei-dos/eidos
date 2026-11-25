from __future__ import annotations

import unittest

from eidos.api.data_lifecycle import DataLifecycleApplication
from eidos.ingestion.synthetic_import_coordinator import TrustedPrincipal
from eidos.storage.repositories import RecordConflict


OWNER = TrustedPrincipal("synthetic-tenant", True)


class ConsentVerifier:
    def verify_fresh(self, principal, consent):
        if consent.get("accepted") is not True or not isinstance(consent.get("version"), str):
            return None
        return {
            "consent_record_id": "synthetic-consent-record",
            "consent_version": "consent-v2",
            "consent_scope_ids": ["import-and-process"],
        }


class Storage:
    def __init__(self):
        self.disabled = False
        self.pending = False
        self.operation_id = "synthetic-operation-id"
        self.delete_key = None
        self.delete_digest = None
        self.epoch = 4
        self.reactivation_key = None
        self.reactivation_digest = None
        self.calls = []

    def begin_tenant_deletion(self, user_id, *, idempotency_key, request_digest):
        self.calls.append((user_id, idempotency_key, request_digest))
        if self.disabled:
            if self.pending:
                if self.delete_key == idempotency_key and self.delete_digest != request_digest:
                    raise RecordConflict("IDEMPOTENCY_KEY_REUSED_WITH_DIFFERENT_REQUEST")
                return {"operation_id": self.operation_id, "state": "pending"}
            return {"operation_id": None, "state": "complete"}
        self.disabled = True
        self.pending = True
        self.delete_key = idempotency_key
        self.delete_digest = request_digest
        return {"operation_id": self.operation_id, "state": "pending"}

    def get_tenant_deletion(self, user_id):
        if self.pending:
            return {"operation_id": self.operation_id, "state": "pending"}
        return None

    def reactivate_tenant(self, user_id, *, consent_record_id, consent_version,
                          consent_scope_ids, idempotency_key, request_digest, authenticated):
        if self.disabled:
            if self.pending:
                raise RecordConflict("TENANT_DELETE_NOT_COMPLETE")
            self.disabled = False
            self.epoch += 1
            self.reactivation_key = idempotency_key
            self.reactivation_digest = request_digest
        elif self.reactivation_key == idempotency_key:
            if self.reactivation_digest != request_digest:
                raise RecordConflict("IDEMPOTENCY_KEY_REUSED_WITH_DIFFERENT_REQUEST")
        return {"state": "active", "lifecycle_epoch": self.epoch}


class DataLifecycleApplicationTests(unittest.TestCase):
    def setUp(self):
        self.storage = Storage()
        self.app = DataLifecycleApplication(storage=self.storage, consent_verifier=ConsentVerifier())

    def test_delete_is_pending_idempotent_and_terminal_response_is_empty(self):
        first = self.app.delete_data(principal=OWNER, idempotency_key="delete-key")
        self.assertEqual(first.status_code, 202)
        self.assertEqual(first.body, {"operation_id": "synthetic-operation-id", "state": "pending"})
        joined = self.app.delete_data(principal=OWNER, idempotency_key="different-key")
        self.assertEqual(joined.body, first.body)
        status = self.app.get_deletion_status(principal=OWNER, operation_id="synthetic-operation-id")
        self.assertEqual(status.body, first.body)
        self.storage.pending = False
        terminal = self.app.delete_data(principal=OWNER, idempotency_key="another-key")
        self.assertEqual((terminal.status_code, terminal.body), (204, {}))
        self.assertEqual(self.app.get_deletion_status(
            principal=OWNER, operation_id="synthetic-operation-id"
        ).status_code, 404)

    def test_unauthenticated_and_mismatched_status_are_generic(self):
        anonymous = TrustedPrincipal("", False)
        self.assertEqual(self.app.delete_data(principal=anonymous, idempotency_key="k").status_code, 401)
        self.assertEqual(self.app.get_deletion_status(principal=OWNER, operation_id="other").body,
                         {"error": "not_found"})

    def test_reactivation_requires_fresh_consent_and_returns_no_content(self):
        self.storage.disabled = True
        self.storage.pending = False
        missing = self.app.reactivate_data(
            principal=OWNER, idempotency_key="react-key", consent={"accepted": True}
        )
        self.assertEqual(missing.status_code, 422)
        first = self.app.reactivate_data(
            principal=OWNER, idempotency_key="react-key",
            consent={"accepted": True, "version": "consent-v2"},
        )
        retry = self.app.reactivate_data(
            principal=OWNER, idempotency_key="react-key",
            consent={"accepted": True, "version": "consent-v2"},
        )
        self.assertEqual((first.status_code, first.body), (204, {}))
        self.assertEqual((retry.status_code, retry.body), (204, {}))
        self.assertEqual(self.storage.epoch, 5)

    def test_same_reactivation_key_with_different_consent_conflicts(self):
        self.storage.disabled = True
        first = self.app.reactivate_data(
            principal=OWNER, idempotency_key="react-key",
            consent={"accepted": True, "version": "consent-v2"},
        )
        mismatch = self.app.reactivate_data(
            principal=OWNER, idempotency_key="react-key",
            consent={"accepted": True, "version": "consent-v3"},
        )
        self.assertEqual(first.status_code, 204)
        self.assertEqual(mismatch.status_code, 409)

    def test_noncanonical_consent_is_rejected_without_exception(self):
        class NonJsonValue:
            pass

        result = self.app.reactivate_data(
            principal=OWNER, idempotency_key="react-key",
            consent={"accepted": True, "version": "consent-v2", "extra": NonJsonValue()},
        )
        self.assertEqual((result.status_code, result.body), (422, {"error": "consent_required"}))


if __name__ == "__main__":
    unittest.main()
