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
            "observations": [{"source_import_id": "import-a", "exact_text": "synthetic evidence"}],
        }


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


if __name__ == "__main__":
    unittest.main()
