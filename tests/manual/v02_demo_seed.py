"""Seed pre-reviewed M4 synthetic evidence into an explicitly disposable test DB.

This script is test-only. It is not called by ingestion or the demo server and
cannot accept external source records.
"""

from __future__ import annotations

import os

from eidos.storage.migrations import apply_migrations
from tests.storage.test_multi_import_selection import MultiImportSelectionPostgresTests
from tests.storage.test_multi_import_selection import _require_disposable_database


def main() -> None:
    database_url = os.environ.get("V02_SYNTHETIC_DATABASE_URL")
    if not database_url:
        raise SystemExit("Set V02_SYNTHETIC_DATABASE_URL to a loopback *_synthetic database.")
    _require_disposable_database(database_url)
    apply_migrations(database_url)
    fixture = MultiImportSelectionPostgresTests()
    fixture.setUp()
    first = fixture._seed_pre_reviewed_synthetic_import(1)
    second = fixture._seed_pre_reviewed_synthetic_import(2)
    fixture._drain_snapshot_outbox()
    print(f"V02_SYNTHETIC_TENANT_ID={fixture.user_id}")
    print(f"V02_SYNTHETIC_IMPORT_IDS={first},{second}")
    print("Seeded only checked-in M4 synthetic fixture evidence; no external records were accepted.")


if __name__ == "__main__":
    main()
