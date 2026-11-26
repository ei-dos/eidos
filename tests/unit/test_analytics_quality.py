from __future__ import annotations

from copy import deepcopy
import unittest

from eidos.analytics.quality import validate_aggregate_rows


def _row(bucket: str, count: int, *, dimension: str = "role", denominator: int = 3) -> dict[str, object]:
    return {
        "source_release_id": "v04-synthetic-release-v1",
        "source_sha256": "a" * 64,
        "run_key": "b" * 64,
        "transform_version": "aggregate-v1",
        "schema_version": "v04-aggregate-v1",
        "dimension": dimension,
        "bucket": bucket,
        "record_count": count,
        "denominator": denominator,
    }


class AnalyticsQualityTests(unittest.TestCase):
    def test_accepts_valid_aggregate_rows_and_empty_zero_release(self) -> None:
        validate_aggregate_rows(
            [_row("assistant", 2), _row("user", 1)],
            release_count=3,
        )
        validate_aggregate_rows([], release_count=0)

    def test_rejects_invalid_shapes_and_nonaggregate_fields(self) -> None:
        invalid = _row("assistant", 3)
        invalid["message_id"] = "synthetic-id"
        with self.assertRaisesRegex(ValueError, "INVALID_AGGREGATE_FIELDS"):
            validate_aggregate_rows([invalid], release_count=3)

        with self.assertRaisesRegex(ValueError, "INVALID_AGGREGATE_ROW"):
            validate_aggregate_rows(["not a row"], release_count=3)  # type: ignore[list-item]

    def test_rejects_unapproved_dimensions_and_buckets_without_echoing_values(self) -> None:
        invalid_dimension = _row("assistant", 3, dimension="private_dimension")
        with self.assertRaisesRegex(ValueError, "INVALID_AGGREGATE_KEY") as raised:
            validate_aggregate_rows([invalid_dimension], release_count=3)
        self.assertNotIn("private_dimension", str(raised.exception))

        invalid_buckets = (
            ("role", "private-text-value"),
            ("role", "owner"),
            ("locale", "en"),
            ("time_status", "uncertain"),
        )
        for dimension, bucket in invalid_buckets:
            with self.subTest(dimension=dimension, bucket=bucket):
                invalid_row = _row(bucket, 3, dimension=dimension)
                with self.assertRaisesRegex(ValueError, "INVALID_AGGREGATE_BUCKET") as raised:
                    validate_aggregate_rows([invalid_row], release_count=3)
                self.assertNotIn(bucket, str(raised.exception))

    def test_accepts_all_frozen_fixture_dimension_categories(self) -> None:
        validate_aggregate_rows([_row("user", 3)], release_count=3)
        validate_aggregate_rows([_row("unknown", 3, dimension="locale")], release_count=3)
        validate_aggregate_rows([_row("known", 3, dimension="time_status")], release_count=3)

    def test_rejects_missing_or_malformed_provenance(self) -> None:
        missing = _row("assistant", 3)
        missing["run_key"] = None
        with self.assertRaisesRegex(ValueError, "INVALID_AGGREGATE_PROVENANCE"):
            validate_aggregate_rows([missing], release_count=3)

        malformed = _row("assistant", 3)
        malformed["source_sha256"] = "not-a-checksum"
        with self.assertRaisesRegex(ValueError, "INVALID_AGGREGATE_PROVENANCE"):
            validate_aggregate_rows([malformed], release_count=3)

    def test_rejects_duplicate_keys_and_inconsistent_lineage(self) -> None:
        repeated = _row("assistant", 3)
        with self.assertRaisesRegex(ValueError, "DUPLICATE_AGGREGATE_KEY"):
            validate_aggregate_rows([repeated, deepcopy(repeated)], release_count=3)

        different_release = _row("assistant", 1)
        different_release["source_release_id"] = "another-release"
        different_release["bucket"] = "user"
        with self.assertRaisesRegex(ValueError, "INCONSISTENT_AGGREGATE_LINEAGE"):
            validate_aggregate_rows([_row("assistant", 2), different_release], release_count=3)

    def test_rejects_nonpositive_or_invalid_counts(self) -> None:
        for count, denominator in ((0, 3), (-1, 3), (True, 3), (1, 0), (1, -3)):
            row = _row("assistant", count, denominator=denominator)  # type: ignore[arg-type]
            with self.subTest(count=count, denominator=denominator):
                with self.assertRaisesRegex(ValueError, "INVALID_AGGREGATE_COUNT"):
                    validate_aggregate_rows([row], release_count=3)

    def test_reconciles_bucket_totals_denominators_and_source_count(self) -> None:
        cases = (
            ([_row("assistant", 2), _row("user", 2)], 4, "DIMENSION_BUCKET_TOTAL_MISMATCH"),
            ([_row("assistant", 2), _row("user", 1, denominator=4)], 3,
             "INCONSISTENT_DIMENSION_DENOMINATOR"),
            ([_row("assistant", 2), _row("user", 1)], 4, "SOURCE_COUNT_MISMATCH"),
            ([], 1, "SOURCE_COUNT_MISMATCH"),
        )
        for rows, release_count, error in cases:
            with self.subTest(error=error):
                with self.assertRaisesRegex(ValueError, error):
                    validate_aggregate_rows(rows, release_count)

    def test_error_does_not_echo_row_content(self) -> None:
        row = _row("private-text-value", 0)
        with self.assertRaises(ValueError) as raised:
            validate_aggregate_rows([row], release_count=3)
        self.assertNotIn("private-text-value", str(raised.exception))


if __name__ == "__main__":
    unittest.main()
