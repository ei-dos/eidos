"""Synthetic ChatGPT export adapter-to-memory evaluation path."""

from __future__ import annotations

from collections.abc import Mapping
import hashlib
from io import BytesIO
import json
from pathlib import Path
from typing import Any
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

from jsonschema import Draft202012Validator, FormatChecker

from eidos.ingestion.chatgpt_export import ChatGPTExportLimits, parse_chatgpt_export_input
from eidos.memory import project_timeline, retrieve_observations
from eidos.observations.evidence import validate_evidence_span
from eidos.observations.fixture_extractor import DeterministicFixtureGenerator
from eidos.quality.harness import CheckResult, EvaluationReport
from eidos.review import ReviewFlowError, ReviewFlowService
from eidos.storage import CanonicalStorage, OwnershipError
from eidos.worker.synthetic_pipeline import append_annotation

ROOT = Path(__file__).resolve().parents[3]
FIXTURE_PATH = ROOT / "evals/fixtures/chatgpt-export-m4-synthetic-v1.json"
SCHEMA_PATH = ROOT / "contracts/schemas/eidos-contracts-v1.schema.json"
PASS = "pass"
FAIL = "fail"


class _SyntheticReviewRepository:
    """Tiny tenant-scoped review store for fixture evaluation only."""

    def __init__(self, candidates: list[dict[str, Any]], spans: list[dict[str, Any]]) -> None:
        self.candidates = {item["observation_candidate_id"]: item for item in candidates}
        self.spans = {item["evidence_span_id"]: item for item in spans}
        self.annotations: list[dict[str, Any]] = []
        self.intents: list[dict[str, Any]] = []

    def get_observation_candidate(self, user_id: str, observation_candidate_id: str) -> dict[str, Any] | None:
        item = self.candidates.get(observation_candidate_id)
        return dict(item) if item is not None and item["user_id"] == user_id else None

    def get_evidence_span(self, user_id: str, evidence_span_id: str) -> dict[str, Any] | None:
        item = self.spans.get(evidence_span_id)
        return dict(item) if item is not None and item["user_id"] == user_id else None

    def append_review_intent(self, user_id: str, intent: Mapping[str, Any]) -> dict[str, Any]:
        self.intents.append(dict(intent))
        prior = [item for item in self.annotations if item["observation_candidate_id"] == intent["candidate_id"]]
        record = {
            "user_annotation_id": intent["user_annotation_id"],
            "user_id": user_id,
            "observation_candidate_id": intent["candidate_id"],
            "revision": len(prior) + 1,
            "action": intent["action"],
            "edited_claim": intent["edited_claim"],
            "interpretation": intent["interpretation"],
            "recorded_at": intent["recorded_at"],
            "supersedes_annotation_id": prior[-1]["user_annotation_id"] if prior else None,
            "evidence_span_ids": list(intent["evidence_span_ids"]),
            "schema_version": "1",
        }
        self.annotations.append(record)
        return dict(record)


def _load_fixture(path: Path = FIXTURE_PATH) -> tuple[dict[str, Any], bytes]:
    fixture = json.loads(path.read_text(encoding="utf-8"))
    source_bytes = (path.parent / fixture["source_file"]).read_bytes()
    return fixture, source_bytes


def _zip_export(source_bytes: bytes) -> bytes:
    """Create a reproducible synthetic ZIP with one conversations member."""
    buffer = BytesIO()
    member = ZipInfo("conversations.json", date_time=(2026, 1, 1, 0, 0, 0))
    member.compress_type = ZIP_DEFLATED
    with ZipFile(buffer, "w") as archive:
        archive.writestr(member, source_bytes)
    return buffer.getvalue()


