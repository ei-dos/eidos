"""Deterministic schema and freshness decisions for frozen batch releases."""

from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import datetime, timedelta, timezone
from hashlib import sha256
import json
from typing import Any

QUALITY_POLICY_VERSION = "eidos-batch-quality-v1"
FRESHNESS_POLICY_VERSION = "eidos-batch-freshness-v1"
FRESHNESS_MAX_AGE = timedelta(days=7)

_BASE_TOP_LEVEL_FIELDS = {"batch_contract", "batch_id", "schema_version", "records"}
_RECORD_FIELDS = {"record_id", "category", "value"}


class QualityValidationError(ValueError):
    """A batch payload does not conform to the frozen publication contract."""


@dataclass(frozen=True)
class QualityReport:
    quality_policy_version: str
    freshness_policy_version: str
    freshness_max_age_seconds: int
    quality_decision: str
    quality_decision_id: str
    release_id: str
    release_sha256: str
    source_schema_version: str | None
    artifact_schema_version: str | None
    artifact_sha256: str
    manifest_frozen_at: str | None
    freshness_reference: str | None
    freshness_reference_kind: str
    freshness_age_seconds: int | None
    source_row_count: int | None
    artifact_row_count: int | None
    reason_codes: tuple[str, ...]

    def as_dict(self) -> dict[str, Any]:
        value = asdict(self)
        value["reason_codes"] = list(self.reason_codes)
        return value


