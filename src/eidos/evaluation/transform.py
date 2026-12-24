"""Rights-gated transformation of an EIDOS-authored synthetic evaluation source.

This is an evaluation candidate path, separate from approved HLM mappings and
the authenticated product import path. No model or external service is used.
"""

from __future__ import annotations

import json
import unicodedata
from dataclasses import asdict, dataclass, replace
from datetime import datetime
from hashlib import sha256
from pathlib import Path

from .heldout import DESCRIPTOR_SHA256 as HELDOUT_DESCRIPTOR_SHA256
from .heldout import EXPECTATIONS_SHA256 as HELDOUT_EXPECTATIONS_SHA256
from .heldout import RIGHTS_SHA256 as HELDOUT_RIGHTS_SHA256
from .heldout import SOURCE_SHA256 as HELDOUT_SOURCE_SHA256
from .heldout import _fixed_metadata as _fixed_heldout_metadata
from .rights import DescriptorBinding, authorize_current

TRANSFORM_VERSION = "v0.5-m4-unicode-evidence-v1"
NORMALIZATION_VERSION = "NFC-Unicode-16.0.0"
SPLIT_VERSION = "v0.5-m3-group-split-v1"
E72_RIGHTS_SHA256 = "7b9e17c62b42a52fa5931c6fdda7a4ef29016f5a94d9beee12f0d3871736e989"
E73_SOURCE_SHA256 = "5bd82c122b817d490dc0907dae74e660ef81aab1f517f496c289a1e247e6a2bc"
E71_DESCRIPTOR = DescriptorBinding(
    "v1", "c7aa26faa9e830505f1eaaa33e2cc484ce9790fe5f1af35eeb56be895edc35e9",
    "synthetic:eval-catalog-row-001", "r1",
)
_APPROVED_SPLITS = {
    "synthetic-conversation-A": "train",
    "synthetic-conversation-B": "validation",
}
_APPROVED_LANGUAGES = {
    "synthetic-conversation-A": "ko",
    "synthetic-conversation-B": "en",
}


class SourceNotAuthorized(PermissionError):
    """Rights or immutable source binding denied before/at source read."""


@dataclass(frozen=True)
class CandidateSpan:
    candidate_id: str
    group_id: str
    split: str
    language: str
    start: int  # Unicode code-point offset in the exact decoded source
    end: int
    exact_text_sha256: str
    source_locator: str


@dataclass(frozen=True)
class SpanOutcome:
    candidate_id: str
    decision: str  # candidate or abstained; never an approved HLM mapping
    reason: str | None
    source_locator: str | None
    start: int | None
    end: int | None
    exact_text_sha256: str | None
    normalized_text_sha256: str | None
    group_id: str | None
    split: str | None
    language: str | None


@dataclass(frozen=True)
class Transformation:
    source_id: str
    source_revision: str
    source_sha256: str
    rights_manifest_sha256: str
    m3_descriptor_version: str
    m3_descriptor_sha256: str
    transform_version: str
    normalization_version: str
    split_version: str
    outcomes: tuple[SpanOutcome, ...]
    output_sha256: str


HELDOUT_TRANSFORM_VERSION = "v0.5-m8-heldout-json-records-v1"


@dataclass(frozen=True)
class HeldoutRecord:
    record_id: str
    group_id: str
    split: str
    language: str
    role: str
    source_locator: str
    start: int
    end: int
    exact_text_sha256: str
    normalized_text_sha256: str


@dataclass(frozen=True)
class HeldoutTransformation:
    source_id: str
    source_revision: str
    source_sha256: str
    rights_manifest_sha256: str
    descriptor_sha256: str
    expectations_sha256: str
    transform_version: str
    normalization_version: str
    records: tuple[HeldoutRecord, ...]
    output_sha256: str


def _heldout_output_sha256(transformation: HeldoutTransformation) -> str:
    envelope = {
        "source_id": transformation.source_id,
        "source_revision": transformation.source_revision,
        "source_sha256": transformation.source_sha256,
        "rights_manifest_sha256": transformation.rights_manifest_sha256,
        "descriptor_sha256": transformation.descriptor_sha256,
        "expectations_sha256": transformation.expectations_sha256,
        "transform_version": transformation.transform_version,
        "normalization_version": transformation.normalization_version,
        "records": [asdict(record) for record in transformation.records],
    }
    return sha256(json.dumps(envelope, ensure_ascii=False, sort_keys=True,
                             separators=(",", ":")).encode("utf-8")).hexdigest()


