from __future__ import annotations

from dataclasses import replace
import hashlib
import unittest

from eidos.dataset.contracts import SourceLocator
from eidos.retrieval.v06_corpus import (
    CORPUS_RECORD_SCHEMA_VERSION,
    CorpusRecord,
    CorpusSourceSpan,
)
from eidos.retrieval.v06_exact_term_response import adapt_exact_term_lookup


SOURCE_TEXT = "I enjoy a morning walk."
EXACT_TERM = "morning walk"
START = SOURCE_TEXT.index(EXACT_TERM)
END = START + len(EXACT_TERM)


def _record(
    *,
    role: str = "user",
    source_time: str | None = None,
    text: str = SOURCE_TEXT,
) -> CorpusRecord:
    return CorpusRecord(
        corpus_record_id="v06c_synthetic-001",
        schema_version=CORPUS_RECORD_SCHEMA_VERSION,
        candidate_status="synthetic_conditional",
        source_locator=SourceLocator(
            source_record_id="source-record-synthetic-001",
            conversation_group_id="conversation-group-synthetic-001",
            message_id="message-synthetic-001",
            content_part_id="content-part-synthetic-001",
            message_ordinal=0,
            role=role,
            source_time=source_time,
        ),
        source_time_status="provided" if source_time is not None else "unknown",
        text=text,
        source_span=CorpusSourceSpan(
            START,
            END,
            hashlib.sha256(text.encode("utf-8")).hexdigest(),
        ),
    )


def _lookup(record: CorpusRecord | None = None) -> dict[str, object]:
    record = record or _record()
    locator = record.source_locator
    return {
        "lookup_status": "EXACT_HIT",
        "index_identity_id": "v06-index-synthetic-001",
        "index_preparation_status": "PREPARATION_ONLY",
        "lookup_scope": "LOCAL_SYNTHETIC_BASELINE",
        "evaluation_status": "NOT_EVALUATED",
        "source_release_ref_id": "synthetic-release-001",
        "corpus_manifest_sha256": "a" * 64,
        "lineage_manifest_sha256": "b" * 64,
        "manifest_sha256": "c" * 64,
        "term_sha256": hashlib.sha256(EXACT_TERM.encode("utf-8")).hexdigest(),
        "matches": [{
            "corpus_record_id": record.corpus_record_id,
            "source_record_id": locator.source_record_id,
            "conversation_group_id": locator.conversation_group_id,
            "message_id": locator.message_id,
            "content_part_id": locator.content_part_id,
            "role": locator.role,
            "message_ordinal": locator.message_ordinal,
            "start_offset": START,
            "end_offset": END,
            "source_text_sha256": hashlib.sha256(record.text.encode("utf-8")).hexdigest(),
            "span_sha256": hashlib.sha256(EXACT_TERM.encode("utf-8")).hexdigest(),
            "source_time": locator.source_time,
            "source_time_status": record.source_time_status,
        }],
    }


class ExactTermResponseAdapterTests(unittest.TestCase):
    def test_exact_hit_returns_bound_candidate_not_semantic_answer(self) -> None:
        record = _record()
        result = adapt_exact_term_lookup(EXACT_TERM, _lookup(record), (record,))

        self.assertEqual(result["status"], "candidate_evidence")
        self.assertEqual(result["evaluation_status"], "NOT_EVALUATED")
        self.assertEqual(result["semantic_support"], "NOT_EVALUATED")
        self.assertFalse(result["final_answer_produced"])
        candidate = result["candidates"][0]
        self.assertEqual(candidate["exact_text"], EXACT_TERM)
        self.assertEqual((candidate["start_offset"], candidate["end_offset"]), (START, END))
        self.assertEqual(candidate["source_binding"], "VERIFIED_AGAINST_PROVIDED_CORPUS_RECORD_BYTES")
        self.assertEqual(candidate["corpus_record_provenance_status"], "CALLER_SUPPLIED_NOT_AUTHENTICATED")
        self.assertIsNone(candidate["source_time"])
        self.assertEqual(candidate["source_time_status"], "unknown")
        self.assertNotIn("claim", candidate)
        self.assertNotIn("source_text", candidate)

    def test_no_hit_and_missing_index_abstain(self) -> None:
        for reason in ("NO_EXACT_HIT", "NO_ACTIVE_INDEX"):
            lookup = {
                "lookup_status": "ABSTAIN",
                "abstention_reason": reason,
                "index_preparation_status": "PREPARATION_ONLY",
                "lookup_scope": "LOCAL_SYNTHETIC_BASELINE",
                "evaluation_status": "NOT_EVALUATED",
            }
            result = adapt_exact_term_lookup(EXACT_TERM, lookup, ())
            self.assertEqual(result["status"], "abstained")
            self.assertEqual(result["abstention_reason"], reason)
            self.assertEqual(result["candidates"], [])

    def test_assistant_hit_is_not_user_evidence(self) -> None:
        record = _record(role="assistant")
        result = adapt_exact_term_lookup(EXACT_TERM, _lookup(record), (record,))

        self.assertEqual(result["status"], "abstained")
        self.assertEqual(result["abstention_reason"], "NO_USER_SOURCE_HIT")

    def test_missing_or_nonunique_source_record_abstains(self) -> None:
        record = _record()
        self.assertEqual(
            adapt_exact_term_lookup(EXACT_TERM, _lookup(record), ())["abstention_reason"],
            "SOURCE_BINDING_FAILED",
        )
        self.assertEqual(
            adapt_exact_term_lookup(EXACT_TERM, _lookup(record), (record, record))["abstention_reason"],
            "SOURCE_BINDING_FAILED",
        )

    def test_changed_locator_time_or_source_bytes_abstains(self) -> None:
        record = _record()
        lookup = _lookup(record)
        for key, value in (
            ("message_id", "forged-message"),
            ("source_time", "2025-01-01T00:00:00Z"),
            ("span_sha256", "d" * 64),
        ):
            changed = dict(lookup)
            changed["matches"] = [dict(lookup["matches"][0], **{key: value})]
            self.assertEqual(
                adapt_exact_term_lookup(EXACT_TERM, changed, (record,))["abstention_reason"],
                "SOURCE_BINDING_FAILED",
            )

        changed_record = replace(record, text=record.text + "!")
        self.assertEqual(
            adapt_exact_term_lookup(EXACT_TERM, _lookup(record), (changed_record,))["abstention_reason"],
            "SOURCE_BINDING_FAILED",
        )

    def test_query_digest_and_index_preparation_boundary_are_required(self) -> None:
        record = _record()
        for field, value in (("term_sha256", "e" * 64), ("index_preparation_status", "READY"), ("evaluation_status", "PASS")):
            lookup = dict(_lookup(record), **{field: value})
            self.assertEqual(
                adapt_exact_term_lookup(EXACT_TERM, lookup, (record,))["abstention_reason"],
                "SOURCE_BINDING_FAILED",
            )
        missing_scope = dict(_lookup(record))
        missing_scope.pop("lookup_scope")
        self.assertEqual(
            adapt_exact_term_lookup(EXACT_TERM, missing_scope, (record,))["abstention_reason"],
            "SOURCE_BINDING_FAILED",
        )
        missing_manifest = dict(_lookup(record), manifest_sha256=None)
        self.assertEqual(
            adapt_exact_term_lookup(EXACT_TERM, missing_manifest, (record,))["abstention_reason"],
            "SOURCE_BINDING_FAILED",
        )


if __name__ == "__main__":
    unittest.main()
