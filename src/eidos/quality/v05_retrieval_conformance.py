"""Run the versioned, single-import synthetic retrieval conformance bundle."""

from __future__ import annotations

from copy import deepcopy
import hashlib
import json
import re
from pathlib import Path
from typing import Any

from eidos.retrieval.synthetic_answers import answer_synthetic_fixture


_BUNDLE_FILES = {
    "runtime_cases": "retrieval-runtime-cases-v1.json",
    "oracle": "retrieval-oracle-v1.json",
    "judgment_schema": "retrieval-judgment-v1.schema.json",
    "config": "retrieval-config-v1.json",
}
_ALLOWED_FILTERS = frozenset({"dimension_id", "source_message_id", "time_from", "time_to"})
_ALLOWED_REASONS = frozenset({
    "unsupported_or_no_matching_evidence",
    "unknown_time",
    "conflicting_evidence",
})


class _FixtureRepository:
    def __init__(self, records: list[dict[str, Any]]) -> None:
        self._records = records

    def list_candidate_exploration_records_for_import(
        self, _user_id: str, source_import_id: str
    ) -> list[dict[str, Any]]:
        return [
            record for record in self._records
            if record.get("candidate", {}).get("source_import_id") == source_import_id
        ]


def run_retrieval_conformance(
    fixture_root: Path | None = None,
) -> dict[str, Any]:
    """Execute fixed synthetic cases and return a content-free summary."""
    repository_root = Path(__file__).resolve().parents[3]
    if fixture_root is None:
        fixture_root = repository_root / "evals/fixtures/v05/retrieval"
    root = fixture_root.resolve(strict=True)
    manifest = _read_json(root / "retrieval-manifest-v1.json")
    if manifest.get("artifact_schema") != "eidos.v05.retrieval-conformance-manifest.v1":
        raise ValueError("RETRIEVAL_MANIFEST_SCHEMA_UNSUPPORTED")
    if manifest.get("dataset_version") != "retrieval-cases-v1":
        raise ValueError("RETRIEVAL_DATASET_VERSION_UNSUPPORTED")
    if manifest.get("api_contract") != "answer_synthetic_fixture/v1":
        raise ValueError("RETRIEVAL_API_CONTRACT_UNSUPPORTED")
    if manifest.get("protocol_version") != "retrieval-judgment-v1":
        raise ValueError("RETRIEVAL_PROTOCOL_VERSION_UNSUPPORTED")
    if manifest.get("oracle_kind") != "cto_authored_synthetic_conformance_not_human_gold":
        raise ValueError("RETRIEVAL_ORACLE_KIND_UNSUPPORTED")
    files = manifest.get("files")
    if not isinstance(files, dict) or set(files) != set(_BUNDLE_FILES):
        raise ValueError("RETRIEVAL_MANIFEST_FILES_INVALID")

    payloads: dict[str, dict[str, Any]] = {}
    for key, filename in _BUNDLE_FILES.items():
        entry = files.get(key)
        if not isinstance(entry, dict) or entry.get("path") != filename:
            raise ValueError("RETRIEVAL_MANIFEST_PATH_INVALID")
        path = root / filename
        if path.is_symlink() or hashlib.sha256(path.read_bytes()).hexdigest() != entry.get("sha256"):
            raise ValueError("RETRIEVAL_FIXTURE_CHECKSUM_MISMATCH")
        payloads[key] = _read_json(path)

    api_path = repository_root / "src/eidos/retrieval/synthetic_answers.py"
    module_path = Path(__file__).resolve()
    runner_path = repository_root / "scripts/v05/run_retrieval_conformance.py"
    hashes = manifest.get("bindings")
    if not isinstance(hashes, dict):
        raise ValueError("RETRIEVAL_BINDINGS_INVALID")
    expected_hashes = {
        "api_source_sha256": _sha256(api_path),
        "conformance_module_sha256": _sha256(module_path),
        "runner_sha256": _sha256(runner_path),
        "protocol_sha256": files["judgment_schema"]["sha256"],
        "config_sha256": files["config"]["sha256"],
        "case_set_sha256": files["runtime_cases"]["sha256"],
        "oracle_sha256": files["oracle"]["sha256"],
    }

    runtime = payloads["runtime_cases"]
    oracle = payloads["oracle"]
    config = payloads["config"]
    if runtime.get("artifact_schema") != "eidos.v05.retrieval-runtime-cases.v1":
        raise ValueError("RETRIEVAL_RUNTIME_SCHEMA_UNSUPPORTED")
    if runtime.get("synthetic_only") is not True or runtime.get("contains_expected_outputs") is not False:
        raise ValueError("RETRIEVAL_RUNTIME_BOUNDARY_INVALID")
    if oracle.get("artifact_schema") != "eidos.v05.retrieval-oracle.v1":
        raise ValueError("RETRIEVAL_ORACLE_SCHEMA_UNSUPPORTED")
    if oracle.get("synthetic_only") is not True or oracle.get("human_gold") is not False:
        raise ValueError("RETRIEVAL_ORACLE_BOUNDARY_INVALID")
    if oracle.get("runtime_cases_sha256") != files["runtime_cases"]["sha256"]:
        raise ValueError("RETRIEVAL_ORACLE_RUNTIME_BINDING_INVALID")
    if config.get("api_contract") != manifest["api_contract"]:
        raise ValueError("RETRIEVAL_CONFIG_API_BINDING_INVALID")
    source_bundle_sha256 = _canonical_sha256([
        {
            "case_id": case["case_id"],
            "conversation_group_id": case["conversation_group_id"],
            "source_messages": [
                message
                for record in case["records"]
                for message in record["source_messages"]
            ],
        }
        for case in runtime.get("cases", [])
    ])
    expected_hashes["source_bundle_sha256"] = source_bundle_sha256
    if hashes != expected_hashes:
        raise ValueError("RETRIEVAL_BINDING_CHECKSUM_MISMATCH")

    runtime_cases = runtime.get("cases")
    oracle_cases = oracle.get("cases")
    if not isinstance(runtime_cases, list) or not isinstance(oracle_cases, list):
        raise ValueError("RETRIEVAL_CASES_INVALID")
    runtime_by_id = _unique_cases(runtime_cases)
    oracle_by_id = _unique_cases(oracle_cases)
    if set(runtime_by_id) != set(oracle_by_id):
        raise ValueError("RETRIEVAL_CASE_SET_MISMATCH")
    expected_split = {
        "version": "retrieval-evaluation-only-v1",
        "assignment_unit": "conversation_group_id",
        "evaluation_only_case_ids": [case["case_id"] for case in runtime_cases],
        "training_or_tuning_cases": [],
        "statistical_claim": False,
    }
    if manifest.get("evaluation_split") != expected_split:
        raise ValueError("RETRIEVAL_SPLIT_BINDING_INVALID")
    group_ids = [case.get("conversation_group_id") for case in runtime_cases]
    if (
        any(not isinstance(group_id, str) or not group_id for group_id in group_ids)
        or len(set(group_ids)) != len(group_ids)
        or any(case.get("split") != "evaluation_only" or case.get("locale") != "en" for case in runtime_cases)
    ):
        raise ValueError("RETRIEVAL_CASE_ASSIGNMENT_INVALID")

    failures: list[dict[str, str]] = []
    counts_by_scenario: dict[str, dict[str, int]] = {}
    for case_id, runtime_case in runtime_by_id.items():
        oracle_case = oracle_by_id[case_id]
        if "expected_response" in runtime_case or "model_output" in runtime_case:
            raise ValueError("RETRIEVAL_RUNTIME_EXPECTED_OUTPUT_LEAK")
        scenario = runtime_case.get("scenario_type")
        if not isinstance(scenario, str) or not scenario:
            raise ValueError("RETRIEVAL_SCENARIO_INVALID")
        request = runtime_case.get("request")
        records = runtime_case.get("records")
        expected = oracle_case.get("expected_response")
        if not isinstance(request, dict) or not isinstance(records, list) or not isinstance(expected, dict):
            raise ValueError("RETRIEVAL_CASE_SHAPE_INVALID")
        if set(request) != {"source_import_id", "question", "filters"}:
            raise ValueError("RETRIEVAL_REQUEST_FIELDS_INVALID")
        filters = request.get("filters")
        if not isinstance(filters, dict) or not set(filters).issubset(_ALLOWED_FILTERS):
            raise ValueError("RETRIEVAL_FILTER_FIELDS_INVALID")
        source_import_id = request.get("source_import_id")
        if not isinstance(source_import_id, str) or not source_import_id:
            raise ValueError("RETRIEVAL_SOURCE_IMPORT_REQUIRED")
        if any(
            not isinstance(record, dict)
            or not isinstance(record.get("candidate"), dict)
            or record["candidate"].get("source_import_id") != source_import_id
            for record in records
        ):
            raise ValueError("RETRIEVAL_CASE_IMPORT_SCOPE_INVALID")
        for record in records:
            _validate_runtime_record(record)
        _validate_expected_response(expected)
        _validate_oracle_anchor(runtime_case, oracle_case)

        actual = answer_synthetic_fixture(
            _FixtureRepository(records),
            "synthetic-conformance-tenant",
            source_import_id,
            request["question"],
            **filters,
        )
        scenario_counts = counts_by_scenario.setdefault(scenario, {"passed": 0, "failed": 0})
        if actual == expected:
            scenario_counts["passed"] += 1
        else:
            scenario_counts["failed"] += 1
            failures.append({
                "case_id": case_id,
                "expected_status": str(expected.get("status", "invalid")),
                "actual_status": str(actual.get("status", "invalid")),
                "actual_reason": str(actual.get("reason", "none")),
            })

    return {
        "dataset_version": runtime.get("dataset_version"),
        "api_contract": manifest["api_contract"],
        "case_count": len(runtime_by_id),
        "passed": len(runtime_by_id) - len(failures),
        "failed": len(failures),
        "scenario_counts": counts_by_scenario,
        "failures": failures,
        "claim_boundary": manifest.get("claim_boundary"),
    }


