"""Fixed, narrow HLM baseline for the E75 synthetic held-out release.

The rules below are frozen from separate invented development examples before
the held-out source is opened. They are not a general language model.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from hashlib import sha256
import json
from pathlib import Path
import re

from .rights import DescriptorBinding, authorize_current

BASELINE_VERSION = "v0.5-m6-frozen-small-development-rule-hlm-v1"
MUSIC_CONCEPT_ID = "hlm:concept:preference:music"
LOCK_SHA256 = "3c5166c9e35bac37ef1f8fab91e1565cd998484d3dc2ec34e4f4e663bf8cd963"
DESCRIPTOR_SHA256 = "c98269a69202a953da04543bb1744133b987d76949d4687dc22e33130dc7c16d"
RIGHTS_SHA256 = "d8d3b585f5a5af8a13afdb49292ee1809cdeda74ef14958d88a0930556de7233"
EXPECTATIONS_SHA256 = "b40b647b96fb74ef86aa56d2cc270ace0eb36dbd8fdcb7301caa634b329dd1d4"
SOURCE_SHA256 = "160218368fa686995eee5d07a3fa27a815f3d2a4d19f0117e963425b2289db9c"


class HeldoutNotAuthorized(PermissionError):
    """The current rights or exact frozen release binding denied evaluation."""


@dataclass(frozen=True)
class BaselineDecision:
    decision: str
    concept_id: str | None
    reason: str


@dataclass(frozen=True)
class CaseResult:
    record_id: str
    group_id: str
    language: str
    expression_type: str
    expected_decision: str
    expected_concept_id: str | None
    actual_decision: str
    actual_concept_id: str | None
    outcome: str
    reason: str
    source_locator: str
    exact_text_sha256: str


@dataclass(frozen=True)
class TypeSummary:
    language: str
    expression_type: str
    cases: int
    expected_positives: int
    positives: int
    misses: int
    abstentions: int
    false_positives: int


@dataclass(frozen=True)
class HeldoutReport:
    baseline_version: str
    lock_sha256: str
    descriptor_sha256: str
    rights_manifest_sha256: str
    expectations_sha256: str
    source_sha256: str
    cases: tuple[CaseResult, ...]
    by_type: tuple[TypeSummary, ...]
    limits: tuple[str, ...]


_EN_POSITIVE = re.compile(r"\bI\s+(?:really\s+)?(?:like|love|enjoy|prefer)\s+(?:listening\s+to\s+)?(?:music|songs)\b", re.I)
_KO_POSITIVE = re.compile(r"(?:나는|저는|내가)\s*(?:음악|노래)(?:을|를|이|가)?\s*(?:정말\s*)?(?:좋아|즐겨|선호)")
_EN_NEGATED = re.compile(r"\b(?:not|never|don't|do not|no longer)\b", re.I)
_KO_NEGATED = re.compile(r"(?:안\s*좋아|좋아하지\s*않|싫어|아니|않아)")
_EN_HYPOTHETICAL = re.compile(r"\b(?:if|would|might|could|suppose|imagine)\b", re.I)
_KO_HYPOTHETICAL = re.compile(r"(?:만약|라면|이라면|가정|것이다)")


def fixture_hlm_baseline(text: str, *, role: str, language: str) -> BaselineDecision:
    """Recognize only explicit first-person music preference in two languages."""
    abstain = lambda reason: BaselineDecision("abstain", None, reason)
    if role != "user":
        return abstain("non_user_role")
    if language not in {"ko", "en"} or not isinstance(text, str):
        return abstain("unsupported_input")
    if any(mark in text for mark in ('"', "“", "”", "‘", "’", "'")):
        return abstain("quoted_or_ambiguous")
    if language == "ko":
        if _KO_NEGATED.search(text):
            return abstain("negated")
        if _KO_HYPOTHETICAL.search(text):
            return abstain("hypothetical")
        positive = _KO_POSITIVE.search(text)
    else:
        if _EN_NEGATED.search(text):
            return abstain("negated")
        if _EN_HYPOTHETICAL.search(text):
            return abstain("hypothetical")
        positive = _EN_POSITIVE.search(text)
    if positive is None:
        return abstain("unsupported_or_insufficient")
    return BaselineDecision("mapped", MUSIC_CONCEPT_ID, "explicit_first_person_music_preference")


def _fixed_metadata(fixture_dir: Path) -> tuple[dict, dict, dict, bytes]:
    pinned = (
        ("heldout_release.lock.json", LOCK_SHA256),
        ("heldout_descriptor.json", DESCRIPTOR_SHA256),
        ("heldout_expectations.json", EXPECTATIONS_SHA256),
        ("heldout_rights.json", RIGHTS_SHA256),
    )
    loaded: list[dict] = []
    rights_bytes = b""
    for filename, digest in pinned:
        try:
            data = (fixture_dir / filename).read_bytes()
        except OSError as exc:
            raise HeldoutNotAuthorized("metadata_unavailable") from exc
        if sha256(data).hexdigest() != digest:
            raise HeldoutNotAuthorized("metadata_digest_mismatch")
        if filename == "heldout_rights.json":
            rights_bytes = data
        else:
            try:
                parsed = json.loads(data)
            except (UnicodeDecodeError, ValueError) as exc:
                raise HeldoutNotAuthorized("invalid_metadata") from exc
            if not isinstance(parsed, dict):
                raise HeldoutNotAuthorized("invalid_metadata")
            loaded.append(parsed)
    lock, descriptor, expectations = loaded
    if (lock.get("descriptor_sha256"), lock.get("expectations_sha256"),
            lock.get("rights_manifest_sha256"), lock.get("source_sha256")) != (
                DESCRIPTOR_SHA256, EXPECTATIONS_SHA256, RIGHTS_SHA256, SOURCE_SHA256):
        raise HeldoutNotAuthorized("lock_binding_mismatch")
    if (descriptor.get("source_id"), descriptor.get("source_revision"),
            descriptor.get("source_sha256"), descriptor.get("descriptor_version")) != (
                lock.get("source_id"), lock.get("source_revision"),
                SOURCE_SHA256, "v0.5-m6-heldout-v1"):
        raise HeldoutNotAuthorized("descriptor_binding_mismatch")
    if (expectations.get("source_id"), expectations.get("source_revision"),
            expectations.get("source_sha256"), expectations.get("descriptor_sha256"),
            expectations.get("rights_manifest_sha256")) != (
                lock.get("source_id"), lock.get("source_revision"), SOURCE_SHA256,
                DESCRIPTOR_SHA256, RIGHTS_SHA256):
        raise HeldoutNotAuthorized("expectation_binding_mismatch")
    if (expectations.get("authoring_role"), expectations.get("authoring_method"),
            expectations.get("limits")) != (
                "CTO02", "self_authored_synthetic_before_product_output",
                ["not_human_review", "not_human_gold", "not_real_user_quality", "small_fixed_sample"]):
        raise HeldoutNotAuthorized("expectation_provenance_mismatch")
    groups = descriptor.get("groups")
    if (not isinstance(groups, list) or len(groups) != 2
            or {(group.get("group_id"), group.get("language"), group.get("split"))
                for group in groups} != {
                    ("synthetic-heldout-ko-001", "ko", "held_out"),
                    ("synthetic-heldout-en-001", "en", "held_out"),
                }
            or not descriptor.get("product_index_excluded")
            or any(group["group_id"] in descriptor.get("development_group_ids", []) for group in groups)):
        raise HeldoutNotAuthorized("heldout_split_mismatch")
    return lock, descriptor, expectations, rights_bytes


def evaluate_heldout(
    source_path: Path, *, fixture_dir: Path, withdrawal_registry: Path,
    evaluated_at: datetime,
) -> HeldoutReport:
    """Evaluate only exact authorized fixture records; return no source text."""
    lock, descriptor, expectations, rights_bytes = _fixed_metadata(fixture_dir)
    binding = DescriptorBinding(
        descriptor["descriptor_version"], DESCRIPTOR_SHA256,
        descriptor["source_id"], descriptor["source_revision"],
    )
    for operation in ("read", "transform", "review"):
        decision = authorize_current(
            rights_bytes, registry=withdrawal_registry,
            expected_manifest_sha256=RIGHTS_SHA256,
            expected_descriptor=binding, operation=operation,
            evaluated_at=evaluated_at,
        )
        if not decision.allowed:
            raise HeldoutNotAuthorized(f"{operation}:{decision.reason}")
    source_bytes = source_path.read_bytes()
    if sha256(source_bytes).hexdigest() != SOURCE_SHA256:
        raise HeldoutNotAuthorized("source_digest_mismatch")
    try:
        source = json.loads(source_bytes)
    except (UnicodeDecodeError, ValueError) as exc:
        raise HeldoutNotAuthorized("invalid_source") from exc
    if not isinstance(source, dict) or (
        source.get("source_id"), source.get("source_revision"),
        source.get("release_id")) != (
            descriptor["source_id"], descriptor["source_revision"],
            "invented:v05-heldout-bilingual-001"):
        raise HeldoutNotAuthorized("source_identity_mismatch")
    source_records = source.get("records")
    expected_cases = expectations.get("cases")
    if (not isinstance(source_records, list) or not isinstance(expected_cases, list)
            or len(source_records) != len(expected_cases) or len(expected_cases) != 12):
        raise HeldoutNotAuthorized("case_count_mismatch")
    by_id = {record.get("record_id"): record for record in source_records if isinstance(record, dict)}
    if len(by_id) != len(source_records):
        raise HeldoutNotAuthorized("duplicate_source_id")
    results: list[CaseResult] = []
    for expected in expected_cases:
        if not isinstance(expected, dict) or expected.get("record_id") not in by_id:
            raise HeldoutNotAuthorized("expected_case_missing")
        record = by_id[expected["record_id"]]
        text = record.get("text")
        if not isinstance(text, str) or not text:
            raise HeldoutNotAuthorized("invalid_source_text")
        locator = f"{binding.source_id}@{binding.source_revision}#record={expected['record_id']}"
        if (expected.get("source_locator") != locator
                or expected.get("exact_text_sha256") != sha256(text.encode()).hexdigest()
                or any(record.get(key) != expected.get(key) for key in (
                    "record_id", "group_id", "language", "role"))
                or expected.get("reference_state") != "synthetic_expected_not_human_reviewed"
                or expected.get("expected_pdm_decision") != "abstain"):
            raise HeldoutNotAuthorized("case_lineage_mismatch")
        actual = fixture_hlm_baseline(text, role=record["role"], language=record["language"])
        expected_decision = expected.get("expected_hlm_decision")
        expected_concept = expected.get("expected_hlm_concept_id")
        if expected_decision == "mapped" and expected_concept == MUSIC_CONCEPT_ID:
            outcome = "positive" if (actual.decision, actual.concept_id) == (
                "mapped", MUSIC_CONCEPT_ID) else "miss"
        elif expected_decision == "abstain" and expected_concept is None:
            outcome = "abstention" if actual.decision == "abstain" else "false_positive"
        else:
            raise HeldoutNotAuthorized("unsupported_expected_label")
        results.append(CaseResult(
            expected["record_id"], record["group_id"], record["language"],
            expected["expression_type"], expected_decision, expected_concept,
            actual.decision, actual.concept_id, outcome, actual.reason,
            locator, expected["exact_text_sha256"],
        ))
    if len({case.record_id for case in results}) != len(results):
        raise HeldoutNotAuthorized("duplicate_expectation_id")
    summaries: list[TypeSummary] = []
    for language, expression_type in sorted({(case.language, case.expression_type) for case in results}):
        subset = [case for case in results if (case.language, case.expression_type) == (language, expression_type)]
        summaries.append(TypeSummary(
            language, expression_type, len(subset),
            sum(case.expected_decision == "mapped" for case in subset),
            sum(case.outcome == "positive" for case in subset),
            sum(case.outcome == "miss" for case in subset),
            sum(case.actual_decision == "abstain" for case in subset),
            sum(case.outcome == "false_positive" for case in subset),
        ))
    final_gate = authorize_current(
        rights_bytes, registry=withdrawal_registry,
        expected_manifest_sha256=RIGHTS_SHA256,
        expected_descriptor=binding, operation="review",
        evaluated_at=evaluated_at,
    )
    if not final_gate.allowed:
        raise HeldoutNotAuthorized(f"review:{final_gate.reason}")
    return HeldoutReport(
        BASELINE_VERSION, LOCK_SHA256, DESCRIPTOR_SHA256, RIGHTS_SHA256,
        EXPECTATIONS_SHA256, SOURCE_SHA256, tuple(results), tuple(summaries),
        ("frozen_small_development_rule_baseline", "no_heldout_tuning", "pdm_not_evaluated",
         "no_ai_judge", "not_human_gold", "no_generalized_rule_or_population_quality_claim"),
    )