def transform_heldout_records(
    source_path: Path, *, fixture_dir: Path, withdrawal_registry: Path,
    evaluated_at: datetime,
) -> HeldoutTransformation:
    """Transform only E75 JSON records after E72 read and transform grants."""
    _lock, descriptor, expectations, rights_bytes = _fixed_heldout_metadata(fixture_dir)
    binding = DescriptorBinding(
        descriptor["descriptor_version"], HELDOUT_DESCRIPTOR_SHA256,
        descriptor["source_id"], descriptor["source_revision"],
    )
    for operation in ("read", "transform"):
        decision = authorize_current(
            rights_bytes, registry=withdrawal_registry,
            expected_manifest_sha256=HELDOUT_RIGHTS_SHA256,
            expected_descriptor=binding, operation=operation,
            evaluated_at=evaluated_at,
        )
        if not decision.allowed:
            raise SourceNotAuthorized(f"{operation}:{decision.reason}")
    source_bytes = source_path.read_bytes()
    if sha256(source_bytes).hexdigest() != HELDOUT_SOURCE_SHA256:
        raise SourceNotAuthorized("source_digest_mismatch")
    if unicodedata.unidata_version != "16.0.0":
        raise SourceNotAuthorized("normalization_version_unavailable")
    try:
        source = json.loads(source_bytes)
    except (UnicodeDecodeError, ValueError) as exc:
        raise SourceNotAuthorized("invalid_source_json") from exc
    if not isinstance(source, dict) or (
        source.get("source_id"), source.get("source_revision"),
        source.get("release_id")) != (
            binding.source_id, binding.source_revision,
            "invented:v05-heldout-bilingual-001"):
        raise SourceNotAuthorized("source_identity_mismatch")
    source_records, expected_cases = source.get("records"), expectations.get("cases")
    if (not isinstance(source_records, list) or not isinstance(expected_cases, list)
            or len(source_records) != len(expected_cases) or len(expected_cases) != 12):
        raise SourceNotAuthorized("case_count_mismatch")
    by_id = {record.get("record_id"): record for record in source_records if isinstance(record, dict)}
    if len(by_id) != len(source_records):
        raise SourceNotAuthorized("duplicate_source_record")
    group_languages = {item["group_id"]: item["language"] for item in descriptor["groups"]}
    records: list[HeldoutRecord] = []
    for expected in expected_cases:
        if not isinstance(expected, dict) or expected.get("record_id") not in by_id:
            raise SourceNotAuthorized("expected_record_missing")
        record = by_id[expected["record_id"]]
        text = record.get("text")
        if not isinstance(text, str) or not text:
            raise SourceNotAuthorized("invalid_source_text")
        locator = f"{binding.source_id}@{binding.source_revision}#record={expected['record_id']}"
        exact_hash = sha256(text.encode("utf-8")).hexdigest()
        if (expected.get("source_locator") != locator
                or expected.get("exact_text_sha256") != exact_hash
                or any(record.get(key) != expected.get(key) for key in (
                    "record_id", "group_id", "language", "role"))
                or group_languages.get(record["group_id"]) != record["language"]):
            raise SourceNotAuthorized("record_lineage_mismatch")
        records.append(HeldoutRecord(
            expected["record_id"], record["group_id"], "held_out",
            record["language"], record["role"], locator, 0, len(text),
            exact_hash, sha256(unicodedata.normalize("NFC", text).encode("utf-8")).hexdigest(),
        ))
    if len({record.record_id for record in records}) != len(records):
        raise SourceNotAuthorized("duplicate_expected_record")
    initial = HeldoutTransformation(
        binding.source_id, binding.source_revision, HELDOUT_SOURCE_SHA256,
        HELDOUT_RIGHTS_SHA256, HELDOUT_DESCRIPTOR_SHA256,
        HELDOUT_EXPECTATIONS_SHA256, HELDOUT_TRANSFORM_VERSION,
        NORMALIZATION_VERSION, tuple(records), "",
    )
    final_gate = authorize_current(
        rights_bytes, registry=withdrawal_registry,
        expected_manifest_sha256=HELDOUT_RIGHTS_SHA256,
        expected_descriptor=binding, operation="transform",
        evaluated_at=evaluated_at,
    )
    if not final_gate.allowed:
        raise SourceNotAuthorized(f"transform:{final_gate.reason}")
    return replace(initial, output_sha256=_heldout_output_sha256(initial))