def validate_batch_document(payload: bytes) -> dict[str, Any]:
    """Parse a versioned batch schema and reject null/unknown fields."""
    try:
        document = json.loads(payload.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise QualityValidationError("batch payload must be UTF-8 JSON") from exc
    if not isinstance(document, dict):
        raise QualityValidationError("batch payload must be a JSON object")
    version = document.get("schema_version")
    expected_fields = (
        _BASE_TOP_LEVEL_FIELDS if version == "batch-record-v1"
        else _BASE_TOP_LEVEL_FIELDS | {"transform_revision"} if version == "batch-record-v2"
        else None
    )
    if expected_fields is None or set(document) != expected_fields:
        raise QualityValidationError("batch payload fields do not match a supported schema version")
    if document.get("batch_contract") != "eidos-batch-v1":
        raise QualityValidationError("unsupported batch contract")
    if version == "batch-record-v2" and (
        not isinstance(document.get("transform_revision"), str)
        or not document["transform_revision"].strip()
    ):
        raise QualityValidationError("batch-record-v2 requires a non-empty transform_revision")
    if not isinstance(document.get("batch_id"), str) or not document["batch_id"].strip():
        raise QualityValidationError("batch_id must be a non-empty string")
    records = document.get("records")
    if not isinstance(records, list) or not records:
        raise QualityValidationError("records must be a non-empty array")
    identifiers: list[str] = []
    for record in records:
        if not isinstance(record, dict) or set(record) != _RECORD_FIELDS:
            raise QualityValidationError("record fields do not match batch-record-v1")
        if any(not isinstance(record.get(field), str) or not record[field].strip()
               for field in _RECORD_FIELDS):
            raise QualityValidationError("record fields must be non-empty strings")
        identifiers.append(record["record_id"])
    if len(set(identifiers)) != len(identifiers):
        raise QualityValidationError("record IDs must be unique")
    return document


def normalize_utc(value: datetime) -> datetime:
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("freshness references must include a timezone")
    return value.astimezone(timezone.utc)


def _parse_frozen_at(value: str) -> datetime:
    if not isinstance(value, str) or not value.strip():
        raise ValueError("manifest frozen_at is missing")
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise ValueError("manifest frozen_at is not ISO-8601") from exc
    return normalize_utc(parsed)


def _stamp(value: datetime | None) -> str | None:
    if value is None:
        return None
    return normalize_utc(value).isoformat().replace("+00:00", "Z")


def resolve_freshness_reference(
    *, data_interval_end: datetime | None, logical_date: datetime | None
) -> tuple[datetime, str]:
    """Prefer Airflow's immutable interval end; fall back to manual logical date."""
    reference = data_interval_end if data_interval_end is not None else logical_date
    if reference is None:
        raise ValueError("DagRun has neither data_interval_end nor logical_date")
    return normalize_utc(reference), "data_interval_end" if data_interval_end is not None else "logical_date"


def evaluate_batch_quality(
    *,
    source_payload: bytes,
    artifact_payload: bytes,
    manifest: Any,
    freshness_reference: datetime,
    freshness_reference_kind: str,
) -> QualityReport:
    """Return the same decision/version for identical frozen bytes and run context."""
    reasons: list[str] = []
    source_document: dict[str, Any] | None = None
    artifact_document: dict[str, Any] | None = None
    source_rows: int | None = None
    artifact_rows: int | None = None
    frozen_at: datetime | None = None
    reference: datetime | None = None
    age_seconds: int | None = None
    try:
        source_document = validate_batch_document(source_payload)
        source_rows = len(source_document["records"])
    except QualityValidationError:
        reasons.append("source_schema_invalid")
    try:
        artifact_document = validate_batch_document(artifact_payload)
        artifact_rows = len(artifact_document["records"])
    except QualityValidationError:
        reasons.append("artifact_schema_invalid")
    if sha256(source_payload).hexdigest() != manifest.payload_sha256:
        reasons.append("source_checksum_mismatch")
    if len(source_payload) != manifest.payload_size:
        reasons.append("source_size_mismatch")
    if source_document is not None and artifact_document is not None:
        if any(source_document[field] != artifact_document[field]
               for field in ("batch_contract", "batch_id")):
            reasons.append("batch_identity_mismatch")
        if (source_document["schema_version"], artifact_document["schema_version"]) not in {
            ("batch-record-v1", "batch-record-v1"),
            ("batch-record-v1", "batch-record-v2"),
            ("batch-record-v2", "batch-record-v2"),
        }:
            reasons.append("schema_transition_unsupported")
        if source_rows != artifact_rows:
            reasons.append("row_count_mismatch")
        source_ids = [row["record_id"] for row in source_document["records"]]
        artifact_ids = [row["record_id"] for row in artifact_document["records"]]
        if source_ids != artifact_ids:
            reasons.append("record_identity_mismatch")
    try:
        frozen_at = _parse_frozen_at(manifest.frozen_at)
    except (TypeError, ValueError):
        reasons.append("manifest_frozen_at_invalid")
    try:
        reference = normalize_utc(freshness_reference)
    except (TypeError, ValueError):
        reasons.append("freshness_reference_invalid")
    if freshness_reference_kind not in ("data_interval_end", "logical_date"):
        reasons.append("freshness_reference_kind_invalid")
    if frozen_at is not None and reference is not None:
        delta = reference - frozen_at
        age_seconds = int(delta.total_seconds())
        if delta.total_seconds() < 0:
            reasons.append("future_frozen_release")
        elif delta > FRESHNESS_MAX_AGE:
            reasons.append("stale_release")
    artifact_digest = sha256(artifact_payload).hexdigest()
    reasons = sorted(set(reasons))
    identity = {
        "quality_policy_version": QUALITY_POLICY_VERSION,
        "freshness_policy_version": FRESHNESS_POLICY_VERSION,
        "freshness_max_age_seconds": int(FRESHNESS_MAX_AGE.total_seconds()),
        "quality_decision": "fail" if reasons else "pass",
        "release_id": manifest.release_id,
        "release_sha256": manifest.payload_sha256,
        "source_schema_version": source_document.get("schema_version") if source_document else None,
        "artifact_schema_version": artifact_document.get("schema_version") if artifact_document else None,
        "artifact_sha256": artifact_digest,
        "manifest_frozen_at": _stamp(frozen_at),
        "freshness_reference": _stamp(reference),
        "freshness_reference_kind": freshness_reference_kind,
        "freshness_age_seconds": age_seconds,
        "source_row_count": source_rows,
        "artifact_row_count": artifact_rows,
        "reason_codes": reasons,
    }
    decision_id = sha256(
        json.dumps(identity, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()
    return QualityReport(
        **{**identity, "reason_codes": tuple(reasons)},
        quality_decision_id=decision_id,
    )


def quality_decision_id(report: dict[str, Any]) -> str:
    """Recompute the immutable decision ID before a report can authorize publish."""
    identity = {key: value for key, value in report.items() if key != "quality_decision_id"}
    return sha256(
        json.dumps(identity, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()
