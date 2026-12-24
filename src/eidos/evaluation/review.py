"""Rights-gated synthetic expectation review of the fixed M5 release.

The EIDOS-authored expectations were fixed before product output was seen.
They are neither human review nor human gold. This module never accepts product
output or treats an E73 candidate as an approved label.
"""

from __future__ import annotations

import json
import unicodedata
from dataclasses import asdict, dataclass
from datetime import datetime
from hashlib import sha256
from pathlib import Path

from .heldout import DESCRIPTOR_SHA256 as HELDOUT_DESCRIPTOR_SHA256
from .heldout import EXPECTATIONS_SHA256 as HELDOUT_EXPECTATIONS_SHA256
from .heldout import RIGHTS_SHA256 as HELDOUT_RIGHTS_SHA256
from .heldout import SOURCE_SHA256 as HELDOUT_SOURCE_SHA256
from .heldout import _fixed_metadata as _fixed_heldout_metadata
from .rights import DescriptorBinding, authorize_current
from .transform import (
    E71_DESCRIPTOR,
    E72_RIGHTS_SHA256,
    E73_SOURCE_SHA256,
    HeldoutTransformation,
    Transformation,
    _heldout_output_sha256,
    transform_heldout_records,
)

REFERENCE_VERSION = "v0.5-m5-synthetic-expectation-v2"
M2_CONTRACT_VERSION = "v0.5-m2-label-metadata-v1"
E73_OUTPUT_SHA256 = "05f66b862a0e8ea28568055458022eec1711f6083911d5c0b961e385b161f409"
REFERENCE_SHA256 = "25437f73fdf87e47b6108000b34a6ab1ee6e001acb9e4ab01661b73daaf20400"


class ReviewNotAuthorized(PermissionError):
    """The exact release or current review permission could not be verified."""


@dataclass(frozen=True)
class ReferenceExpectation:
    label_record_id: str
    candidate_id: str
    label_domain: str
    hlm_role: str | None
    pdm_category_id: str | None
    candidate_label_id: str | None
    synthetic_judgment: str
    synthetic_expected_label_id: str | None
    reference_state: str
    reference_label_id: str | None
    adjudication: str
    abstention_reason: str | None
    source_locator: str | None
    start: int | None
    end: int | None
    exact_text_sha256: str | None
    group_id: str | None
    split: str | None
    language: str | None


@dataclass(frozen=True)
class Review:
    source_id: str
    source_revision: str
    source_sha256: str
    rights_manifest_sha256: str
    descriptor_sha256: str
    transform_output_sha256: str
    reference_sha256: str
    reference_version: str
    authoring_role: str
    authoring_method: str
    limits: tuple[str, ...]
    labels: tuple[ReferenceExpectation, ...]


@dataclass(frozen=True)
class HeldoutReferenceRecord:
    record_id: str
    group_id: str
    language: str
    role: str
    source_locator: str
    start: int
    end: int
    exact_text_sha256: str
    expected_hlm_decision: str
    synthetic_expected_hlm_concept_id: str | None
    expected_pdm_decision: str
    reference_state: str


@dataclass(frozen=True)
class HeldoutReview:
    source_id: str
    source_revision: str
    source_sha256: str
    rights_manifest_sha256: str
    descriptor_sha256: str
    expectations_sha256: str
    transform_output_sha256: str
    expectation_version: str
    authoring_role: str
    authoring_method: str
    limits: tuple[str, ...]
    records: tuple[HeldoutReferenceRecord, ...]