def build_retrieval_review_packets(
    fixture_root: Path | None = None,
) -> list[dict[str, Any]]:
    """Build blinded A/B synthetic packets without candidate or oracle fields."""
    run_retrieval_conformance(fixture_root)
    if fixture_root is None:
        fixture_root = Path(__file__).resolve().parents[3] / "evals/fixtures/v05/retrieval"
    root = fixture_root.resolve(strict=True)
    manifest = _read_json(root / "retrieval-manifest-v1.json")
    runtime = _read_json(root / "retrieval-runtime-cases-v1.json")
    bindings = manifest["bindings"]
    packets: list[dict[str, Any]] = []
    for case in runtime["cases"]:
        messages_by_id: dict[str, dict[str, Any]] = {}
        for record in case["records"]:
            for message in record["source_messages"]:
                packet_message = {
                    "source_record_id": message["source_record_id"],
                    "conversation_group_id": message["conversation_group_id"],
                    "message_id": message["message_id"],
                    "source_message_id": message["source_message_id"],
                    "message_ordinal": message["message_ordinal"],
                    "source_import_id": message["source_import_id"],
                    "role": message["role"],
                    "source_message_time": message["source_message_time"],
                    "content_parts": message["content_parts"],
                }
                existing = messages_by_id.get(message["message_id"])
                if existing is not None and existing != packet_message:
                    raise ValueError("RETRIEVAL_PACKET_MESSAGE_CONFLICT")
                messages_by_id[message["message_id"]] = packet_message
        request = case["request"]
        request_sha256 = _canonical_sha256(request)
        ordered_messages = [messages_by_id[key] for key in sorted(messages_by_id)]
        fixture_binding = {
            "dataset_version": manifest["dataset_version"],
            "source_case_sha256": _canonical_sha256(ordered_messages),
            "source_bundle_sha256": bindings["source_bundle_sha256"],
            "case_set_sha256": bindings["case_set_sha256"],
            "config_sha256": bindings["config_sha256"],
            "api_source_sha256": bindings["api_source_sha256"],
            "protocol_sha256": bindings["protocol_sha256"],
            "protocol_version": manifest["protocol_version"],
            "request_sha256": request_sha256,
        }
        for reviewer_slot in ("reviewer_a", "reviewer_b"):
            packets.append(deepcopy({
                "artifact_schema": "eidos.v05.retrieval-review-packet.v1",
                "reviewer_slot": reviewer_slot,
                "case_id": case["case_id"],
                "fixture_binding": fixture_binding,
                "request": request,
                "source_messages": ordered_messages,
            }))
    return packets


