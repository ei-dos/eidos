from __future__ import annotations

import hashlib
import unittest
from typing import Any

from eidos.retrieval.v06_candidate_telemetry import (
    build_postgres_lexical_candidate_telemetry_event,
)
from eidos.retrieval.v06_postgres_lexical_candidates import (
    retrieve_postgres_lexical_candidates,
)
from tests.unit.test_v06_synthetic_index import _record


class StubStorage:
    def __init__(self, record: Any) -> None:
        self.record = record
        self.source_import_ids: list[str] = []
        self.source_time_filters: list[str | None] = []
        self.filtered_overrides: dict[str, Any] = {}
        self.unfiltered_overrides: dict[str, Any] = {}

    def lookup_v06_synthetic_index_lexical(
        self,
        _user_id: str,
        _index_ref_id: str,
        _records: object,
        query: str,
        *,
        source_import_id: str,
        source_record_id: str | None,
        message_id: str | None,
        source_time: str | None,
    ) -> dict[str, Any]:
        self.source_import_ids.append(source_import_id)
        self.source_time_filters.append(source_time)
        record = self.record
        matches = []
        if (
            query == "exact-term"
            and (source_record_id is None or source_record_id == record.source_locator.source_record_id)
            and (message_id is None or message_id == record.source_locator.message_id)
            and (
                source_time is None
                or (
                    record.source_time_status == "provided"
                    and source_time == record.source_locator.source_time
                )
            )
        ):
            matches.append(_match(record))
        result = {
            "lookup_status": "LEXICAL_HIT" if matches else "ABSTAIN",
            "abstention_reason": None if matches else "NO_LEXICAL_HIT",
            "lookup_scope": "LOCAL_SYNTHETIC_POSTGRES_BASELINE",
            "evaluation_status": "NOT_EVALUATED",
            "index_preparation_status": "PREPARATION_ONLY",
            "index_identity_id": "synthetic-index-identity",
            "index_config_ref_id": "synthetic-index-config",
            "index_config_sha256": "a" * 64,
            "manifest_sha256": "b" * 64,
            "corpus_manifest_sha256": "c" * 64,
            "lineage_manifest_sha256": "d" * 64,
            "source_release_ref_id": "synthetic-release",
            "query_sha256": hashlib.sha256(query.encode("utf-8")).hexdigest(),
            "matches": matches,
        }
        if source_time is not None:
            result.update(self.filtered_overrides)
        else:
            result.update(self.unfiltered_overrides)
        return result


def _match(record: Any) -> dict[str, Any]:
    locator = record.source_locator
    span = record.source_span
    exact_text = record.text[span.start_offset:span.end_offset]
    return {
        "corpus_record_id": record.corpus_record_id,
        "source_record_id": locator.source_record_id,
        "conversation_group_id": locator.conversation_group_id,
        "message_id": locator.message_id,
        "content_part_id": locator.content_part_id,
        "role": locator.role,
        "message_ordinal": locator.message_ordinal,
        "start_offset": span.start_offset,
        "end_offset": span.end_offset,
        "source_text_sha256": hashlib.sha256(record.text.encode("utf-8")).hexdigest(),
        "span_sha256": hashlib.sha256(exact_text.encode("utf-8")).hexdigest(),
        "source_time": locator.source_time,
        "source_time_status": record.source_time_status,
    }