def review_heldout_records(
    source_path: Path, *, transformation: HeldoutTransformation,
    fixture_dir: Path, withdrawal_registry: Path, evaluated_at: datetime,
) -> HeldoutReview:
    """Review E75 JSON-record lineage against frozen synthetic expectations."""
    _lock, descriptor, expectations, rights_bytes = _fixed_heldout_metadata(fixture_dir)
    binding = DescriptorBinding(
        descriptor["descriptor_version"], HELDOUT_DESCRIPTOR_SHA256,
        descriptor["source_id"], descriptor["source_revision"],
    )
    if (not isinstance(transformation, HeldoutTransformation)
            or transformation.source_id != binding.source_id
            or transformation.source_revision != binding.source_revision
            or transformation.source_sha256 != HELDOUT_SOURCE_SHA256
            or transformation.rights_manifest_sha256 != HELDOUT_RIGHTS_SHA256
            or transformation.descriptor_sha256 != HELDOUT_DESCRIPTOR_SHA256
            or transformation.expectations_sha256 != HELDOUT_EXPECTATIONS_SHA256
            or transformation.output_sha256 != _heldout_output_sha256(transformation)):
        raise ReviewNotAuthorized("unapproved_heldout_transform")
    for operation in ("read", "review"):
        decision = authorize_current(
            rights_bytes, registry=withdrawal_registry,
            expected_manifest_sha256=HELDOUT_RIGHTS_SHA256,
            expected_descriptor=binding, operation=operation,
            evaluated_at=evaluated_at,
        )
        if not decision.allowed:
            raise ReviewNotAuthorized(f"{operation}:{decision.reason}")
    reproduced = transform_heldout_records(
        source_path, fixture_dir=fixture_dir,
        withdrawal_registry=withdrawal_registry, evaluated_at=evaluated_at,
    )
    if reproduced != transformation:
        raise ReviewNotAuthorized("heldout_transform_mismatch")
    by_id = {record.record_id: record for record in transformation.records}
    references: list[HeldoutReferenceRecord] = []
    for expected in expectations["cases"]:
        record = by_id.get(expected["record_id"])
        if (record is None or record.source_locator != expected.get("source_locator")
                or record.exact_text_sha256 != expected.get("exact_text_sha256")
                or record.group_id != expected.get("group_id")
                or record.language != expected.get("language")
                or record.role != expected.get("role")
                or expected.get("reference_state") != "synthetic_expected_not_human_reviewed"
                or expected.get("expected_pdm_decision") != "abstain"):
            raise ReviewNotAuthorized("heldout_reference_lineage_mismatch")
        hlm_decision = expected.get("expected_hlm_decision")
        hlm_concept = expected.get("expected_hlm_concept_id")
        if not ((hlm_decision == "mapped" and hlm_concept == "hlm:concept:preference:music")
                or (hlm_decision == "abstain" and hlm_concept is None)):
            raise ReviewNotAuthorized("unsupported_synthetic_reference")
        references.append(HeldoutReferenceRecord(
            record.record_id, record.group_id, record.language, record.role,
            record.source_locator, record.start, record.end,
            record.exact_text_sha256, hlm_decision, hlm_concept,
            "abstain", "synthetic_expected_not_human_reviewed",
        ))
    if len(references) != len(transformation.records):
        raise ReviewNotAuthorized("heldout_reference_count_mismatch")
    final_gate = authorize_current(
        rights_bytes, registry=withdrawal_registry,
        expected_manifest_sha256=HELDOUT_RIGHTS_SHA256,
        expected_descriptor=binding, operation="review",
        evaluated_at=evaluated_at,
    )
    if not final_gate.allowed:
        raise ReviewNotAuthorized(f"review:{final_gate.reason}")
    return HeldoutReview(
        binding.source_id, binding.source_revision, HELDOUT_SOURCE_SHA256,
        HELDOUT_RIGHTS_SHA256, HELDOUT_DESCRIPTOR_SHA256,
        HELDOUT_EXPECTATIONS_SHA256, transformation.output_sha256,
        expectations["expectation_version"], expectations["authoring_role"],
        expectations["authoring_method"], tuple(expectations["limits"]),
        tuple(references),
    )