def validate_retrieval_adjudication(
    adjudication: dict[str, Any],
    review_a: dict[str, Any],
    review_b: dict[str, Any],
    review_packet: dict[str, Any],
) -> None:
    """Validate distinct A/B/C judgments against the exact blinded source packet."""
    if not all(isinstance(item, dict) for item in (adjudication, review_a, review_b, review_packet)):
        raise ValueError("RETRIEVAL_ADJUDICATION_OBJECT_REQUIRED")
    if set(adjudication) != {
        "artifact_schema", "adjudication_id", "adjudicator_id", "case_id", "fixture_binding", "reviews", "decision"
    }:
        raise ValueError("RETRIEVAL_ADJUDICATION_FIELDS_INVALID")
    for review in (review_a, review_b):
        if set(review) != {
            "artifact_schema", "judgment_id", "reviewer_slot", "reviewer_id", "case_id", "fixture_binding", "decision"
        }:
            raise ValueError("RETRIEVAL_JUDGMENT_FIELDS_INVALID")
    if (
        adjudication.get("artifact_schema") != "eidos.v05.retrieval-adjudication.v1"
        or review_a.get("artifact_schema") != "eidos.v05.retrieval-judgment.v1"
        or review_b.get("artifact_schema") != "eidos.v05.retrieval-judgment.v1"
    ):
        raise ValueError("RETRIEVAL_REVIEW_SCHEMA_UNSUPPORTED")
    if set(review_packet) != {
        "artifact_schema", "reviewer_slot", "case_id", "fixture_binding", "request", "source_messages"
    } or review_packet.get("artifact_schema") != "eidos.v05.retrieval-review-packet.v1":
        raise ValueError("RETRIEVAL_REVIEW_PACKET_INVALID")
    pinned_packet = next((
        item for item in build_retrieval_review_packets()
        if item.get("case_id") == review_packet.get("case_id")
        and item.get("reviewer_slot") == review_packet.get("reviewer_slot")
    ), None)
    if pinned_packet is None or review_packet != pinned_packet:
        raise ValueError("RETRIEVAL_REVIEW_PACKET_NOT_PINNED")
    if (
        not _nonempty_string(adjudication.get("adjudication_id"))
        or not _is_actor_id(adjudication.get("adjudicator_id"))
        or not _nonempty_string(adjudication.get("case_id"))
        or any(
            not _nonempty_string(review.get(key))
            for review in (review_a, review_b)
            for key in ("judgment_id", "case_id")
        )
        or not _is_actor_id(review_a.get("reviewer_id"))
        or not _is_actor_id(review_b.get("reviewer_id"))
    ):
        raise ValueError("RETRIEVAL_REVIEW_IDENTIFIERS_INVALID")
    if (
        review_a.get("reviewer_slot") != "reviewer_a"
        or review_b.get("reviewer_slot") != "reviewer_b"
        or review_a.get("judgment_id") == review_b.get("judgment_id")
        or len({review_a.get("reviewer_id"), review_b.get("reviewer_id"), adjudication.get("adjudicator_id")}) != 3
    ):
        raise ValueError("RETRIEVAL_ANNOTATORS_NOT_DISTINCT")
    if (
        review_a.get("case_id") != review_b.get("case_id")
        or adjudication.get("case_id") != review_a.get("case_id")
        or review_packet.get("case_id") != review_a.get("case_id")
    ):
        raise ValueError("RETRIEVAL_REVIEW_CASE_MISMATCH")
    binding = review_a.get("fixture_binding")
    if (
        not isinstance(binding, dict)
        or binding != review_b.get("fixture_binding")
        or binding != adjudication.get("fixture_binding")
        or binding != review_packet.get("fixture_binding")
    ):
        raise ValueError("RETRIEVAL_REVIEW_FIXTURE_MISMATCH")
    _validate_fixture_binding(binding)
    request = review_packet.get("request")
    if not isinstance(request, dict) or _canonical_sha256(request) != binding.get("request_sha256"):
        raise ValueError("RETRIEVAL_REVIEW_REQUEST_BINDING_MISMATCH")
    _validate_review_packet_sources(review_packet)
    if _canonical_sha256(review_packet["source_messages"]) != binding.get("source_case_sha256"):
        raise ValueError("RETRIEVAL_REVIEW_SOURCE_CASE_BINDING_MISMATCH")
    _validate_judgment_decision(review_a.get("decision"))
    _validate_judgment_decision(review_b.get("decision"))
    _validate_judgment_decision(adjudication.get("decision"))
    for decision in (review_a["decision"], review_b["decision"], adjudication["decision"]):
        anchor = decision["expected_evidence_reference"]
        if anchor is not None:
            _validate_reference_against_packet(anchor, review_packet)

    request_sha256 = binding.get("request_sha256")
    expected_references = [
        {
            "judgment_id": review_a["judgment_id"],
            "reviewer_slot": "reviewer_a",
            "request_sha256": request_sha256,
            "fixture_binding_sha256": _canonical_sha256(binding),
        },
        {
            "judgment_id": review_b["judgment_id"],
            "reviewer_slot": "reviewer_b",
            "request_sha256": request_sha256,
            "fixture_binding_sha256": _canonical_sha256(binding),
        },
    ]
    if adjudication.get("reviews") != expected_references:
        raise ValueError("RETRIEVAL_ADJUDICATION_REVIEW_BINDING_MISMATCH")


