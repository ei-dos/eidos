from __future__ import annotations

from datetime import datetime, timezone
import unittest

from eidos.api.moonphase import IMPORT_SELECTION_ROUTE, MoonphaseApplication
from eidos.ingestion.synthetic_import_coordinator import TrustedPrincipal
from eidos.storage.repositories import RecordConflict


TENANT = "synthetic-tenant"
PRINCIPAL = TrustedPrincipal(TENANT, True)


class Storage:
    def __init__(self) -> None:
        self.version = 2
        self.snapshot_version = 1
        self.snapshot_selection_version = 2
        self.status = "completed"
        self.selected = ["import-a"]
        self.last_tenant = None
        self.last_route = None
        self.last_key = None
        self.last_ids = None
        self.last_expected_version = None
        self.import_row = {
            "source_import_id": "import-a",
            "accepted_at": datetime(2026, 11, 1, tzinfo=timezone.utc),
            "retention_due_at": datetime(2027, 11, 1, tzinfo=timezone.utc),
            "status": "completed",
            "counts": {"accepted": 1, "rejected": 0, "unsupported": 0, "quarantined": 0},
            "safe_error_categories": ["storage", "unsafe-secret"],
            "included": True,
            "selection_version": self.version,
            "filename": "must-not-escape.json",
            "source_content_hash": "must-not-escape",
        }
        self.observation = {
            "user_id": TENANT,
            "source_import_id": "import-a",
            "observation": {
                "id": "candidate-a", "dimension_id": "preferences",
                "claim": "Enjoys morning walks", "confidence": None,
                "candidate_status": "evidence_validated",
            },
            "mapping": {"observation_id": "candidate-a", "status": "mapped",
                        "concept_id": "synthetic:morning-walk", "mapping_confidence": 1.0},
            "source_message": {"message_id": "message-a", "source_message_id": "source-a",
                               "role": "user", "time": {"kind": "unknown", "value": None}},
            "evidence": [{"evidence_span_id": "evidence-a", "message_id": "message-a",
                          "content_part_id": "part-a", "start_offset": 0,
                          "end_offset": len("I enjoy morning walks."),
                          "offset_unit": "unicode_code_point", "observation_candidate_id": "candidate-a",
                          "source_import_id": "import-a", "exact_text": "I enjoy morning walks.",
                          "validation_status": "valid", "attribution_status": "direct_evidence",
                          "attribution_reason": "USER_AUTHORED_SPAN", "label_verification": "verified"}],
        }

    def list_imports(self, user_id, *, cursor, limit):
        self.last_tenant = user_id
        return {"items": [self.import_row], "next_cursor": None}

    def get_import_selection(self, user_id):
        self.last_tenant = user_id
        return {"selection_version": self.version}

    def replace_import_selection(self, user_id, selected_import_ids, *, expected_version, idempotency_key, route):
        self.last_tenant = user_id
        self.last_route = route
        self.last_key = idempotency_key
        self.last_ids = selected_import_ids
        self.last_expected_version = expected_version
        if expected_version != self.version:
            raise RecordConflict("SELECTION_VERSION_MISMATCH")
        self.version += 1
        self.status = "updating"
        return {"status": self.status, "selection_version": self.version, "snapshot_version": self.snapshot_version}

    def get_moonphase_snapshot(self, user_id):
        self.last_tenant = user_id
        return {
            "status": self.status,
            "selection_version": self.version,
            "snapshot_version": self.snapshot_version,
            "snapshot_selection_version": self.snapshot_selection_version,
            "selected_import_ids": self.selected,
            "observations": [self.observation],
            "lineage": {
                "selection_version": self.version,
                "snapshot_version": self.snapshot_version,
                "selected_source_import_ids": self.selected,
                "included_source_import_ids": self.selected,
            },
        }

    def get_import_lifecycle(self, user_id, source_import_id):
        self.last_tenant = user_id
        if source_import_id != "import-a":
            return None
        return {
            "status": "completed", "consent_status": "verified",
            "retention_due_at": datetime(2027, 11, 1, tzinfo=timezone.utc),
        }

    def list_candidate_exploration_records_for_import(self, user_id, source_import_id):
        self.last_tenant = user_id
        if source_import_id != "import-a":
            return []
        evidence = self.observation["evidence"][0]
        return [{
            "candidate": {
                "observation_candidate_id": "candidate-a",
                "user_id": user_id,
                "source_import_id": source_import_id,
                "dimension_id": "preferences",
                "claim": "Enjoys morning walks",
                "confidence": None,
                "candidate_status": "evidence_validated",
            },
            "evidence_spans": [{
                "evidence_span_id": evidence["evidence_span_id"],
                "observation_candidate_id": evidence["observation_candidate_id"],
                "source_import_id": evidence["source_import_id"],
                "message_id": evidence["message_id"],
                "content_part_id": evidence["content_part_id"],
                "start_offset": evidence["start_offset"],
                "end_offset": evidence["end_offset"],
                "validation_status": "valid",
                "attribution_status": "direct_evidence",
                "attribution_reason": "USER_AUTHORED_SPAN",
                "label_verification": "verified",
            }],
            "source_messages": [{
                "message_id": "message-a",
                "user_id": user_id,
                "source_import_id": source_import_id,
                "source_message_id": "source-a",
                "role": "user",
                "content_parts": [{
                    "content_part_id": "part-a",
                    "type": "text",
                    "text": "I enjoy morning walks.",
                }],
                "event_time": {"kind": "unknown", "start": None, "end": None},
            }],
        }]


