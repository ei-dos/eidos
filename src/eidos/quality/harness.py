"""Deterministic, contract-focused checks for the synthetic canonical v1 slice."""

from __future__ import annotations

from collections.abc import Mapping
from copy import deepcopy
from dataclasses import asdict, dataclass
import json
import logging
from pathlib import Path
from typing import Any, Literal

from jsonschema import Draft202012Validator, FormatChecker

from eidos.observations.evidence import validate_evidence_span
from eidos.worker.synthetic_pipeline import SyntheticReplayCache, process_synthetic_fixture

ROOT = Path(__file__).resolve().parents[3]
CONTRACT_SCHEMA_PATH = ROOT / "contracts/schemas/eidos-contracts-v1.schema.json"
PASS = "pass"
FAIL = "fail"
NOT_COVERED = "not_covered"


@dataclass(frozen=True)
class CheckResult:
    """One observable check; not a product-quality score."""

    name: str
    status: Literal["pass", "fail", "not_covered"]
    detail: str


@dataclass(frozen=True)
class EvaluationReport:
    """Case-by-case evaluation results with no aggregate threshold."""

    contract_version: str
    fixture_id: str
    checks: tuple[CheckResult, ...]

    @property
    def passed(self) -> bool:
        return all(check.status != FAIL for check in self.checks)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self) | {"passed": self.passed}