class ExplicitSourceTimeFilterTests(unittest.TestCase):
    def _retrieve(
        self,
        record: Any,
        source_time: str,
        *,
        query: str = "exact-term",
        storage: StubStorage | None = None,
    ) -> tuple[dict[str, Any], StubStorage]:
        storage = storage or StubStorage(record)
        result = retrieve_postgres_lexical_candidates(
            storage,
            "synthetic-user",
            "synthetic-index",
            (record,),
            query=query,
            query_ref_id="synthetic-query",
            source_import_id="0196f456-789a-7123-8123-456789abc001",
            filters={"source_time": source_time},
        )
        return result, storage

    def test_unknown_time_hit_under_explicit_time_filter_abstains_as_unknown(self) -> None:
        result, storage = self._retrieve(_record(source_time=None), "2026-03-01T12:00:00Z")

        self.assertEqual(storage.source_time_filters, ["2026-03-01T12:00:00Z", None])
        self.assertEqual(result["status"], "abstained")
        self.assertEqual(result["abstention_reason"], "UNKNOWN_SOURCE_TIME")
        self.assertEqual(result["candidates"], [])
        self.assertEqual(result["evaluation_status"], "NOT_EVALUATED")
        self.assertEqual(result["index_preparation_status"], "PREPARATION_ONLY")

    def test_missing_import_id_fails_closed_without_storage_access(self) -> None:
        class NoStorageAccess:
            def __getattr__(self, _name: str) -> Any:
                raise AssertionError("STORAGE_MUST_NOT_BE_ACCESSED")

        result = retrieve_postgres_lexical_candidates(
            NoStorageAccess(),
            "synthetic-user",
            "synthetic-index",
            (_record(source_time=None),),
            query="exact-term",
            query_ref_id="synthetic-query",
        )
        self.assertEqual(result["status"], "abstained")
        self.assertEqual(result["abstention_reason"], "SOURCE_IMPORT_BINDING_REQUIRED")
        self.assertNotIn("source_import_id", result["identity"])

    def test_explicit_import_scope_remains_internal_and_telemetry_accepts_envelope(self) -> None:
        record = _record(source_time="2026-03-01T12:00:00Z")
        result, _storage = self._retrieve(record, "2026-03-01T12:00:00Z")
        result["identity"]["index_identity_id"] = "v06si_" + "1" * 64

        self.assertEqual(result["status"], "candidate_evidence")
        self.assertNotIn("source_import_id", result["identity"])
        event = build_postgres_lexical_candidate_telemetry_event({
            "adapter_envelope": result,
            "retrieval_duration_ms": 0,
        })
        self.assertEqual(event["retrieval_outcome"], "HIT")

    def test_known_time_matching_explicit_filter_returns_candidate(self) -> None:
        source_time = "2026-03-01T12:00:00Z"
        result, storage = self._retrieve(_record(source_time=source_time), source_time)

        self.assertEqual(storage.source_time_filters, [source_time])
        self.assertEqual(result["status"], "candidate_evidence")
        self.assertEqual(result["candidates"][0]["source_time"], source_time)
        self.assertEqual(result["evaluation_status"], "NOT_EVALUATED")

    def test_known_time_mismatch_remains_no_hit(self) -> None:
        result, storage = self._retrieve(
            _record(source_time="2026-03-01T12:00:00Z"), "2026-04-01T12:00:00Z",
        )

        self.assertEqual(storage.source_time_filters, ["2026-04-01T12:00:00Z", None])
        self.assertEqual(result["status"], "abstained")
        self.assertEqual(result["abstention_reason"], "NO_LEXICAL_HIT")
        self.assertEqual(result["candidates"], [])

    def test_true_no_hit_for_unknown_time_record_remains_no_hit(self) -> None:
        result, storage = self._retrieve(
            _record(source_time=None), "2026-03-01T12:00:00Z", query="no-hit-term",
        )

        self.assertEqual(storage.source_time_filters, ["2026-03-01T12:00:00Z", None])
        self.assertEqual(result["status"], "abstained")
        self.assertEqual(result["abstention_reason"], "NO_LEXICAL_HIT")
        self.assertEqual(result["candidates"], [])

    def test_filtered_response_metadata_mismatch_does_not_upgrade_no_hit(self) -> None:
        record = _record(source_time=None)
        mismatches = {
            "lookup_scope": "OTHER_SCOPE",
            "evaluation_status": "PASS",
            "index_preparation_status": "RUNNABLE",
            "query_sha256": "0" * 64,
        }
        for field, value in mismatches.items():
            with self.subTest(field=field):
                storage = StubStorage(record)
                storage.filtered_overrides[field] = value
                result, _ = self._retrieve(record, "2026-03-01T12:00:00Z", storage=storage)

                self.assertEqual(result["abstention_reason"], "NO_LEXICAL_HIT")
                self.assertEqual(result["candidates"], [])

    def test_unfiltered_index_generation_mismatch_does_not_upgrade_no_hit(self) -> None:
        record = _record(source_time=None)
        storage = StubStorage(record)
        storage.unfiltered_overrides["index_identity_id"] = "different-index-generation"

        result, _ = self._retrieve(record, "2026-03-01T12:00:00Z", storage=storage)

        self.assertEqual(storage.source_time_filters, ["2026-03-01T12:00:00Z", None])
        self.assertEqual(result["status"], "abstained")
        self.assertEqual(result["abstention_reason"], "NO_LEXICAL_HIT")
        self.assertEqual(result["candidates"], [])


if __name__ == "__main__":
    unittest.main()