def _validate_judgment_decision(decision: Any) -> None:
    if not isinstance(decision, dict) or set(decision) != {
        "expected_status", "expected_reason", "expected_answer", "expected_answer_sha256", "expected_evidence_reference",
    }:
        raise ValueError("RETRIEVAL_JUDGMENT_DECISION_INVALID")
    status = decision.get("expected_status")
    reason = decision.get("expected_reason")
    anchor = decision.get("expected_evidence_reference")
    answer = decision.get("expected_answer")
    answer_sha256 = decision.get("expected_answer_sha256")
    if status == "answered":
        if (
            reason is not None
            or not _nonempty_string(answer)
            or not isinstance(anchor, dict)
            or not _is_sha256(answer_sha256)
            or hashlib.sha256(answer.encode("utf-8")).hexdigest() != answer_sha256
        ):
            raise ValueError("RETRIEVAL_ANSWER_JUDGMENT_INVALID")
        _validate_evidence_reference(anchor)
    elif status == "abstained":
        if reason not in _ALLOWED_REASONS or anchor is not None or answer is not None or answer_sha256 is not None:
            raise ValueError("RETRIEVAL_ABSTENTION_JUDGMENT_INVALID")
    else:
        raise ValueError("RETRIEVAL_JUDGMENT_STATUS_UNSUPPORTED")