def _unique_fields(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate reference field")
        result[key] = value
    return result


def _verified_transform(transformation: Transformation) -> bool:
    if not isinstance(transformation, Transformation):
        return False
    if (transformation.source_id, transformation.source_revision,
            transformation.source_sha256, transformation.rights_manifest_sha256,
            transformation.m3_descriptor_version, transformation.m3_descriptor_sha256,
            transformation.output_sha256) != (
                E71_DESCRIPTOR.source_id, E71_DESCRIPTOR.source_revision,
                E73_SOURCE_SHA256, E72_RIGHTS_SHA256,
                E71_DESCRIPTOR.version, E71_DESCRIPTOR.sha256, E73_OUTPUT_SHA256):
        return False
    envelope = {
        "source_id": transformation.source_id,
        "source_revision": transformation.source_revision,
        "source_sha256": transformation.source_sha256,
        "rights_manifest_sha256": transformation.rights_manifest_sha256,
        "m3_descriptor_version": transformation.m3_descriptor_version,
        "m3_descriptor_sha256": transformation.m3_descriptor_sha256,
        "transform_version": transformation.transform_version,
        "normalization_version": transformation.normalization_version,
        "split_version": transformation.split_version,
        "outcomes": [asdict(outcome) for outcome in transformation.outcomes],
    }
    return sha256(json.dumps(envelope, ensure_ascii=False, sort_keys=True,
                             separators=(",", ":")).encode()).hexdigest() == E73_OUTPUT_SHA256


def review_synthetic_evidence(
    source_path: Path, *, rights_manifest_bytes: bytes,
    withdrawal_registry: Path, evaluated_at: datetime,
    transformation: Transformation, reference_bytes: bytes,
) -> Review:
    """Reauthorize review before reading source and retain metadata-only results.

    The caller supplies E73's pinned transformation and pre-fixed synthetic
    expectations. Product output is deliberately absent from the interface.
    """
    if not _verified_transform(transformation):
        raise ReviewNotAuthorized("unapproved_transform_output")
    if not isinstance(reference_bytes, bytes) or sha256(reference_bytes).hexdigest() != REFERENCE_SHA256:
        raise ReviewNotAuthorized("reference_mismatch")
    decision = authorize_current(
        rights_manifest_bytes, registry=withdrawal_registry,
        expected_manifest_sha256=E72_RIGHTS_SHA256,
        expected_descriptor=E71_DESCRIPTOR, operation="review",
        evaluated_at=evaluated_at,
    )
    if not decision.allowed:
        raise ReviewNotAuthorized(f"review:{decision.reason}")
    source_bytes = source_path.read_bytes()
    if sha256(source_bytes).hexdigest() != E73_SOURCE_SHA256:
        raise ReviewNotAuthorized("source_digest_mismatch")
    try:
        source = source_bytes.decode("utf-8")
        reference = json.loads(reference_bytes.decode("utf-8"), object_pairs_hook=_unique_fields)
    except (UnicodeDecodeError, ValueError) as exc:
        raise ReviewNotAuthorized("invalid_reference_or_source") from exc
    if not isinstance(reference, dict) or any(reference.get(key) != value for key, value in {
        "contract_version": M2_CONTRACT_VERSION,
        "reference_version": REFERENCE_VERSION,
        "descriptor_sha256": E71_DESCRIPTOR.sha256,
        "rights_manifest_sha256": E72_RIGHTS_SHA256,
        "source_id": E71_DESCRIPTOR.source_id,
        "source_revision": E71_DESCRIPTOR.source_revision,
        "source_sha256": E73_SOURCE_SHA256,
        "transform_output_sha256": E73_OUTPUT_SHA256,
        "authoring_role": "Slave07",
        "authoring_method": "agent_authored_from_pinned_synthetic_source_before_product_output",
        "limits": ["synthetic_only", "not_human_review", "not_human_gold", "not_real_user_quality"],
        "model_candidate": {"state": "not_run"},
        "ai_evaluation": {"state": "not_run"},
    }.items()):
        raise ReviewNotAuthorized("reference_binding_mismatch")
    records = reference.get("records")
    if not isinstance(records, list) or not records:
        raise ReviewNotAuthorized("invalid_reference_records")
    outcomes = {item.candidate_id: item for item in transformation.outcomes}
    if len(outcomes) != len(transformation.outcomes):
        raise ReviewNotAuthorized("ambiguous_candidate_tie")
    labels: list[ReferenceExpectation] = []
    seen: set[str] = set()
    for record in records:
        if not isinstance(record, dict) or not isinstance(record.get("label_record_id"), str):
            raise ReviewNotAuthorized("invalid_reference_record")
        record_id = record["label_record_id"]
        if record_id in seen:
            raise ReviewNotAuthorized("duplicate_reference_record")
        seen.add(record_id)
        outcome = outcomes.get(record.get("candidate_id"))
        if outcome is None:
            raise ReviewNotAuthorized("candidate_missing")
        domain = record.get("label_domain")
        role = record.get("hlm_role")
        category = record.get("pdm_category_id")
        if (domain == "hlm" and (role not in {"situation", "action", "participant", "context"}
                                 or category is not None)) or (domain == "pdm" and role is not None):
            raise ReviewNotAuthorized("label_domain_mismatch")
        if domain not in {"hlm", "pdm"} or record.get("candidate_label_id") is not None:
            raise ReviewNotAuthorized("unapproved_candidate_label")
        start, end = record.get("start"), record.get("end")
        lineage = (
            outcome.decision == "candidate" and type(start) is int and type(end) is int
            and 0 <= start < end <= len(source)
            and all(record.get(key) == getattr(outcome, key) for key in (
                "candidate_id", "source_locator", "start", "end", "exact_text_sha256",
                "group_id", "split", "language"))
            and sha256(source[start:end].encode()).hexdigest() == record.get("exact_text_sha256")
            and sha256(unicodedata.normalize("NFC", source[start:end]).encode()).hexdigest()
            == outcome.normalized_text_sha256
        )
        reference_value = record.get("reference_value")
        if not isinstance(reference_value, dict):
            raise ReviewNotAuthorized("invalid_reference_value")
        if (reference_value != {
                    "state": "not_reviewed", "label_id": None,
                    "reviewer": None, "provenance": None,
                }
                or record.get("observation") != {
                    "state": "observed_synthetic",
                    "evidence_ref": {
                        "source_locator": record.get("source_locator"),
                        "exact_text_sha256": record.get("exact_text_sha256"),
                    },
                }
                or record.get("proposed_interpretation") != {"state": "not_available"}
                or record.get("evaluation_judgments") != [
                    {"evaluator_slot": slot, "state": "not_run", "judgment": None}
                    for slot in ("evaluation_a", "evaluation_b")
                ]):
            raise ReviewNotAuthorized("m2_metadata_mismatch")
        judgment = record.get("synthetic_judgment")
        expected_label = record.get("synthetic_expected_label_id")
        ref_state = reference_value.get("state")
        ref_label = reference_value.get("label_id")
        abstention = record.get("abstention_reason")
        if judgment == "supported":
            if (not isinstance(expected_label, str) or not expected_label
                    or record.get("adjudication") != "pending" or abstention is not None
                    or (domain == "hlm" and not expected_label.startswith("synthetic:hlm:"))
                    or (domain == "pdm" and (not category or not expected_label.startswith("synthetic:pdm:")))):
                raise ReviewNotAuthorized("invalid_synthetic_expectation")
        elif judgment == "abstained":
            if (expected_label is not None or record.get("adjudication") != "abstained"
                    or not isinstance(abstention, str) or not abstention):
                raise ReviewNotAuthorized("invalid_abstention")
        else:
            raise ReviewNotAuthorized("invalid_judgment")
        if not lineage:
            judgment, expected_label = "abstained", None
            abstention = "evidence_lineage_mismatch"
        labels.append(ReferenceExpectation(
            record_id, outcome.candidate_id, domain, role, category, None,
            judgment, expected_label, ref_state, ref_label,
            "abstained" if not lineage else record["adjudication"], abstention,
            outcome.source_locator if lineage else None,
            start if lineage else None, end if lineage else None,
            outcome.exact_text_sha256 if lineage else None,
            outcome.group_id if lineage else None, outcome.split if lineage else None,
            outcome.language if lineage else None,
        ))
    return Review(
        E71_DESCRIPTOR.source_id, E71_DESCRIPTOR.source_revision, E73_SOURCE_SHA256,
        E72_RIGHTS_SHA256, E71_DESCRIPTOR.sha256, E73_OUTPUT_SHA256,
        REFERENCE_SHA256, REFERENCE_VERSION, reference["authoring_role"],
        reference["authoring_method"], tuple(reference["limits"]), tuple(labels),
    )