class MoonphaseApiTests(unittest.TestCase):
    def setUp(self) -> None:
        self.storage = Storage()
        self.app = MoonphaseApplication(storage=self.storage)

    def test_list_is_tenant_scoped_and_allowlisted(self) -> None:
        response = self.app.list_imports(principal=PRINCIPAL)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.storage.last_tenant, TENANT)
        self.assertEqual(response.body["selection_version"], 2)
        item = response.body["items"][0]
        self.assertEqual(item["source_import_id"], "import-a")
        self.assertNotIn("filename", item)
        self.assertNotIn("source_content_hash", item)
        self.assertEqual(item["safe_error_categories"], ["storage"])

    def test_selection_uses_expected_version_and_idempotency_route(self) -> None:
        response = self.app.replace_selection(
            {"selected_import_ids": ["import-a", "import-b"], "expected_selection_version": 2},
            principal=PRINCIPAL,
            idempotency_key="select-1",
        )
        self.assertEqual(response.status_code, 202)
        self.assertEqual(response.body, {
            "status": "updating", "selection_version": 3, "snapshot_version": 1,
        })
        self.assertEqual(self.storage.last_tenant, TENANT)
        self.assertEqual(self.storage.last_route, IMPORT_SELECTION_ROUTE)
        self.assertEqual(self.storage.last_expected_version, 2)
        self.assertEqual(self.storage.last_key, "select-1")

        stale = self.app.replace_selection(
            {"selected_import_ids": [], "expected_selection_version": 2},
            principal=PRINCIPAL,
            idempotency_key="select-2",
        )
        self.assertEqual(stale.status_code, 409)

    def test_current_snapshot_requires_selection_version_match(self) -> None:
        response = self.app.get_moonphase(principal=PRINCIPAL)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.body["observations"][0]["source_import_id"], "import-a")
        self.storage.snapshot_selection_version = 1
        stale = self.app.get_moonphase(principal=PRINCIPAL)
        self.assertEqual(stale.body["status"], "updating")
        self.assertEqual(stale.body["observations"], [])

    def test_answer_uses_only_current_selected_snapshot_and_exact_evidence(self) -> None:
        answered = self.app.answer(
            {"question": "What do I enjoy about morning walks?"}, principal=PRINCIPAL
        )
        self.assertEqual(answered.status_code, 200)
        self.assertEqual(answered.body["status"], "answered")
        self.assertEqual(answered.body["answer"], "Enjoys morning walks")
        self.assertEqual(answered.body["evidence"][0]["exact_text"], "I enjoy morning walks.")
        self.assertEqual(answered.body["evidence"][0]["event_time"], {
            "kind": "unknown", "start": None, "end": None,
        })
        self.assertEqual(self.storage.last_tenant, TENANT)

        unsupported = self.app.answer(
            {"question": "What books do I read?"}, principal=PRINCIPAL
        )
        self.assertEqual(unsupported.body["status"], "abstained")

        self.storage.status = "updating"
        stale = self.app.answer(
            {"question": "What do I enjoy about morning walks?"}, principal=PRINCIPAL
        )
        self.assertEqual(stale.body["status"], "abstained")
        self.assertEqual(stale.body["evidence"], [])


if __name__ == "__main__":
    unittest.main()