def _validate_fixture_binding(binding: dict[str, Any]) -> None:
    required_hashes = {
        "source_case_sha256", "source_bundle_sha256", "case_set_sha256", "config_sha256", "api_source_sha256",
        "protocol_sha256", "request_sha256",
    }
    if (
        set(binding) != required_hashes | {"dataset_version", "protocol_version"}
        or binding.get("dataset_version") != "retrieval-cases-v1"
        or not isinstance(binding.get("protocol_version"), str)
        or not binding["protocol_version"]
        or any(not _is_sha256(binding.get(key)) for key in required_hashes)
    ):
        raise ValueError("RETRIEVAL_FIXTURE_BINDING_INVALID")


def _validate_evidence_reference(anchor: dict[str, Any]) -> None:
    required = {
        "source_import_id", "source_record_id", "conversation_group_id", "message_id",
        "source_message_id", "content_part_id", "message_ordinal", "role", "source_time",
        "start_offset", "end_offset",
        "source_text_sha256", "span_sha256",
    }
    if (
        set(anchor) != required
        or any(not isinstance(anchor.get(key), str) or not anchor[key] for key in (
            "source_import_id", "source_record_id", "conversation_group_id", "message_id",
            "source_message_id", "content_part_id",
        ))
        or anchor.get("role") != "user"
        or not isinstance(anchor.get("message_ordinal"), int)
        or isinstance(anchor.get("message_ordinal"), bool)
        or not isinstance(anchor.get("start_offset"), int)
        or isinstance(anchor.get("start_offset"), bool)
        or not isinstance(anchor.get("end_offset"), int)
        or isinstance(anchor.get("end_offset"), bool)
        or anchor["message_ordinal"] < 0
        or anchor["start_offset"] < 0
        or anchor["end_offset"] <= anchor["start_offset"]
        or (anchor.get("source_time") is not None and not isinstance(anchor.get("source_time"), str))
        or not _is_sha256(anchor.get("source_text_sha256"))
        or not _is_sha256(anchor.get("span_sha256"))
    ):
        raise ValueError("RETRIEVAL_EVIDENCE_REFERENCE_INVALID")