def transform_synthetic_source(
    source_path: Path, *, rights_manifest_bytes: bytes, rights_manifest_sha256: str,
    withdrawal_registry: Path, descriptor: DescriptorBinding,
    expected_source_sha256: str, evaluated_at: datetime,
    candidates: tuple[CandidateSpan, ...],
) -> Transformation:
    """Authorize read and transform before opening exact synthetic source bytes.

    The caller must pin E71's accepted descriptor and the exact E72 manifest.
    The checksum of the source bytes is checked immediately after reading,
    before any candidate is transformed. No output is written to disk.
    """
    if rights_manifest_sha256 != E72_RIGHTS_SHA256 or descriptor != E71_DESCRIPTOR:
        raise SourceNotAuthorized("unapproved_release_binding")
    if expected_source_sha256 != E73_SOURCE_SHA256:
        raise SourceNotAuthorized("unapproved_source_digest")
    if unicodedata.unidata_version != "16.0.0":
        raise SourceNotAuthorized("normalization_version_unavailable")
    for operation in ("read", "transform"):
        decision = authorize_current(
            rights_manifest_bytes, registry=withdrawal_registry,
            expected_manifest_sha256=rights_manifest_sha256,
            expected_descriptor=descriptor, operation=operation,
            evaluated_at=evaluated_at,
        )
        if not decision.allowed:
            raise SourceNotAuthorized(f"{operation}:{decision.reason}")
    source_bytes = source_path.read_bytes()
    source_sha = sha256(source_bytes).hexdigest()
    if source_sha != expected_source_sha256:
        raise SourceNotAuthorized("source_digest_mismatch")
    try:
        source = source_bytes.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise SourceNotAuthorized("source_encoding_invalid") from exc

    counts: dict[str, int] = {}
    for candidate in candidates:
        counts[candidate.candidate_id] = counts.get(candidate.candidate_id, 0) + 1
    outcomes: list[SpanOutcome] = []
    for candidate in candidates:
        reason: str | None = None
        exact_hash: str | None = None
        normalized_hash: str | None = None
        if (not isinstance(candidate.candidate_id, str) or not candidate.candidate_id.strip()
                or not isinstance(candidate.source_locator, str) or not candidate.source_locator.strip()
                or not isinstance(candidate.language, str) or not candidate.language.strip()):
            reason = "candidate_metadata_invalid"
        elif counts[candidate.candidate_id] != 1:
            reason = "ambiguous_candidate_tie"
        elif _APPROVED_SPLITS.get(candidate.group_id) != candidate.split:
            reason = "split_mismatch"
        elif _APPROVED_LANGUAGES.get(candidate.group_id) != candidate.language:
            reason = "language_mismatch"
        elif (type(candidate.start) is not int or type(candidate.end) is not int
              or not 0 <= candidate.start < candidate.end <= len(source)):
            reason = "offset_mismatch"
        elif candidate.source_locator != (
            f"{descriptor.source_id}@{descriptor.source_revision}"
            f"#chars={candidate.start}:{candidate.end}"
        ):
            reason = "locator_mismatch"
        else:
            exact = source[candidate.start:candidate.end]
            exact_hash = sha256(exact.encode("utf-8")).hexdigest()
            if exact_hash != candidate.exact_text_sha256:
                reason = "source_digest_mismatch"
            else:
                normalized = unicodedata.normalize("NFC", exact)
                normalized_hash = sha256(normalized.encode("utf-8")).hexdigest()
        outcomes.append(SpanOutcome(
            candidate_id=candidate.candidate_id,
            decision="candidate" if reason is None else "abstained",
            reason=reason,
            source_locator=candidate.source_locator if reason is None else None,
            start=candidate.start if reason is None else None,
            end=candidate.end if reason is None else None,
            exact_text_sha256=exact_hash if reason is None else None,
            normalized_text_sha256=normalized_hash if reason is None else None,
            group_id=candidate.group_id if reason is None else None,
            split=candidate.split if reason is None else None,
            language=candidate.language if reason is None else None,
        ))

    envelope = {
        "source_id": descriptor.source_id,
        "source_revision": descriptor.source_revision,
        "source_sha256": source_sha,
        "rights_manifest_sha256": rights_manifest_sha256,
        "m3_descriptor_version": descriptor.version,
        "m3_descriptor_sha256": descriptor.sha256,
        "transform_version": TRANSFORM_VERSION,
        "normalization_version": NORMALIZATION_VERSION,
        "split_version": SPLIT_VERSION,
        "outcomes": [asdict(outcome) for outcome in outcomes],
    }
    output_sha = sha256(json.dumps(
        envelope, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
    ).encode("utf-8")).hexdigest()
    return Transformation(
        descriptor.source_id, descriptor.source_revision, source_sha,
        rights_manifest_sha256, descriptor.version, descriptor.sha256,
        TRANSFORM_VERSION, NORMALIZATION_VERSION, SPLIT_VERSION, tuple(outcomes), output_sha,
    )
