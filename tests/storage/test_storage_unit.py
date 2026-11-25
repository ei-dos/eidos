from __future__ import annotations

import unittest
from datetime import timedelta

from eidos.storage import CanonicalStorage, OwnershipError, RetryPolicy, StorageValidationError
from eidos.storage.repositories import validate_replay_tuple


class StorageBoundaryUnitTests(unittest.TestCase):
    def test_retry_policy_caps_total_attempts_and_applies_full_jitter(self):
        policy = RetryPolicy(
            max_attempts=6,
            base_delay=timedelta(seconds=1),
            max_delay=timedelta(seconds=4),
        )
        for attempt, ceiling in ((1, 1), (2, 2), (3, 4), (4, 4), (5, 4)):
            delay = policy.jittered_delay_for_attempt(attempt)
            self.assertGreaterEqual(delay, timedelta(0))
            self.assertLessEqual(delay, timedelta(seconds=ceiling))
        with self.assertRaisesRegex(StorageValidationError, "INVALID_MAX_ATTEMPTS"):
            RetryPolicy(
                max_attempts=7,
                base_delay=timedelta(seconds=1),
                max_delay=timedelta(seconds=4),
            )

    def test_requires_authenticated_user_context_before_connecting(self):
        storage = CanonicalStorage(connect=lambda: self.fail("unexpected database connection"))
        with self.assertRaisesRegex(StorageValidationError, "AUTHENTICATED_USER_REQUIRED"):
            storage.get_source_import("", "01a1f25d-2b64-7051-8e70-ed3a1adf9a81")

    def test_rejects_record_owner_mismatch_before_connecting(self):
        storage = CanonicalStorage(connect=lambda: self.fail("unexpected database connection"))
        record = {"user_id": "tenant-b"}
        with self.assertRaisesRegex(OwnershipError, "TENANT_CONTEXT_MISMATCH"):
            storage.create_source_import("tenant-a", record)

    def test_replay_tuple_preserves_full_tuple_and_input_order(self):
        run = {
            "source_import_id": "01a1f25d-2b64-7051-8e70-ed3a1adf9a81",
            "input_message_ids": [
                "01a1f25d-2b64-7051-8e70-ed3ca310d937",
                "01a1f25d-2b64-7051-8e70-ed3db477f466",
            ],
            "extractor_name": "deterministic_fixture_extractor",
            "extractor_version": "0.2.0",
            "schema_version": "1",
            "idempotency_key": {
                "source_import_id": "01a1f25d-2b64-7051-8e70-ed3a1adf9a81",
                "operation": "observation_extraction",
                "input_message_ids": [
                    "01a1f25d-2b64-7051-8e70-ed3ca310d937",
                    "01a1f25d-2b64-7051-8e70-ed3db477f466",
                ],
                "parser_version": "0.2.0",
                "extractor_name": "deterministic_fixture_extractor",
                "extractor_version": "0.2.0",
                "schema_version": "1",
            },
        }
        replay_tuple = validate_replay_tuple(run)
        self.assertEqual(replay_tuple, run["idempotency_key"])

        reversed_run = dict(run)
        reversed_run["input_message_ids"] = list(reversed(run["input_message_ids"]))
        reversed_run["idempotency_key"] = dict(
            run["idempotency_key"], input_message_ids=reversed_run["input_message_ids"]
        )
        self.assertNotEqual(validate_replay_tuple(reversed_run), replay_tuple)

    def test_rejects_inconsistent_replay_tuple(self):
        run = {
            "source_import_id": "01a1f25d-2b64-7051-8e70-ed3a1adf9a81",
            "input_message_ids": ["01a1f25d-2b64-7051-8e70-ed3ca310d937"],
            "extractor_name": "extractor",
            "extractor_version": "1",
            "schema_version": "1",
            "idempotency_key": {
                "source_import_id": "01a1f25d-2b64-7051-8e70-ed3a1adf9a81",
                "operation": "observation_extraction",
                "input_message_ids": ["different-id"],
                "parser_version": "1",
                "extractor_name": "extractor",
                "extractor_version": "1",
                "schema_version": "1",
            },
        }
        with self.assertRaisesRegex(StorageValidationError, "REPLAY_TUPLE_MISMATCH"):
            validate_replay_tuple(run)


if __name__ == "__main__":
    unittest.main()