def _validate_review_packet_sources(packet: dict[str, Any]) -> None:
    request = packet.get("request")
    messages = packet.get("source_messages")
    if (
        not isinstance(request, dict)
        or set(request) != {"source_import_id", "question", "filters"}
        or not _nonempty_string(request.get("source_import_id"))
        or not _nonempty_string(request.get("question"))
        or not isinstance(request.get("filters"), dict)
        or not isinstance(messages, list)
        or not messages
    ):
        raise ValueError("RETRIEVAL_REVIEW_PACKET_INVALID")
    message_keys: set[tuple[str, str]] = set()
    for message in messages:
        if not isinstance(message, dict) or message.get("role") != "user":
            raise ValueError("RETRIEVAL_REVIEW_SOURCE_MESSAGE_INVALID")
        if not all(_nonempty_string(message.get(key)) for key in (
            "source_record_id", "conversation_group_id", "message_id", "source_message_id", "source_import_id",
        )):
            raise ValueError("RETRIEVAL_REVIEW_SOURCE_MESSAGE_INVALID")
        if not isinstance(message.get("message_ordinal"), int) or isinstance(message.get("message_ordinal"), bool) or message["message_ordinal"] < 0:
            raise ValueError("RETRIEVAL_REVIEW_SOURCE_MESSAGE_INVALID")
        if message.get("source_import_id") != request["source_import_id"]:
            raise ValueError("RETRIEVAL_REVIEW_SOURCE_IMPORT_MISMATCH")
        if message.get("source_message_time") is not None and not isinstance(message.get("source_message_time"), str):
            raise ValueError("RETRIEVAL_REVIEW_SOURCE_MESSAGE_INVALID")
        key = (message["source_import_id"], message["message_id"])
        if key in message_keys:
            raise ValueError("RETRIEVAL_REVIEW_SOURCE_MESSAGE_DUPLICATE")
        message_keys.add(key)
        parts = message.get("content_parts")
        if not isinstance(parts, list) or not parts:
            raise ValueError("RETRIEVAL_REVIEW_CONTENT_PART_INVALID")
        part_ids: set[str] = set()
        for part in parts:
            if (
                not isinstance(part, dict)
                or set(part) != {"content_part_id", "type", "text"}
                or part.get("type") != "text"
                or not _nonempty_string(part.get("content_part_id"))
                or not isinstance(part.get("text"), str)
                or part["content_part_id"] in part_ids
            ):
                raise ValueError("RETRIEVAL_REVIEW_CONTENT_PART_INVALID")
            part_ids.add(part["content_part_id"])


def _validate_reference_against_packet(anchor: dict[str, Any], packet: dict[str, Any]) -> None:
    request = packet["request"]
    message = next((
        item for item in packet["source_messages"]
        if item.get("source_import_id") == anchor.get("source_import_id")
        and item.get("message_id") == anchor.get("message_id")
    ), None)
    if message is None or anchor.get("source_import_id") != request.get("source_import_id"):
        raise ValueError("RETRIEVAL_EVIDENCE_REFERENCE_NOT_IN_PACKET")
    part = next((
        item for item in message["content_parts"]
        if item.get("content_part_id") == anchor.get("content_part_id")
    ), None)
    if part is None:
        raise ValueError("RETRIEVAL_EVIDENCE_REFERENCE_NOT_IN_PACKET")
    locator = {
        "source_import_id": message["source_import_id"],
        "source_record_id": message["source_record_id"],
        "conversation_group_id": message["conversation_group_id"],
        "message_id": message["message_id"],
        "source_message_id": message["source_message_id"],
        "content_part_id": part["content_part_id"],
        "message_ordinal": message["message_ordinal"],
        "role": message["role"],
        "source_time": message["source_message_time"],
    }
    if any(anchor.get(key) != value for key, value in locator.items()):
        raise ValueError("RETRIEVAL_EVIDENCE_LOCATOR_MISMATCH")
    text = part["text"]
    start, end = anchor["start_offset"], anchor["end_offset"]
    if end > len(text):
        raise ValueError("RETRIEVAL_EVIDENCE_OFFSETS_OUT_OF_RANGE")
    if (
        hashlib.sha256(text.encode("utf-8")).hexdigest() != anchor["source_text_sha256"]
        or hashlib.sha256(text[start:end].encode("utf-8")).hexdigest() != anchor["span_sha256"]
    ):
        raise ValueError("RETRIEVAL_EVIDENCE_HASH_MISMATCH")


def _is_sha256(value: Any) -> bool:
    return isinstance(value, str) and len(value) == 64 and all(character in "0123456789abcdef" for character in value)


