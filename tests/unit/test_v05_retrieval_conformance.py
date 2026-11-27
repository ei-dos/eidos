from __future__ import annotations

import json
import hashlib
from pathlib import Path
import shutil
import tempfile
import unittest

from eidos.quality.v05_retrieval_conformance import (
    build_retrieval_review_packets,
    run_retrieval_conformance,
    validate_retrieval_adjudication,
)


FIXTURE_ROOT = Path(__file__).resolve().parents[2] / "evals/fixtures/v05/retrieval"
class V05RetrievalConformanceTests(unittest.TestCase):
    def test_versioned_single_import_cases_match_api_contract(self) -> None:
        result = run_retrieval_conformance(FIXTURE_ROOT)

        self.assertEqual(result["api_contract"], "answer_synthetic_fixture/v1")
        self.assertEqual(result["case_count"], 8)
        self.assertEqual(result["passed"], 8)
        self.assertEqual(result["failed"], 0)
        self.assertEqual(
            {key: value["passed"] for key, value in result["scenario_counts"].items()},
            {
                "supported": 1,
                "unsupported": 1,
                "unknown_time": 1,
                "negation_literal_query": 1,
                "quote_only_context_excluded": 1,
                "explicit_adoption_prevalidated_span": 1,
                "conflicting_evidence": 1,
                "ambiguous_multi_match_conflicts": 1,
            },
        )

    def test_runtime_oracle_mutation_fails_checksum_gate(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            copied = Path(temporary) / "retrieval"
            shutil.copytree(FIXTURE_ROOT, copied)
            runtime_path = copied / "retrieval-runtime-cases-v1.json"
            runtime_path.write_text(runtime_path.read_text() + " ", encoding="utf-8")

            with self.assertRaisesRegex(ValueError, "RETRIEVAL_FIXTURE_CHECKSUM_MISMATCH"):
                run_retrieval_conformance(copied)

    def test_review_schema_has_distinct_judgment_and_adjudication_contracts(self) -> None:
        schema = json.loads((FIXTURE_ROOT / "retrieval-judgment-v1.schema.json").read_text())
        judgment = schema["$defs"]["retrieval_judgment"]["properties"]
        adjudication = schema["$defs"]["retrieval_adjudication"]["properties"]

        self.assertEqual(judgment["artifact_schema"]["const"], "eidos.v05.retrieval-judgment.v1")
        self.assertEqual(adjudication["artifact_schema"]["const"], "eidos.v05.retrieval-adjudication.v1")
        self.assertIn("reviewer_id", schema["$defs"]["retrieval_judgment"]["required"])
        self.assertIn("adjudicator_id", schema["$defs"]["retrieval_adjudication"]["required"])
        self.assertNotIn("expected_response", judgment)
        self.assertNotIn("model_output", judgment)
        evidence_reference = schema["$defs"]["evidence_reference"]
        self.assertIn("source_message_id", evidence_reference["required"])
        self.assertNotIn("observation_candidate_id", evidence_reference["properties"])
        self.assertNotIn("evidence_span_id", evidence_reference["properties"])
        self.assertNotIn("expected_dimension_id", schema["$defs"]["decision"]["properties"])
        self.assertEqual(
            set(schema["$defs"]["decision"]["properties"]["expected_reason"]["oneOf"][0]["enum"]),
            {"unsupported_or_no_matching_evidence", "unknown_time", "conflicting_evidence"},
        )
        self.assertIn("source_message_id", schema["$defs"]["evidence_reference"]["required"])

    def test_blinded_packets_expose_query_and_source_without_candidate_or_oracle(self) -> None:
        packets = build_retrieval_review_packets(FIXTURE_ROOT)

        self.assertEqual(len(packets), 16)
        slots = {packet["reviewer_slot"] for packet in packets}
        self.assertEqual(slots, {"reviewer_a", "reviewer_b"})
        for packet in packets:
            serialized = json.dumps(packet)
            self.assertIn("question", serialized)
            self.assertIn("content_parts", serialized)
            self.assertNotIn("scenario_type", serialized)
            self.assertNotIn("candidate", serialized)
            self.assertNotIn("evidence_spans", serialized)
            self.assertNotIn("expected_response", serialized)
            self.assertNotIn("model_output", serialized)
            self.assertEqual(
                set(packet),
                {"artifact_schema", "reviewer_slot", "case_id", "fixture_binding", "request", "source_messages"},
            )
            forbidden_identifier_tokens = (
                "supported", "unsupported", "unknown-time", "negation", "quote-only",
                "explicit-adoption", "conflicting", "ambiguity",
            )
            identifiers = [packet["case_id"], packet["request"]["source_import_id"]]
            for message in packet["source_messages"]:
                identifiers.extend(message[key] for key in (
                    "source_record_id", "conversation_group_id", "message_id", "source_message_id", "source_import_id",
                ))
                identifiers.extend(part["content_part_id"] for part in message["content_parts"])
            self.assertFalse(
                any(token in identifier.casefold() for identifier in identifiers for token in forbidden_identifier_tokens)
            )
        packets[0]["source_messages"][0]["content_parts"][0]["text"] = "local mutation"
        self.assertNotEqual(
            packets[0]["source_messages"][0]["content_parts"][0]["text"],
            packets[1]["source_messages"][0]["content_parts"][0]["text"],
        )

    def test_adjudication_requires_distinct_reviews_with_identical_bindings(self) -> None:
        packet = next(
            item for item in build_retrieval_review_packets(FIXTURE_ROOT)
            if item["case_id"] == "retrieval-003" and item["reviewer_slot"] == "reviewer_a"
        )
        binding = packet["fixture_binding"]
        abstain = {
            "expected_status": "abstained",
            "expected_reason": "unknown_time",
            "expected_answer": None,
            "expected_answer_sha256": None,
            "expected_evidence_reference": None,
        }
        review_a = {
            "artifact_schema": "eidos.v05.retrieval-judgment.v1",
            "judgment_id": "judgment-a",
            "reviewer_slot": "reviewer_a",
            "reviewer_id": "actor_a",
            "case_id": packet["case_id"],
            "fixture_binding": binding,
            "decision": abstain,
        }
        review_b = {**review_a, "judgment_id": "judgment-b", "reviewer_slot": "reviewer_b"}
        review_b["reviewer_id"] = "actor_b"
        adjudication = {
            "artifact_schema": "eidos.v05.retrieval-adjudication.v1",
            "adjudication_id": "adjudication-1",
            "adjudicator_id": "actor_c",
            "case_id": packet["case_id"],
            "fixture_binding": binding,
            "reviews": [
                {"judgment_id": "judgment-a", "reviewer_slot": "reviewer_a",
                 "request_sha256": binding["request_sha256"], "fixture_binding_sha256": ""},
                {"judgment_id": "judgment-b", "reviewer_slot": "reviewer_b",
                 "request_sha256": binding["request_sha256"], "fixture_binding_sha256": ""},
            ],
            "decision": abstain,
        }
        # Bind exact review references to the same immutable fixture and request.
        from eidos.quality.v05_retrieval_conformance import _canonical_sha256
        for ref in adjudication["reviews"]:
            ref["fixture_binding_sha256"] = _canonical_sha256(binding)

        validate_retrieval_adjudication(adjudication, review_a, review_b, packet)
        duplicate_slot = {**review_b, "reviewer_slot": "reviewer_a"}
        with self.assertRaisesRegex(ValueError, "RETRIEVAL_ANNOTATORS_NOT_DISTINCT"):
            validate_retrieval_adjudication(adjudication, review_a, duplicate_slot, packet)
        duplicate_id = {**review_b, "judgment_id": "judgment-a"}
        with self.assertRaisesRegex(ValueError, "RETRIEVAL_ANNOTATORS_NOT_DISTINCT"):
            validate_retrieval_adjudication(adjudication, review_a, duplicate_id, packet)
        empty_id = {**review_b, "judgment_id": " "}
        with self.assertRaisesRegex(ValueError, "RETRIEVAL_REVIEW_IDENTIFIERS_INVALID"):
            validate_retrieval_adjudication(adjudication, review_a, empty_id, packet)
        wrong_case = {**review_b, "case_id": "another-case"}
        with self.assertRaisesRegex(ValueError, "RETRIEVAL_REVIEW_CASE_MISMATCH"):
            validate_retrieval_adjudication(adjudication, review_a, wrong_case, packet)
        tampered_reference = {**adjudication, "reviews": [*adjudication["reviews"]]}
        tampered_reference["reviews"][0] = {**tampered_reference["reviews"][0], "judgment_id": "changed-id"}
        with self.assertRaisesRegex(ValueError, "RETRIEVAL_ADJUDICATION_REVIEW_BINDING_MISMATCH"):
            validate_retrieval_adjudication(tampered_reference, review_a, review_b, packet)
        review_b["fixture_binding"] = {**binding, "request_sha256": "1" * 64}
        with self.assertRaisesRegex(ValueError, "RETRIEVAL_REVIEW_FIXTURE_MISMATCH"):
            validate_retrieval_adjudication(adjudication, review_a, review_b, packet)
        same_actor = {**review_b, "reviewer_id": "actor_a"}
        with self.assertRaisesRegex(ValueError, "RETRIEVAL_ANNOTATORS_NOT_DISTINCT"):
            validate_retrieval_adjudication(adjudication, review_a, same_actor, packet)
        adjudicator_is_reviewer = {**adjudication, "adjudicator_id": "actor_a"}
        with self.assertRaisesRegex(ValueError, "RETRIEVAL_ANNOTATORS_NOT_DISTINCT"):
            validate_retrieval_adjudication(adjudicator_is_reviewer, review_a, review_b, packet)

    def test_answered_adjudication_binds_evidence_and_answer_to_packet(self) -> None:
        packet = next(
            item for item in build_retrieval_review_packets(FIXTURE_ROOT)
            if item["case_id"] == "retrieval-001" and item["reviewer_slot"] == "reviewer_a"
        )
        message = packet["source_messages"][0]
        part = message["content_parts"][0]
        span_text = part["text"]
        answer = "I enjoy morning walks."
        evidence_reference = {
            "source_import_id": message["source_import_id"],
            "source_record_id": message["source_record_id"],
            "conversation_group_id": message["conversation_group_id"],
            "message_id": message["message_id"],
            "source_message_id": message["source_message_id"],
            "content_part_id": part["content_part_id"],
            "message_ordinal": message["message_ordinal"],
            "role": message["role"],
            "source_time": message["source_message_time"],
            "start_offset": 0,
            "end_offset": len(span_text),
            "source_text_sha256": hashlib.sha256(span_text.encode()).hexdigest(),
            "span_sha256": hashlib.sha256(span_text.encode()).hexdigest(),
        }
        decision = {
            "expected_status": "answered",
            "expected_reason": None,
            "expected_answer": answer,
            "expected_answer_sha256": hashlib.sha256(answer.encode()).hexdigest(),
            "expected_evidence_reference": evidence_reference,
        }
        binding = packet["fixture_binding"]
        review_a = {"artifact_schema": "eidos.v05.retrieval-judgment.v1", "judgment_id": "j-a", "reviewer_slot": "reviewer_a", "reviewer_id": "actor_a", "case_id": packet["case_id"], "fixture_binding": binding, "decision": decision}
        review_b = {**review_a, "judgment_id": "j-b", "reviewer_slot": "reviewer_b", "reviewer_id": "actor_b"}
        from eidos.quality.v05_retrieval_conformance import _canonical_sha256
        adjudication = {
            "artifact_schema": "eidos.v05.retrieval-adjudication.v1", "adjudication_id": "a-c",
            "adjudicator_id": "actor_c", "case_id": packet["case_id"], "fixture_binding": binding,
            "reviews": [
                {"judgment_id": review["judgment_id"], "reviewer_slot": review["reviewer_slot"],
                 "request_sha256": binding["request_sha256"], "fixture_binding_sha256": _canonical_sha256(binding)}
                for review in (review_a, review_b)
            ],
            "decision": decision,
        }
        validate_retrieval_adjudication(adjudication, review_a, review_b, packet)

        mutations = [
            ({**evidence_reference, "source_message_id": "forged-source-message"}, decision, "RETRIEVAL_EVIDENCE_LOCATOR_MISMATCH"),
            ({**evidence_reference, "start_offset": 1}, decision, "RETRIEVAL_EVIDENCE_HASH_MISMATCH"),
            ({**evidence_reference, "span_sha256": "0" * 64}, decision, "RETRIEVAL_EVIDENCE_HASH_MISMATCH"),
        ]
        for reference, altered_decision, error in mutations:
            malformed = {**altered_decision, "expected_evidence_reference": reference}
            malformed_a = {**review_a, "decision": malformed}
            with self.subTest(error=error):
                with self.assertRaisesRegex(ValueError, error):
                    validate_retrieval_adjudication(adjudication, malformed_a, review_b, packet)
        bad_answer = {**decision, "expected_answer_sha256": "0" * 64}
        with self.assertRaisesRegex(ValueError, "RETRIEVAL_ANSWER_JUDGMENT_INVALID"):
            validate_retrieval_adjudication(adjudication, {**review_a, "decision": bad_answer}, review_b, packet)
        tampered_packet = json.loads(json.dumps(packet))
        tampered_packet["source_messages"][0]["content_parts"][0]["text"] = "forged synthetic source"
        tampered_packet["fixture_binding"]["source_case_sha256"] = _canonical_sha256(tampered_packet["source_messages"])
        with self.assertRaisesRegex(ValueError, "RETRIEVAL_REVIEW_PACKET_NOT_PINNED"):
            validate_retrieval_adjudication(adjudication, review_a, review_b, tampered_packet)


if __name__ == "__main__":
    unittest.main()
