from types import SimpleNamespace
import unittest

from eidos.analytics.aggregate import aggregate_release


class AggregateReleaseTests(unittest.TestCase):
    def test_emits_sorted_release_level_buckets_and_unknowns(self) -> None:
        release = SimpleNamespace(
            release_id="v04-synthetic-v1",
            source_sha256="a" * 64,
            record_count=2,
            records=(
                SimpleNamespace(role="user", locale=None, time_status="unknown"),
                SimpleNamespace(role="user", locale=None, time_status="known"),
            ),
        )

        rows = aggregate_release(release, run_key="b" * 64)

        self.assertEqual(
            [(row["dimension"], row["bucket"], row["record_count"], row["denominator"]) for row in rows],
            [
                ("locale", "unknown", 2, 2),
                ("role", "user", 2, 2),
                ("time_status", "known", 1, 2),
                ("time_status", "unknown", 1, 2),
            ],
        )
        self.assertTrue(all(set(row) == {
            "source_release_id", "source_sha256", "run_key", "transform_version",
            "schema_version", "dimension", "bucket", "record_count", "denominator",
        } for row in rows))
        self.assertFalse(any("text" in key or "message" in key or "id" == key for row in rows for key in row))

    def test_rejects_invalid_lineage_and_dimension_values(self) -> None:
        base = dict(release_id="v04-synthetic-v1", source_sha256="a" * 64, record_count=1)
        with self.assertRaisesRegex(ValueError, "INVALID_RUN_KEY"):
            aggregate_release(SimpleNamespace(**base, records=(SimpleNamespace(role="user", locale=None, time_status="unknown"),)), run_key="bad")
        with self.assertRaisesRegex(ValueError, "INVALID_ROLE_BUCKET"):
            aggregate_release(SimpleNamespace(**base, records=(SimpleNamespace(role="untrusted", locale=None, time_status="unknown"),)), run_key="b" * 64)
        with self.assertRaisesRegex(ValueError, "LOCALE_BUCKET_NOT_APPROVED"):
            aggregate_release(SimpleNamespace(**base, records=(SimpleNamespace(role="user", locale="private", time_status="unknown"),)), run_key="b" * 64)


if __name__ == "__main__":
    unittest.main()