def _nonempty_string(value: Any) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _is_actor_id(value: Any) -> bool:
    return isinstance(value, str) and re.fullmatch(r"actor_[A-Za-z0-9_-]{1,32}", value) is not None


def _validate_expected_response(response: dict[str, Any]) -> None:
    if response.get("status") == "answered":
        if set(response) != {
            "status", "answer", "source_import_id", "dimension_id", "evidence", "method"
        }:
            raise ValueError("RETRIEVAL_ANSWER_FIELDS_INVALID")
        evidence = response.get("evidence")
        if not isinstance(evidence, dict) or set(evidence) != {
            "observation_candidate_id", "message_id", "source_message_id",
            "evidence_span_id", "exact_text", "start_offset", "end_offset", "event_time",
        }:
            raise ValueError("RETRIEVAL_ANSWER_EVIDENCE_FIELDS_INVALID")
    elif response.get("status") == "abstained":
        if set(response) != {"status", "reason", "source_import_id", "answer", "evidence", "method"}:
            raise ValueError("RETRIEVAL_ABSTENTION_FIELDS_INVALID")
        if response.get("reason") not in _ALLOWED_REASONS:
            raise ValueError("RETRIEVAL_ABSTENTION_REASON_UNSUPPORTED")
        if response.get("answer") is not None or response.get("evidence") != []:
            raise ValueError("RETRIEVAL_ABSTENTION_CONTENT_INVALID")
    else:
        raise ValueError("RETRIEVAL_RESPONSE_STATUS_UNSUPPORTED")


def _validate_runtime_record(record: dict[str, Any]) -> None:
    candidate = record["candidate"]
    messages = record.get("source_messages")
    spans = record.get("evidence_spans")
    if not isinstance(messages, list) or not isinstance(spans, list):
        raise ValueError("RETRIEVAL_RUNTIME_LINEAGE_INVALID")
    for span in spans:
        if not isinstance(span, dict):
            raise ValueError("RETRIEVAL_RUNTIME_SPAN_INVALID")
        message = next((
            item for item in messages
            if isinstance(item, dict)
            and item.get("message_id") == span.get("message_id")
            and item.get("source_import_id") == span.get("source_import_id")
        ), None)
        if message is None:
            raise ValueError("RETRIEVAL_RUNTIME_MESSAGE_MISSING")
        if (
            span.get("source_import_id") != candidate.get("source_import_id")
            or span.get("observation_candidate_id") != candidate.get("observation_candidate_id")
            or message.get("source_import_id") != candidate.get("source_import_id")
            or message.get("role") != "user"
        ):
            raise ValueError("RETRIEVAL_RUNTIME_ATTRIBUTION_INVALID")
        parts = message.get("content_parts")
        part = next((
            item for item in parts or ()
            if isinstance(item, dict) and item.get("content_part_id") == span.get("content_part_id")
            and item.get("type") == "text"
        ), None)
        if part is None or not isinstance(part.get("text"), str):
            raise ValueError("RETRIEVAL_RUNTIME_CONTENT_PART_MISSING")
        text = part["text"]
        start, end = span.get("start_offset"), span.get("end_offset")
        if (
            not isinstance(start, int) or isinstance(start, bool)
            or not isinstance(end, int) or isinstance(end, bool)
            or start < 0 or end <= start or end > len(text)
        ):
            raise ValueError("RETRIEVAL_RUNTIME_OFFSETS_INVALID")
        if (
            hashlib.sha256(text.encode("utf-8")).hexdigest() != span.get("source_text_sha256")
            or hashlib.sha256(text[start:end].encode("utf-8")).hexdigest() != span.get("span_sha256")
        ):
            raise ValueError("RETRIEVAL_RUNTIME_EVIDENCE_HASH_MISMATCH")
        if span.get("locator") != _locator_for(message, span):
            raise ValueError("RETRIEVAL_RUNTIME_LOCATOR_MISMATCH")
        if span.get("observation_candidate_id") != candidate.get("observation_candidate_id"):
            raise ValueError("RETRIEVAL_RUNTIME_CANDIDATE_BINDING_MISMATCH")