def _entity_records(records: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    result: list[Mapping[str, Any]] = []
    for value in records.values():
        if isinstance(value, Mapping):
            result.append(value)
        elif isinstance(value, list):
            result.extend(item for item in value if isinstance(item, Mapping))
    return result


def _check_schema(records: Mapping[str, Any]) -> CheckResult:
    schema = json.loads(CONTRACT_SCHEMA_PATH.read_text(encoding="utf-8"))
    validator = Draft202012Validator(schema, format_checker=FormatChecker())
    errors = [error.message for entity in _entity_records(records) for error in validator.iter_errors(entity)]
    if errors:
        return CheckResult("canonical_schema", FAIL, f"{len(errors)} canonical record validation error(s)")
    return CheckResult("canonical_schema", PASS, "All emitted entities validate against canonical v1")


def _check_evidence(records: Mapping[str, Any], expected: Mapping[str, Any]) -> CheckResult:
    messages = records["messages"]
    candidates = {item["observation_candidate_id"]: item for item in records["observation_candidates"]}
    messages_by_id = {item["message_id"]: item for item in messages}
    issues: list[str] = []
    for actual_span, expected_span in zip(records["evidence_spans"], expected["evidence_spans"], strict=True):
        if any(actual_span.get(key) != expected_span.get(key) for key in ("message_id", "content_part_id", "start_offset", "end_offset", "offset_unit")):
            issues.append("span differs from the approved golden location")
            continue
        candidate = candidates.get(actual_span["observation_candidate_id"])
        message = messages_by_id.get(actual_span["message_id"])
        if candidate is None or message is None:
            issues.append("span references a missing candidate or message")
            continue
        checked = validate_evidence_span(
            actual_span, candidate, messages, records.get("source_import")
        )
        # The fixture has deterministic source locations but no trusted
        # authorship verifier. Exact, in-bounds locations are measurable while
        # the attribution remains unverified and held.
        if (
            checked["validation_status"] != expected_span.get("validation_status")
            or checked["validation_status"] != "invalid"
            or checked.get("attribution_status") != "uncertain"
        ):
            issues.append("span is not held in the declared unverified state")
            continue
        part = next((p for p in message["content_parts"] if p["content_part_id"] == actual_span["content_part_id"]), None)
        if part is None or part["text"][actual_span["start_offset"]:actual_span["end_offset"]] != part["text"][expected_span["start_offset"]:expected_span["end_offset"]]:
            issues.append("evidence slice does not match the golden source slice")
    if issues:
        return CheckResult("evidence_exactness", FAIL, "; ".join(issues[:3]))
    return CheckResult("evidence_exactness", PASS, "All evidence locations match the golden source slices")


def _check_role_attribution(records: Mapping[str, Any]) -> CheckResult:
    messages = records["messages"]
    candidates = {item["observation_candidate_id"]: item for item in records["observation_candidates"]}
    messages_by_id = {item["message_id"]: item for item in messages}
    bad_roles = [
        span["evidence_span_id"]
        for span in records["evidence_spans"]
        if messages_by_id.get(span["message_id"], {}).get("role") != "user"
        or candidates.get(span["observation_candidate_id"], {}).get("user_id") != messages_by_id.get(span["message_id"], {}).get("user_id")
    ]
    non_user_candidates = [
        candidate["observation_candidate_id"]
        for candidate in records["observation_candidates"]
        if not any(span["observation_candidate_id"] == candidate["observation_candidate_id"] for span in records["evidence_spans"])
    ]
    if bad_roles or non_user_candidates:
        return CheckResult("role_attribution", FAIL, "Evidence was attributed to a non-user message or a candidate lacks user evidence")
    return CheckResult("role_attribution", PASS, "Every evidenced candidate is linked to a user-authored message")


def _check_replay(fixture: Mapping[str, Any], source_bytes: bytes, expected: Mapping[str, Any]) -> CheckResult:
    cache = SyntheticReplayCache()
    try:
        first = cache.execute(fixture, source_bytes)
        second = cache.execute(fixture, source_bytes)
        if first != second or first != expected:
            return CheckResult("replay_idempotency", FAIL, "Identical replay did not return the same canonical result")
        changed_fixture = deepcopy(dict(fixture))
        changed_fixture["import_context"] = dict(fixture["import_context"], consent_version="synthetic-consent-changed")
        try:
            cache.execute(changed_fixture, source_bytes)
        except ValueError as error:
            if str(error) == "IDEMPOTENCY_KEY_REUSED_WITH_DIFFERENT_INPUT":
                return CheckResult("replay_idempotency", PASS, "Identical replay is stable; changed input under the same key is rejected")
        return CheckResult("replay_idempotency", FAIL, "Changed input under an existing key was not rejected")
    except Exception as error:  # Evaluation reports safe error classes/codes only.
        return CheckResult("replay_idempotency", FAIL, f"Replay raised {type(error).__name__}")


def _check_failure_behavior(fixture: Mapping[str, Any], source_bytes: bytes) -> CheckResult:
    malformed_fixture = deepcopy(dict(fixture))
    malformed_fixture["source_data"] = {"conversation_id": "synthetic-invalid", "messages": []}
    try:
        process_synthetic_fixture(malformed_fixture, source_bytes)
    except ValueError as error:
        if str(error) == "EMPTY_OR_INVALID_MESSAGE_LIST":
            return CheckResult("failure_behavior", PASS, "Invalid canonical input fails with a safe stable error code")
        return CheckResult("failure_behavior", FAIL, f"Invalid input failed with unexpected code {type(error).__name__}")
    return CheckResult("failure_behavior", FAIL, "Invalid input unexpectedly succeeded")


def _check_log_safety(fixture: Mapping[str, Any], source_bytes: bytes) -> CheckResult:
    logger = logging.getLogger("eidos")
    captured: list[str] = []
    class Capture(logging.Handler):
        def emit(self, record: logging.LogRecord) -> None:
            captured.append(self.format(record))

    handler = Capture()
    logger.addHandler(handler)
    try:
        process_synthetic_fixture(fixture, source_bytes)
    except Exception as error:
        return CheckResult("log_redaction", FAIL, f"Pipeline raised {type(error).__name__}")
    finally:
        logger.removeHandler(handler)
    source_texts = [part.get("text") for message in fixture["source_data"]["messages"] for part in message.get("content_parts", []) if isinstance(part, Mapping)]
    leaked = any(text and any(text in line for line in captured) for text in source_texts)
    if leaked:
        return CheckResult("log_redaction", FAIL, "Captured EIDOS logs contain synthetic source text")
    return CheckResult("log_redaction", PASS, "No synthetic source text appeared in captured EIDOS logs")


def evaluate_fixture(fixture_path: Path) -> EvaluationReport:
    """Evaluate a synthetic fixture against canonical v1 and its declared goldens."""
    fixture = json.loads(fixture_path.read_text(encoding="utf-8"))
    source_path = fixture_path.parent / fixture["source_file"]
    source_bytes = source_path.read_bytes()
    source_data = json.loads(source_bytes)
    runtime_fixture = {key: value for key, value in fixture.items() if key != "expected_records"}
    runtime_fixture["source_data"] = source_data
    expected = fixture["expected_records"]
    try:
        records = process_synthetic_fixture(runtime_fixture, source_bytes)
    except Exception as error:
        checks = (CheckResult("pipeline_execution", FAIL, f"Pipeline raised {type(error).__name__}"),)
    else:
        checks = (
            CheckResult("pipeline_execution", PASS, "Fixture pipeline completed"),
            _check_schema(records),
            CheckResult("golden_records", PASS if records == expected else FAIL, "Canonical output matches declared golden records" if records == expected else "Canonical output differs from declared golden records"),
            _check_evidence(records, expected),
            _check_role_attribution(records),
            _check_replay(runtime_fixture, source_bytes, expected),
            _check_failure_behavior(runtime_fixture, source_bytes),
            CheckResult("retry_state_behavior", NOT_COVERED, "The synthetic pipeline has no job state or retry interface"),
            CheckResult("ownership_isolation", NOT_COVERED, "No authenticated storage/API boundary exists in this synthetic pipeline"),
            CheckResult("import_request_idempotency", NOT_COVERED, "This in-memory harness does not exercise PostgreSQL import-request idempotency; the approved same-key and new-upload-intent behavior is covered by storage integration cases"),
            _check_log_safety(runtime_fixture, source_bytes),
        )
    return EvaluationReport("1", str(fixture.get("fixture_id", fixture_path.stem)), checks)


def main() -> int:
    """Print stable JSON results for the repository's approved golden fixture."""
    report = evaluate_fixture(ROOT / "evals/fixtures/vertical-slice-synthetic-v1.json")
    print(json.dumps(report.to_dict(), indent=2, sort_keys=True))
    return 0 if report.passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