def _bundle_records(
    source_import: Mapping[str, Any],
    messages: list[dict[str, Any]],
    candidates: list[dict[str, Any]],
    spans: list[dict[str, Any]],
    annotations: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    messages_by_id = {message["message_id"]: message for message in messages}
    bundles = []
    for candidate in candidates:
        candidate_spans = [
            span for span in spans
            if span["observation_candidate_id"] == candidate["observation_candidate_id"]
        ]
        linked_message_ids = {span["message_id"] for span in candidate_spans}
        bundles.append(
            {
                "candidate": candidate,
                "evidence_spans": candidate_spans,
                "source_messages": [messages_by_id[key] for key in sorted(linked_message_ids)],
                "source_import_time": {
                    "observed_at": source_import["observed_at"],
                    "recorded_at": source_import["recorded_at"],
                },
                "annotations": [
                    annotation for annotation in annotations
                    if annotation["observation_candidate_id"] == candidate["observation_candidate_id"]
                ],
            }
        )
    return bundles


def evaluate_chatgpt_export_bytes(
    source_bytes: bytes,
    *,
    archive_limits: ChatGPTExportLimits | None = None,
    fixture_path: Path = FIXTURE_PATH,
) -> EvaluationReport:
    """Run one synthetic JSON or ZIP export through v1 normalization and M2 projections."""
    fixture, expected_source_bytes = _load_fixture(fixture_path)
    try:
        source_import, messages = parse_chatgpt_export_input(
            source_bytes,
            fixture["import_context"],
            fixture["parser"],
            fixture["synthetic_id_plan"],
            archive_limits=archive_limits,
            synthetic_fixture_only=True,
        )
        runtime_fixture = {
            "synthetic_id_plan": fixture["synthetic_id_plan"],
            "parser": fixture["parser"],
            "run_context": fixture["run_context"],
        }
        run, candidates, spans, _holds = DeterministicFixtureGenerator().generate(
            source_import, messages, runtime_fixture
        )
        annotations = [
            append_annotation(
                candidates[review["candidate_index"]],
                review,
                fixture["synthetic_id_plan"]["user_annotation_ids"][index],
            )
            for index, review in enumerate(fixture.get("review_inputs", []))
        ]
    except Exception as error:
        return EvaluationReport(
            "1",
            fixture["fixture_id"],
            (CheckResult("adapter_pipeline", FAIL, f"Pipeline raised {type(error).__name__}"),),
        )

    schema = json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))
    validator = Draft202012Validator(schema, format_checker=FormatChecker())
    entities = [source_import, *messages, run, *candidates, *spans, *annotations]
    schema_errors = [error.message for entity in entities for error in validator.iter_errors(entity)]

    expected_messages = fixture["expected_messages"]
    actual_messages = [
        {
            "source_message_id": message["source_message_id"],
            "role": message["role"],
            "text": "".join(part.get("text", "") for part in message["content_parts"]),
        }
        for message in messages
    ]
    canonical_equal = actual_messages == expected_messages
    raw_hash_equal = source_import["source_content_hash"] == (
        "sha256:raw-v1:" + hashlib.sha256(source_bytes).hexdigest()
    )

    actual_slices = []
    evidence_valid = True
    messages_by_id = {message["message_id"]: message for message in messages}
    candidates_by_id = {candidate["observation_candidate_id"]: candidate for candidate in candidates}
    for span in spans:
        message = messages_by_id[span["message_id"]]
        candidate = candidates_by_id[span["observation_candidate_id"]]
        part = next(part for part in message["content_parts"] if part["content_part_id"] == span["content_part_id"])
        actual_slices.append(part["text"][span["start_offset"]:span["end_offset"]])
        checked = validate_evidence_span(span, candidate, messages)
        evidence_valid = evidence_valid and checked["validation_status"] == "valid" and message["role"] == "user"

    bundles = _bundle_records(source_import, messages, candidates, spans, annotations)
    query = fixture["query"]
    retrieved = retrieve_observations(
        bundles,
        dimension_id=query["dimension_id"],
        query=query["text"],
    )
    timeline_first = project_timeline(
        bundles,
        dimension_id=query["dimension_id"],
        query=query["text"],
    )
    timeline_second = project_timeline(
        bundles,
        dimension_id=query["dimension_id"],
        query=query["text"],
    )
    expected_candidate_id = query["expected_candidate_id"]
    m2_linkage_ok = (
        len(retrieved) == 1
        and len(timeline_first) == 1
        and timeline_first == timeline_second
        and timeline_first[0]["candidate"]["observation_candidate_id"] == expected_candidate_id
        and timeline_first[0]["candidate"]["dimension_id"] == query["dimension_id"]
        and len(timeline_first[0]["evidence_spans"]) == 2
        and len(timeline_first[0]["source_messages"]) == 1
        and len(timeline_first[0]["annotations"]) == 1
        and timeline_first[0]["annotations"][0]["evidence_span_ids"] == []
    )
    owner_guard_ok = True
    try:
        CanonicalStorage(connect=lambda: (_ for _ in ()).throw(AssertionError("database connection attempted"))).create_source_import(
            "user_synthetic_other", source_import
        )
    except OwnershipError:
        pass
    except Exception:
        owner_guard_ok = False
    else:
        owner_guard_ok = False

    review_repository = _SyntheticReviewRepository(candidates, spans)
    review_id = fixture["synthetic_id_plan"]["user_annotation_ids"][0]
    review_service = ReviewFlowService(
        review_repository,
        id_factory=lambda: review_id,
        clock=lambda: fixture["review_inputs"][0]["recorded_at"],
    )
    review_input = fixture["review_inputs"][0]
    reviewed = review_service.review(
        source_import["user_id"],
        candidates[review_input["candidate_index"]]["observation_candidate_id"],
        review_input["action"],
        edited_claim=review_input["edited_claim"],
        interpretation=review_input["interpretation"],
    )
    expected_review = annotations[0]
    review_append_ok = (
        dict(reviewed) == expected_review
        and review_repository.annotations == [expected_review]
        and candidates[review_input["candidate_index"]]["claim"] != expected_review["interpretation"]
    )
    try:
        review_service.review(
            "user_synthetic_other",
            candidates[review_input["candidate_index"]]["observation_candidate_id"],
            "hold",
        )
    except ReviewFlowError as error:
        review_isolation_ok = error.code == "OBSERVATION_CANDIDATE_NOT_FOUND" and len(review_repository.annotations) == 1
    else:
        review_isolation_ok = False

    passed_checks = (
        CheckResult("adapter_parse", PASS, "Synthetic JSON/ZIP export parsed"),
        CheckResult("canonical_normalization", PASS if canonical_equal and raw_hash_equal else FAIL, "Roles, text, order, source IDs, and exact-file digest match expectations"),
        CheckResult("canonical_schema", FAIL if schema_errors else PASS, f"{len(schema_errors)} canonical validation error(s)" if schema_errors else "All six v1 entity types validate"),
        CheckResult("evidence_and_role_integrity", PASS if evidence_valid and actual_slices == fixture["expected_evidence_slices"] else FAIL, "Evidence slices match source text and use only user-authored content" if evidence_valid and actual_slices == fixture["expected_evidence_slices"] else "Evidence or role attribution differs from expectation"),
        CheckResult("m2_retrieval_and_timeline", PASS if m2_linkage_ok else FAIL, "Dimension/query retrieval returns linked source, evidence, and annotation deterministically" if m2_linkage_ok else "Projection output or linked records differ from expectations"),
        CheckResult("review_append_only_and_isolation", PASS if review_append_ok and review_isolation_ok else FAIL, "Review intent appends a user annotation with explicit ownership and denies another synthetic tenant" if review_append_ok and review_isolation_ok else "Review append or tenant isolation differs from expectations"),
        CheckResult("storage_owner_guard", PASS if owner_guard_ok else FAIL, "Storage rejects a cross-tenant record before opening a database connection" if owner_guard_ok else "Storage owner validation failed or attempted a connection"),
        CheckResult("export_time_not_invented", PASS if all(message["event_time"] is None for message in messages) else FAIL, "Adapter timestamps were not promoted to canonical event time" if all(message["event_time"] is None for message in messages) else "Adapter invented event time from export metadata"),
    )
    return EvaluationReport("1", fixture["fixture_id"], passed_checks)


def main() -> int:
    """Print deterministic synthetic JSON and ZIP evaluation outcomes."""
    fixture, source_bytes = _load_fixture()
    json_report = evaluate_chatgpt_export_bytes(source_bytes)
    zip_report = evaluate_chatgpt_export_bytes(
        _zip_export(source_bytes),
        archive_limits=ChatGPTExportLimits(100_000, 10, 100_000, 100_000),
    )
    result = {"json": json_report.to_dict(), "zip": zip_report.to_dict()}
    print(json.dumps(result, indent=2, sort_keys=True))
    return 0 if json_report.passed and zip_report.passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