def _validate_oracle_anchor(runtime_case: dict[str, Any], oracle_case: dict[str, Any]) -> None:
    anchor = oracle_case.get("expected_evidence_reference")
    expected = oracle_case["expected_response"]
    expected_status = expected.get("status")
    if expected.get("source_import_id") != runtime_case["request"]["source_import_id"]:
        raise ValueError("RETRIEVAL_ORACLE_IMPORT_BINDING_MISMATCH")
    if expected_status == "abstained":
        if anchor is not None:
            raise ValueError("RETRIEVAL_ABSTENTION_ANCHOR_INVALID")
        return
    if not isinstance(anchor, dict):
        raise ValueError("RETRIEVAL_ANSWER_ANCHOR_REQUIRED")
    request_import = runtime_case["request"]["source_import_id"]
    matched = []
    for record in runtime_case["records"]:
        for span in record["evidence_spans"]:
            message = next(item for item in record["source_messages"] if item["message_id"] == span["message_id"])
            if (
                span["source_import_id"] == request_import
                and span["evidence_span_id"] == anchor.get("evidence_span_id")
                and span["observation_candidate_id"] == anchor.get("observation_candidate_id")
            ):
                actual = {
                    "source_import_id": span["source_import_id"],
                    **span["locator"],
                    "observation_candidate_id": span["observation_candidate_id"],
                    "evidence_span_id": span["evidence_span_id"],
                    "start_offset": span["start_offset"],
                    "end_offset": span["end_offset"],
                    "source_text_sha256": span["source_text_sha256"],
                    "span_sha256": span["span_sha256"],
                }
                matched.append(actual)
    if len(matched) != 1 or matched[0] != anchor:
        raise ValueError("RETRIEVAL_ORACLE_EVIDENCE_BINDING_MISMATCH")
    span = next(
        span for record in runtime_case["records"] for span in record["evidence_spans"]
        if span["evidence_span_id"] == anchor["evidence_span_id"]
    )
    record = next(
        record for record in runtime_case["records"]
        if record["candidate"]["observation_candidate_id"] == anchor["observation_candidate_id"]
    )
    message = next(item for item in record["source_messages"] if item["message_id"] == span["message_id"])
    part = next(item for item in message["content_parts"] if item["content_part_id"] == span["content_part_id"])
    actual_evidence = expected.get("evidence")
    if (
        not isinstance(actual_evidence, dict)
        or expected.get("answer") != record["candidate"].get("claim")
        or expected.get("dimension_id") != record["candidate"].get("dimension_id")
        or actual_evidence.get("observation_candidate_id") != anchor["observation_candidate_id"]
        or actual_evidence.get("message_id") != anchor["message_id"]
        or actual_evidence.get("source_message_id") != message["source_message_id"]
        or actual_evidence.get("evidence_span_id") != anchor["evidence_span_id"]
        or actual_evidence.get("start_offset") != span["start_offset"]
        or actual_evidence.get("end_offset") != span["end_offset"]
        or actual_evidence.get("exact_text") != part["text"][span["start_offset"]:span["end_offset"]]
        or actual_evidence.get("event_time") != message.get("event_time")
    ):
        raise ValueError("RETRIEVAL_ORACLE_RESPONSE_BINDING_MISMATCH")


def _locator_for(message: dict[str, Any], span: dict[str, Any]) -> dict[str, Any]:
    return {
        "source_record_id": message["source_record_id"],
        "conversation_group_id": message["conversation_group_id"],
        "message_id": message["message_id"],
        "content_part_id": span["content_part_id"],
        "message_ordinal": message["message_ordinal"],
        "role": message["role"],
        "source_time": message.get("source_message_time"),
    }


def _unique_cases(cases: list[Any]) -> dict[str, dict[str, Any]]:
    result: dict[str, dict[str, Any]] = {}
    for case in cases:
        if not isinstance(case, dict):
            raise ValueError("RETRIEVAL_CASE_OBJECT_REQUIRED")
        case_id = case.get("case_id")
        if not isinstance(case_id, str) or not case_id or case_id in result:
            raise ValueError("RETRIEVAL_CASE_ID_INVALID")
        result[case_id] = case
    return result


def _read_json(path: Path) -> dict[str, Any]:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        raise ValueError("RETRIEVAL_FIXTURE_READ_FAILED") from error
    if not isinstance(value, dict):
        raise ValueError("RETRIEVAL_FIXTURE_OBJECT_REQUIRED")
    return value


def _canonical_sha256(value: Any) -> str:
    return hashlib.sha256(
        json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()
