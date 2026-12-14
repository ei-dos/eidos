"""Rights-gated local aggregation for the frozen synthetic M2 profile.

This module reads one local source payload only after the M4 metadata decision
and exact M2 binding pass. It creates aggregate-only Parquet and a restricted
lineage sidecar; it does not import or depend on Spark.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from datetime import datetime, timezone
from hashlib import sha256
import json
import math
import os
from pathlib import Path
import re
import stat
import tempfile
from typing import Any

from .rights import (
    RIGHTS_MANIFEST_VERSION,
    OperationDecision,
    SourceIdentity,
    evaluate_rights,
)

M2_CONTRACT_VERSION = "eidos-v0.4-m2-metrics-v1"
M2_PROFILE_ID = "synthetic-observation-profile-v1"
M2_PROFILE_VERSION = "v1"
M2_PROFILE_SHA256 = "ff5f8b03d184fb9cc770e84b8b3f35e9184028dd1e2520103b33ca7f8ce3bf8b"
M2_PROFILE_V2_ID = "synthetic-observation-profile-v2"
M2_PROFILE_V2_VERSION = "v2"
M2_PROFILE_V2_SHA256 = "1d815221969864c5f315e8778711c7c7be7dc734072111cea3c8b9df3de9fb97"
M6_FRESHNESS_SIDECAR_SHA256 = "05b63b70aa8b874ede3bd8ee9e4be5a9a3a3b637ecc0431d36ad93673ca1b8c5"
DUCKDB_REQUIRED_VERSION = "2.0.0"
K_MIN = 5
QUALITY_CONTRACT_VERSION = "eidos-v0.4-m6-quality-v1"

_SOURCE_ID = re.compile(r"^invented-unit-[0-9]{3}$")
_PROFILE_FIELDS = frozenset({
    "contract_version", "profile_id", "profile_version", "analysis_unit_kind",
    "analysis_unit_id_field", "eligibility_field", "event_time_field", "period",
    "dimension", "contract_rules", "rights_binding",
})
_PROFILE_BINDING_FIELDS = frozenset({
    "rights_manifest_version", "rights_manifest_sha256", "source_id",
    "source_revision", "source_sha256", "terms_id", "terms_version",
})
_OUTPUT_COLUMNS = (
    "metric_id", "period_start_utc", "period_end_utc", "dimension_id",
    "value", "value_state", "numerator", "denominator",
)
_STATUSES = ("known", "unknown", "not_applicable", "missing_field", "empty_value")
_PROJECT_ROOT = Path(__file__).resolve().parents[3]
_FIXTURE_DIR = _PROJECT_ROOT / "tests" / "analytics" / "fixtures"
_M6_FRESHNESS_SIDECAR = _FIXTURE_DIR / "synthetic_observation_m6_freshness_v1.json"
_APPROVED_INPUTS = {
    M2_PROFILE_ID: {
        "payload": _FIXTURE_DIR / "synthetic_observation_release.json",
        "rights": _FIXTURE_DIR / "synthetic_observation_rights.json",
        "profile": _FIXTURE_DIR / "synthetic_observation_profile.json",
        "profile_sha256": M2_PROFILE_SHA256,
        "profile_version": M2_PROFILE_VERSION,
    },
    M2_PROFILE_V2_ID: {
        "payload": _FIXTURE_DIR / "synthetic_observation_release_v2.json",
        "rights": _FIXTURE_DIR / "synthetic_observation_rights_v2.json",
        "profile": _FIXTURE_DIR / "synthetic_observation_profile_v2.json",
        "profile_sha256": M2_PROFILE_V2_SHA256,
        "profile_version": M2_PROFILE_V2_VERSION,
    },
}


class AnalyticsGateError(ValueError):
    """Metadata, rights, or profile checks denied an analytics operation."""


class AnalyticsInputError(ValueError):
    """The authorized invented-ID fixture violated its declared M2 profile."""


class AnalyticsParityError(RuntimeError):
    """Independent DuckDB reference statistics disagreed with M2 calculations."""


class AnalyticsQualityFailure(AnalyticsInputError):
    """Deterministic M6 prepublication check failed for one synthetic run."""

    def __init__(self, reason_code: str, report: dict[str, Any]):
        super().__init__(reason_code)
        self.reason_code = reason_code
        self.report = report


@dataclass(frozen=True)
class AggregateResult:
    artifact_path: Path
    lineage_path: Path
    artifact_sha256: str
    lineage_sha256: str
    profile_sha256: str
    duckdb_version: str


@dataclass(frozen=True)
class _PreparedAggregate:
    rows: list[dict[str, Any]]
    profile: dict[str, Any]
    profile_bytes: bytes
    rights_bytes: bytes
    duckdb_version: str
    source_row_count: int
    statistics: dict[str, Any]
    freshness_record: dict[str, Any]
    freshness_record: dict[str, Any]


@dataclass(frozen=True)
class _Unit:
    unit_id: str
    category_status: str
    dimension_id: str | None
    disposition: str


def assert_approved_payload_path(payload_path: Path) -> None:
    """Restrict processing to one of the two PM-approved invented-ID releases."""
    for item in _APPROVED_INPUTS.values():
        if _lexical_absolute(payload_path) == _lexical_absolute(item["payload"]):
            _assert_regular_fixture_file(payload_path, item["payload"], "payload")
            return
    raise AnalyticsGateError("only an approved invented-ID synthetic release is readable")


def _lexical_absolute(path: Path) -> Path:
    """Normalize path syntax without following symlinks."""
    return Path(os.path.abspath(path))


def _assert_regular_fixture_file(path: Path, expected: Path, label: str) -> None:
    candidate = _lexical_absolute(path)
    if candidate != _lexical_absolute(expected):
        raise AnalyticsGateError(f"{label} path is not an approved fixture path")
    cursor = candidate
    while True:
        if cursor.is_symlink():
            raise AnalyticsGateError(f"{label} fixture path contains a symlink")
        if cursor == _PROJECT_ROOT:
            break
        parent = cursor.parent
        if parent == cursor:
            raise AnalyticsGateError(f"{label} fixture path escaped the project root")
        cursor = parent
    try:
        mode = candidate.lstat().st_mode
    except OSError as exc:
        raise AnalyticsGateError(f"{label} fixture path is unavailable") from exc
    if not stat.S_ISREG(mode):
        raise AnalyticsGateError(f"{label} fixture path must be a regular file")


def assert_approved_source_paths(
    payload_path: Path,
    rights_manifest_path: Path,
    profile_path: Path,
) -> str:
    """Require an exact approved source/rights/profile path triplet."""
    for profile_id, item in _APPROVED_INPUTS.items():
        if (_lexical_absolute(payload_path) == _lexical_absolute(item["payload"])
                and _lexical_absolute(rights_manifest_path) == _lexical_absolute(item["rights"])
                and _lexical_absolute(profile_path) == _lexical_absolute(item["profile"])):
            _assert_regular_fixture_file(payload_path, item["payload"], "payload")
            _assert_regular_fixture_file(rights_manifest_path, item["rights"], "rights manifest")
            _assert_regular_fixture_file(profile_path, item["profile"], "M2 profile")
            return profile_id
    raise AnalyticsGateError("source, rights, and M2 profile paths are not an approved fixture triplet")


def _strict_json_object(data: bytes, name: str) -> dict[str, Any]:
    def unique_pairs(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        result: dict[str, Any] = {}
        for key, value in pairs:
            if key in result:
                raise AnalyticsGateError(f"{name} has duplicate fields")
            result[key] = value
        return result

    try:
        value = json.loads(data.decode("utf-8"), object_pairs_hook=unique_pairs)
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise AnalyticsGateError(f"{name} is not valid UTF-8 JSON metadata") from exc
    if not isinstance(value, dict):
        raise AnalyticsGateError(f"{name} must be a JSON object")
    return value


def _load_profile(
    profile_bytes: bytes,
    *,
    expected_profile_id: str | None = None,
) -> dict[str, Any]:
    profile_sha256 = sha256(profile_bytes).hexdigest()
    approved_profile_id = next(
        (profile_id for profile_id, item in _APPROVED_INPUTS.items()
         if profile_sha256 == item["profile_sha256"]),
        None,
    )
    if (approved_profile_id is None
            or (expected_profile_id is not None and expected_profile_id != approved_profile_id)):
        raise AnalyticsGateError("M2 profile bytes do not match an approved source profile")
    profile = _strict_json_object(profile_bytes, "M2 profile")
    if set(profile) != _PROFILE_FIELDS:
        raise AnalyticsGateError("M2 profile fields do not match the accepted schema")
    if (profile.get("contract_version") != M2_CONTRACT_VERSION
            or profile.get("profile_id") != approved_profile_id
            or profile.get("profile_version") != _APPROVED_INPUTS[approved_profile_id]["profile_version"]
            or profile.get("analysis_unit_kind") != "synthetic_observation"):
        raise AnalyticsGateError("M2 contract or synthetic profile version is unsupported")
    binding = profile.get("rights_binding")
    if not isinstance(binding, dict) or set(binding) != _PROFILE_BINDING_FIELDS:
        raise AnalyticsGateError("M2 profile rights binding is incomplete")
    if (profile.get("period", {}).get("timezone") != "UTC"
            or profile.get("period", {}).get("closure") != "[start,end)"
            or profile.get("dimension", {}).get("field") != "fixture_category"
            or profile.get("contract_rules", {}).get("k_min") != K_MIN):
        raise AnalyticsGateError("M2 profile aggregation rules are unsupported")
    return profile


def _source_from_binding(binding: dict[str, Any]) -> SourceIdentity:
    return SourceIdentity(
        source_id=binding["source_id"],
        revision=binding["source_revision"],
        sha256=binding["source_sha256"],
    )


def _assert_binding(profile: dict[str, Any], decision: OperationDecision) -> None:
    binding = profile["rights_binding"]
    if (decision.manifest_version != binding["rights_manifest_version"]
            or decision.manifest_sha256 != binding["rights_manifest_sha256"]
            or decision.source != _source_from_binding(binding)):
        raise AnalyticsGateError("M4 decision does not match the exact M2 rights binding")


def _authorize(
    manifest_bytes: bytes,
    profile: dict[str, Any],
    evaluated_at: datetime,
):
    binding = profile["rights_binding"]
    if (binding["rights_manifest_version"] != RIGHTS_MANIFEST_VERSION
            or sha256(manifest_bytes).hexdigest() != binding["rights_manifest_sha256"]):
        raise AnalyticsGateError("M4 manifest changed from the accepted M2 binding")
    result = evaluate_rights(
        manifest_bytes,
        expected_source=_source_from_binding(binding),
        evaluated_at=evaluated_at,
        expected_manifest_sha256=binding["rights_manifest_sha256"],
    )
    _assert_binding(profile, result.read_transform)
    _assert_binding(profile, result.local_publication)
    return result


def _period(profile: dict[str, Any]) -> tuple[datetime, datetime]:
    metadata = profile["period"]
    try:
        start = datetime.fromisoformat(metadata["start"].replace("Z", "+00:00"))
        end = datetime.fromisoformat(metadata["end"].replace("Z", "+00:00"))
    except (AttributeError, TypeError, ValueError) as exc:
        raise AnalyticsGateError("M2 period bounds are invalid") from exc
    if (start.tzinfo is None or start.utcoffset() is None
            or end.tzinfo is None or end.utcoffset() is None
            or start.astimezone(timezone.utc) >= end.astimezone(timezone.utc)):
        raise AnalyticsGateError("M2 period must be an ordered UTC half-open interval")
    return start.astimezone(timezone.utc), end.astimezone(timezone.utc)


def _load_freshness_record(
    *,
    source: SourceIdentity,
    rights_bytes: bytes,
    profile_bytes: bytes,
) -> dict[str, Any]:
    """Load the separately frozen M6 contract bound to this exact M2/M4 tuple."""
    sidecar_path = _M6_FRESHNESS_SIDECAR
    candidate = _lexical_absolute(sidecar_path)
    if candidate.is_symlink() or not stat.S_ISREG(candidate.lstat().st_mode):
        raise AnalyticsGateError("M6 freshness sidecar must be a regular file")
    sidecar_bytes = candidate.read_bytes()
    if sha256(sidecar_bytes).hexdigest() != M6_FRESHNESS_SIDECAR_SHA256:
        raise AnalyticsGateError("M6 freshness sidecar checksum is not approved")
    sidecar = _strict_json_object(sidecar_bytes, "M6 freshness sidecar")
    if (set(sidecar) != {"contract_version", "future_frozen_policy", "max_age_seconds", "sources", "sidecar_version"}
            or sidecar.get("contract_version") != "eidos-v0.4-m6-freshness-v1"
            or sidecar.get("sidecar_version") != "eidos-m6-freshness-sidecar-v1"
            or sidecar.get("future_frozen_policy") != "fail"
            or type(sidecar.get("max_age_seconds")) is not int
            or sidecar["max_age_seconds"] != 31_536_000
            or not isinstance(sidecar.get("sources"), list)
            or len(sidecar["sources"]) != 2):
        raise AnalyticsGateError("M6 freshness sidecar schema is unsupported")
    binding = {
        "source_id": source.source_id,
        "source_revision": source.revision,
        "source_sha256": source.sha256,
        "rights_manifest_sha256": sha256(rights_bytes).hexdigest(),
        "m2_profile_sha256": sha256(profile_bytes).hexdigest(),
    }
    matches = [entry for entry in sidecar["sources"]
               if isinstance(entry, dict) and entry.get("source_id") == source.source_id]
    if len(matches) != 1:
        raise AnalyticsGateError("M6 freshness sidecar has no unique source binding")
    record = matches[0]
    if set(record) != set(binding) | {"frozen_at"} or any(record.get(key) != value for key, value in binding.items()):
        raise AnalyticsGateError("M6 freshness sidecar does not match exact M2/M4 source hashes")
    try:
        frozen_at = datetime.fromisoformat(record["frozen_at"].replace("Z", "+00:00"))
    except (AttributeError, TypeError, ValueError) as exc:
        raise AnalyticsGateError("M6 frozen_at is invalid") from exc
    if frozen_at.tzinfo is None or frozen_at.utcoffset() is None:
        raise AnalyticsGateError("M6 frozen_at must include a timezone")
    return {**record, "frozen_at_utc": frozen_at.astimezone(timezone.utc),
            "max_age_seconds": sidecar["max_age_seconds"]}


def _resolve_freshness_reference(
    *,
    data_interval_end: datetime | None,
    logical_date: datetime | None,
) -> tuple[datetime, str]:
    """Use the immutable Airflow interval end or schedule=None logical date."""
    value = data_interval_end if data_interval_end is not None else logical_date
    kind = "data_interval_end" if data_interval_end is not None else "logical_date"
    if value is None:
        raise AnalyticsQualityFailure("freshness_reference_missing", {
            "quality_contract_version": QUALITY_CONTRACT_VERSION,
            "passed": False,
            "reason_code": "freshness_reference_missing",
        })
    try:
        parsed = value if isinstance(value, datetime) else datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError as exc:
        raise AnalyticsQualityFailure("freshness_reference_invalid", {
            "quality_contract_version": QUALITY_CONTRACT_VERSION,
            "passed": False,
            "reason_code": "freshness_reference_invalid",
        }) from exc
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise AnalyticsQualityFailure("freshness_reference_invalid", {
            "quality_contract_version": QUALITY_CONTRACT_VERSION,
            "passed": False,
            "reason_code": "freshness_reference_invalid",
        })
    return parsed.astimezone(timezone.utc), kind


def _quality_report(
    prepared: _PreparedAggregate,
    *,
    freshness_reference: datetime,
    freshness_reference_kind: str,
) -> dict[str, Any]:
    """Run deterministic schema, relationship, M2, and freshness checks."""
    frozen_at = prepared.freshness_record["frozen_at_utc"]
    reference = freshness_reference.astimezone(timezone.utc)
    max_age = prepared.freshness_record["max_age_seconds"]
    if reference < frozen_at:
        reason = "release_frozen_after_run_reference"
    elif (reference - frozen_at).total_seconds() > max_age:
        reason = "release_stale_at_run_reference"
    else:
        reason = None
    if reason:
        raise AnalyticsQualityFailure(reason, {
            "quality_contract_version": QUALITY_CONTRACT_VERSION,
            "passed": False,
            "reason_code": reason,
            "source_sha256": prepared.freshness_record["source_sha256"],
            "rights_manifest_sha256": prepared.freshness_record["rights_manifest_sha256"],
            "m2_profile_sha256": prepared.freshness_record["m2_profile_sha256"],
            "freshness_sidecar_sha256": M6_FRESHNESS_SIDECAR_SHA256,
            "frozen_at": frozen_at.isoformat().replace("+00:00", "Z"),
            "freshness_reference": reference.isoformat().replace("+00:00", "Z"),
            "freshness_reference_kind": freshness_reference_kind,
            "max_age_seconds": max_age,
        })

    # Regenerate expected M2 rows from the independent Python and DuckDB
    # statistics. Exact equality covers schema, null states, keys, N/K
    # denominators, suppression, and deterministic aggregate reproduction.
    expected_rows = _aggregate_rows(prepared.statistics, prepared.profile)
    if prepared.rows != expected_rows:
        raise AnalyticsQualityFailure("aggregate_regeneration_mismatch", {
            "quality_contract_version": QUALITY_CONTRACT_VERSION,
            "passed": False,
            "reason_code": "aggregate_regeneration_mismatch",
        })
    stats = prepared.statistics
    if (type(stats.get("N")) is not int or type(stats.get("K")) is not int
            or stats["N"] < stats["K"] or stats["K"] != stats["status_counts"].get("known")
            or prepared.source_row_count < stats["N"] + stats["undated"]):
        raise AnalyticsQualityFailure("source_aggregate_relationship_invalid", {
            "quality_contract_version": QUALITY_CONTRACT_VERSION,
            "passed": False,
            "reason_code": "source_aggregate_relationship_invalid",
        })
    row_by_key = {(row["metric_id"], row["dimension_id"]): row for row in prepared.rows}
    coverage = row_by_key.get(("known_coverage_percent", "all"))
    if (coverage is None or (coverage["value"] is not None
            and (coverage["numerator"] != stats["K"] or coverage["denominator"] != stats["N"]))):
        raise AnalyticsQualityFailure("m2_denominator_relationship_invalid", {
            "quality_contract_version": QUALITY_CONTRACT_VERSION,
            "passed": False,
            "reason_code": "m2_denominator_relationship_invalid",
        })
    for row in prepared.rows:
        if row["metric_id"] == "category_share_percent" and row["value"] is not None:
            if row["denominator"] != stats["K"]:
                raise AnalyticsQualityFailure("m2_denominator_relationship_invalid", {
                    "quality_contract_version": QUALITY_CONTRACT_VERSION,
                    "passed": False,
                    "reason_code": "m2_denominator_relationship_invalid",
                })
    keys: set[tuple[str, str, str, str]] = set()
    for row in prepared.rows:
        if set(row) != set(_OUTPUT_COLUMNS):
            reason = "aggregate_schema_invalid"
            break
        if any(not isinstance(row[field], str) or not row[field].strip()
               for field in ("metric_id", "period_start_utc", "period_end_utc", "dimension_id")):
            reason = "aggregate_required_value_null"
            break
        key = (row["metric_id"], row["period_start_utc"], row["period_end_utc"], row["dimension_id"])
        if key in keys:
            reason = "aggregate_key_not_unique"
            break
        keys.add(key)
        if row["value_state"] not in {"observed", "observed_zero", "suppressed", "no_data"}:
            reason = "aggregate_value_state_invalid"
            break
        for column in ("value", "numerator", "denominator"):
            value = row[column]
            if value is not None and (type(value) not in (int, float) or not math.isfinite(value)):
                reason = "aggregate_numeric_type_invalid"
                break
        else:
            continue
        break
    else:
        reason = None
    if reason:
        raise AnalyticsQualityFailure(reason, {
            "quality_contract_version": QUALITY_CONTRACT_VERSION,
            "passed": False,
            "reason_code": reason,
        })
    return {
        "quality_contract_version": QUALITY_CONTRACT_VERSION,
        "passed": True,
        "source_row_count": prepared.source_row_count,
        "counted_unit_count": prepared.statistics["N"] + prepared.statistics["undated"],
        "aggregate_row_count": len(prepared.rows),
        "N": prepared.statistics["N"],
        "K": prepared.statistics["K"],
        "denominator_contract": "N=eligible_units;K=known_category_units",
        "freshness_reference": reference.isoformat().replace("+00:00", "Z"),
        "freshness_reference_kind": freshness_reference_kind,
        "frozen_at": frozen_at.isoformat().replace("+00:00", "Z"),
        "source_sha256": prepared.freshness_record["source_sha256"],
        "rights_manifest_sha256": prepared.freshness_record["rights_manifest_sha256"],
        "m2_profile_sha256": prepared.freshness_record["m2_profile_sha256"],
        "freshness_sidecar_sha256": M6_FRESHNESS_SIDECAR_SHA256,
        "max_age_seconds": max_age,
    }


def _input_quality_reason(error: AnalyticsInputError) -> str:
    """Map validation failures to bounded reason codes without storing messages."""
    message = str(error)
    if "duplicate analysis unit has conflicting values" in message:
        return "duplicate_analysis_unit_conflict"
    if "analysis unit ID" in message:
        return "analysis_unit_key_invalid"
    if "eligibility must" in message:
        return "eligibility_type_invalid"
    if "synthetic unit fields" in message or "records must be an array" in message:
        return "source_schema_invalid"
    if "source release does not match" in message:
        return "source_release_schema_invalid"
    return "source_schema_or_relationship_invalid"


def _quality_prepare(
    *, data_interval_end: datetime | None = None, logical_date: datetime | None = None,
    **kwargs: Any,
) -> tuple[_PreparedAggregate, dict[str, Any]]:
    """Prepare and verify an aggregate, mapping data failures to stable M6 codes."""
    reference, kind = _resolve_freshness_reference(
        data_interval_end=data_interval_end, logical_date=logical_date,
    )
    try:
        prepared = _prepare_aggregate(**kwargs)
    except AnalyticsInputError as exc:
        reason = _input_quality_reason(exc)
        raise AnalyticsQualityFailure(reason, {
            "quality_contract_version": QUALITY_CONTRACT_VERSION,
            "passed": False,
            "reason_code": reason,
        }) from exc
    except AnalyticsParityError as exc:
        raise AnalyticsQualityFailure("m2_regeneration_parity_mismatch", {
            "quality_contract_version": QUALITY_CONTRACT_VERSION,
            "passed": False,
            "reason_code": "m2_regeneration_parity_mismatch",
        }) from exc
    return prepared, _quality_report(
        prepared, freshness_reference=reference, freshness_reference_kind=kind
    )


def _write_quarantine(root: Path, *, run_id: str, report: dict[str, Any]) -> Path:
    """Atomically record a sanitized deterministic prepublication failure."""
    if not isinstance(run_id, str) or not run_id.strip():
        raise AnalyticsGateError("quarantine requires a nonempty immutable run ID")
    run_id_sha256 = sha256(run_id.encode("utf-8")).hexdigest()
    document = {
        "quarantine_version": "eidos-analytics-quarantine-v1",
        "run_id": run_id,
        "run_id_sha256": run_id_sha256,
        **report,
    }
    content = (json.dumps(document, sort_keys=True, separators=(",", ":"), allow_nan=False) + "\n").encode()
    destination = root / "quarantine" / f"{run_id_sha256}.json"
    destination.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(prefix=".eidos-quarantine-", dir=destination.parent, delete=False) as stream:
        staged = Path(stream.name)
        stream.write(content)
        stream.flush()
        os.fsync(stream.fileno())
    try:
        try:
            os.link(staged, destination)
        except FileExistsError:
            if destination.read_bytes() != content:
                raise AnalyticsGateError("quarantine record conflicts with existing run bytes")
        directory_fd = os.open(destination.parent, os.O_RDONLY)
        try:
            os.fsync(directory_fd)
        finally:
            os.close(directory_fd)
    finally:
        staged.unlink(missing_ok=True)
    return destination


def _category_status(record: dict[str, Any], profile: dict[str, Any]) -> tuple[str, str | None]:
    field = profile["dimension"]["field"]
    domain = {entry["value"]: entry["id"] for entry in profile["dimension"]["value_domain"]}
    if field not in record:
        return "missing_field", None
    value = record[field]
    if value is None or value == profile["dimension"]["not_applicable_value"]:
        return "not_applicable", None
    if isinstance(value, str) and not value.strip():
        return "empty_value", None
    if value == profile["dimension"]["unknown_value"]:
        return "unknown", None
    if isinstance(value, str) and value in domain:
        return "known", domain[value]
    return "unknown", None


def _normalize_units(records: Any, profile: dict[str, Any]) -> list[_Unit]:
    if not isinstance(records, list):
        raise AnalyticsInputError("synthetic release records must be an array")
    start, end = _period(profile)
    id_field = profile["analysis_unit_id_field"]
    eligible_field = profile["eligibility_field"]
    time_field = profile["event_time_field"]
    allowed_fields = {id_field, eligible_field, time_field, profile["dimension"]["field"]}
    seen: dict[str, str] = {}
    units: list[_Unit] = []

    for record in records:
        if not isinstance(record, dict) or set(record) - allowed_fields:
            raise AnalyticsInputError("synthetic unit fields do not match the M2 profile")
        unit_id = record.get(id_field)
        if not isinstance(unit_id, str) or not _SOURCE_ID.fullmatch(unit_id):
            raise AnalyticsInputError("analysis unit ID is not an invented fixture ID")
        if type(record.get(eligible_field)) is not bool:
            raise AnalyticsInputError("eligibility must be an explicit boolean")
        fingerprint = json.dumps(record, sort_keys=True, separators=(",", ":"))
        previous = seen.get(unit_id)
        if previous is not None:
            if previous != fingerprint:
                raise AnalyticsInputError("duplicate analysis unit has conflicting values")
            continue
        seen[unit_id] = fingerprint
        if not record[eligible_field]:
            continue

        raw_time = record.get(time_field)
        try:
            event_time = datetime.fromisoformat(raw_time.replace("Z", "+00:00"))
            if event_time.tzinfo is None or event_time.utcoffset() is None:
                raise ValueError("timezone is required")
            event_time = event_time.astimezone(timezone.utc)
        except (AttributeError, TypeError, ValueError):
            units.append(_Unit(unit_id, "undated", None, "undated"))
            continue
        if not start <= event_time < end:
            continue
        category_status, dimension_id = _category_status(record, profile)
        units.append(_Unit(unit_id, category_status, dimension_id, "timed"))
    return units


def _statistics(units: list[_Unit], profile: dict[str, Any]) -> dict[str, Any]:
    timed = [unit for unit in units if unit.disposition == "timed"]
    undated = [unit for unit in units if unit.disposition == "undated"]
    status_counts = Counter(unit.category_status for unit in timed)
    observed_category_counts = Counter(
        unit.dimension_id for unit in timed if unit.category_status == "known"
    )
    category_counts = {
        entry["id"]: observed_category_counts.get(entry["id"], 0)
        for entry in profile["dimension"]["value_domain"]
    }
    return {
        "N": len(timed),
        "K": status_counts.get("known", 0),
        "status_counts": {status: status_counts.get(status, 0) for status in _STATUSES},
        "category_counts": dict(category_counts),
        "undated": len(undated),
    }


def _duckdb_statistics(units: list[_Unit], profile: dict[str, Any]) -> tuple[dict[str, Any], str]:
    import duckdb

    if duckdb.__version__ != DUCKDB_REQUIRED_VERSION:
        raise AnalyticsGateError(f"DuckDB {DUCKDB_REQUIRED_VERSION} is required for this profile")
    with duckdb.connect(":memory:") as connection:
        connection.execute(
            "CREATE TABLE units (analysis_unit_id VARCHAR, disposition VARCHAR, "
            "category_status VARCHAR, dimension_id VARCHAR)"
        )
        connection.executemany(
            "INSERT INTO units VALUES (?, ?, ?, ?)",
            [(u.unit_id, u.disposition, u.category_status, u.dimension_id) for u in units],
        )
        n, k, undated = connection.execute(
            "SELECT count(DISTINCT analysis_unit_id) FILTER (WHERE disposition='timed'), "
            "count(DISTINCT analysis_unit_id) FILTER (WHERE disposition='timed' AND category_status='known'), "
            "count(DISTINCT analysis_unit_id) FILTER (WHERE disposition='undated') FROM units"
        ).fetchone()
        state_counts = dict(connection.execute(
            "SELECT category_status, count(DISTINCT analysis_unit_id) "
            "FROM units WHERE disposition='timed' GROUP BY category_status"
        ).fetchall())
        domain = profile["dimension"]["value_domain"]
        connection.execute("CREATE TEMP TABLE domain (dimension_id VARCHAR)")
        connection.executemany("INSERT INTO domain VALUES (?)", [(item["id"],) for item in domain])
        category_counts = dict(connection.execute(
            "SELECT domain.dimension_id, count(DISTINCT units.analysis_unit_id) "
            "FROM domain LEFT JOIN units ON units.dimension_id=domain.dimension_id "
            "AND units.disposition='timed' GROUP BY domain.dimension_id"
        ).fetchall())
    return ({
        "N": n,
        "K": k,
        "status_counts": {status: state_counts.get(status, 0) for status in _STATUSES},
        "category_counts": category_counts,
        "undated": undated,
    }, duckdb.__version__)


def _metric_row(
    metric_id: str,
    period: dict[str, Any],
    dimension_id: str,
    value: int | float | None,
    state: str,
    numerator: int | float | None = None,
    denominator: int | float | None = None,
) -> dict[str, Any]:
    return {
        "metric_id": metric_id,
        "period_start_utc": period["start"],
        "period_end_utc": period["end"],
        "dimension_id": dimension_id,
        "value": value,
        "value_state": state,
        "numerator": numerator,
        "denominator": denominator,
    }


def _suppress_small_children(counts: dict[str, int]) -> set[str]:
    suppressed = {key for key, value in counts.items() if 0 < value < K_MIN}
    if len(suppressed) == 1:
        candidates = [key for key in counts if key not in suppressed]
        if candidates:
            suppressed.add(min(candidates, key=lambda key: (counts[key], key)))
    return suppressed


def _aggregate_rows(stats: dict[str, Any], profile: dict[str, Any]) -> list[dict[str, Any]]:
    period = profile["period"]
    n, k = stats["N"], stats["K"]
    undated_row = None
    if stats["undated"]:
        undated_value = stats["undated"]
        undated_row = _metric_row(
            "undated_units", period, "undated",
            None if undated_value < K_MIN else undated_value,
            "suppressed" if undated_value < K_MIN else "observed",
        )
    if n == 0:
        rows = [
            _metric_row("N", period, "all", None, "no_data"),
            _metric_row("K", period, "all", None, "no_data"),
            _metric_row("known_coverage_percent", period, "all", None, "no_data"),
        ]
        if undated_row is not None:
            rows.append(undated_row)
        return rows

    domain = profile["dimension"]["value_domain"]
    category_ids = [item["id"] for item in domain]
    category_counts = {key: stats["category_counts"].get(key, 0) for key in category_ids}
    status_counts = stats["status_counts"]
    if n < K_MIN:
        rows = [
            _metric_row("N", period, "all", None, "suppressed"),
            _metric_row("K", period, "all", None, "suppressed"),
            _metric_row("known_coverage_percent", period, "all", None, "suppressed"),
        ]
        rows.extend(_metric_row("category_count", period, key, None, "suppressed") for key in category_ids)
        rows.extend(_metric_row("category_share_percent", period, key, None, "suppressed") for key in category_ids)
        rows.extend(_metric_row("category_status_count", period, key, None, "suppressed") for key in _STATUSES)
        if undated_row is not None:
            rows.append(undated_row)
        return rows

    hidden_statuses = _suppress_small_children(status_counts)
    n_hidden = len(hidden_statuses) == len(status_counts)
    hidden_categories = _suppress_small_children(category_counts)
    k_hidden = len(hidden_categories) == len(category_counts)

    rows = [_metric_row("N", period, "all", None if n_hidden else n,
                        "suppressed" if n_hidden else "observed")]
    rows.append(_metric_row("K", period, "all", None if k_hidden else k,
                            "suppressed" if k_hidden else "observed_zero" if k == 0 else "observed"))
    if n_hidden or k_hidden:
        rows.append(_metric_row("known_coverage_percent", period, "all", None, "suppressed"))
    else:
        rows.append(_metric_row("known_coverage_percent", period, "all",
                                round(100 * k / n, 2), "observed_zero" if k == 0 else "observed", k, n))

    for entry in domain:
        key = entry["id"]
        value = category_counts[key]
        is_hidden = key in hidden_categories
        value_state = "suppressed" if is_hidden else "observed_zero" if value == 0 else "observed"
        rows.append(_metric_row("category_count", period, key,
                                None if is_hidden else value, value_state))
        if is_hidden or k_hidden:
            rows.append(_metric_row("category_share_percent", period, key, None, "suppressed"))
        elif k == 0:
            rows.append(_metric_row("category_share_percent", period, key, None, "no_data"))
        else:
            share = round(100 * value / k, 2)
            rows.append(_metric_row("category_share_percent", period, key,
                                    share, "observed_zero" if share == 0 else "observed", value, k))

    for status in _STATUSES:
        value = status_counts[status]
        is_hidden = status in hidden_statuses
        rows.append(_metric_row("category_status_count", period, status,
                                None if is_hidden else value,
                                "suppressed" if is_hidden else "observed_zero" if value == 0 else "observed"))
    if undated_row is not None:
        rows.append(undated_row)
    return rows


def _write_parquet(path: Path, rows: list[dict[str, Any]]) -> str:
    import duckdb

    if duckdb.__version__ != DUCKDB_REQUIRED_VERSION:
        raise AnalyticsGateError(f"DuckDB {DUCKDB_REQUIRED_VERSION} is required for this profile")
    with duckdb.connect(":memory:") as connection:
        connection.execute(
            "CREATE TABLE aggregates (metric_id VARCHAR, period_start_utc VARCHAR, "
            "period_end_utc VARCHAR, dimension_id VARCHAR, value DOUBLE, "
            "value_state VARCHAR, numerator DOUBLE, denominator DOUBLE)"
        )
        connection.executemany(
            "INSERT INTO aggregates VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            [tuple(row[column] for column in _OUTPUT_COLUMNS) for row in rows],
        )
        destination = str(path).replace("'", "''")
        connection.execute(f"COPY aggregates TO '{destination}' (FORMAT PARQUET, COMPRESSION ZSTD)")
    return duckdb.__version__


def _prepare_aggregate(
    *,
    payload_path: Path,
    rights_manifest_path: Path,
    profile_path: Path,
    evaluated_at: datetime,
    code_version: str,
    config_sha256: str,
) -> _PreparedAggregate:
    """Read and calculate M2 only after the bound M4 read decision passes."""
    if not code_version.strip() or not re.fullmatch(r"[0-9a-f]{64}", config_sha256):
        raise AnalyticsGateError("code/config lineage is incomplete")
    expected_profile_id = assert_approved_source_paths(
        payload_path, rights_manifest_path, profile_path
    )
    rights_bytes = rights_manifest_path.read_bytes()
    profile_bytes = profile_path.read_bytes()
    profile = _load_profile(profile_bytes, expected_profile_id=expected_profile_id)
    first_decision = _authorize(rights_bytes, profile, evaluated_at)
    if not first_decision.read_transform.allowed:
        raise AnalyticsGateError("M4 denied source read/transform")
    freshness_record = _load_freshness_record(
        source=_source_from_binding(profile["rights_binding"]),
        rights_bytes=rights_bytes,
        profile_bytes=profile_bytes,
    )

    # No source payload access occurs above this line.
    payload_bytes = payload_path.read_bytes()
    binding = profile["rights_binding"]
    if sha256(payload_bytes).hexdigest() != binding["source_sha256"]:
        raise AnalyticsGateError("source payload checksum differs from the M2/M4 binding")
    document = _strict_json_object(payload_bytes, "synthetic source release")
    if set(document) != {"profile_id", "records"} or document.get("profile_id") != profile["profile_id"]:
        raise AnalyticsInputError("source release does not match the synthetic M2 profile")
    units = _normalize_units(document.get("records"), profile)
    python_stats = _statistics(units, profile)
    duckdb_stats, duckdb_version = _duckdb_statistics(units, profile)
    if python_stats != duckdb_stats:
        raise AnalyticsParityError("DuckDB reference statistics differ from M2 calculation")
    return _PreparedAggregate(
        rows=_aggregate_rows(python_stats, profile),
        profile=profile,
        profile_bytes=profile_bytes,
        rights_bytes=rights_bytes,
        duckdb_version=duckdb_version,
        source_row_count=len(document["records"]),
        statistics=python_stats,
        freshness_record=freshness_record,
    )


def _authorize_current_publication(
    *,
    rights_manifest_path: Path,
    accepted_rights_bytes: bytes,
    profile: dict[str, Any],
    evaluated_at: datetime,
) -> None:
    """Re-read exact M4 bytes at the publication boundary and fail closed."""
    current_rights_bytes = rights_manifest_path.read_bytes()
    if current_rights_bytes != accepted_rights_bytes:
        raise AnalyticsGateError("M4 manifest changed before local publication")
    decision = _authorize(current_rights_bytes, profile, evaluated_at)
    if not decision.local_publication.allowed:
        raise AnalyticsGateError("M4 denied local aggregate publication")


def run_aggregation(
    *,
    payload_path: Path,
    rights_manifest_path: Path,
    profile_path: Path,
    artifact_path: Path,
    evaluated_at: datetime,
    code_version: str,
    config_sha256: str,
    run_id: str = "local-manual",
    data_interval_end: datetime | None = None,
    logical_date: datetime | None = None,
) -> AggregateResult:
    """Run the frozen synthetic profile with read and publication gates.

    Rights and M2 metadata are opened first. The source payload is opened only
    after the exact M4 read/transform decision and M2 binding are accepted. A
    second M4 decision is required before any Parquet or lineage output is
    written. Existing outputs are never overwritten.
    """
    assert_approved_source_paths(payload_path, rights_manifest_path, profile_path)
    forbidden = {payload_path.resolve(), rights_manifest_path.resolve(), profile_path.resolve()}
    artifact_path = artifact_path.resolve()
    lineage_path = artifact_path.with_suffix(".lineage.json")
    if artifact_path in forbidden or lineage_path in forbidden:
        raise AnalyticsGateError("output paths must be separate from source and rights metadata")

    try:
        prepared, quality_report = _quality_prepare(
            payload_path=payload_path,
            rights_manifest_path=rights_manifest_path,
            profile_path=profile_path,
            evaluated_at=evaluated_at,
            code_version=code_version,
            config_sha256=config_sha256,
            data_interval_end=data_interval_end,
            logical_date=logical_date,
        )
    except AnalyticsQualityFailure as exc:
        _write_quarantine(artifact_path.parent, run_id=run_id, report=exc.report)
        raise
    rows = prepared.rows
    profile = prepared.profile
    profile_bytes = prepared.profile_bytes
    rights_bytes = prepared.rights_bytes
    duckdb_version = prepared.duckdb_version
    binding = profile["rights_binding"]

    artifact_path.parent.mkdir(parents=True, exist_ok=True)
    if artifact_path.exists() or lineage_path.exists():
        raise FileExistsError("aggregate output or lineage already exists")
    with tempfile.TemporaryDirectory(prefix="eidos-analytics-stage-", dir=artifact_path.parent) as staging:
        staged_artifact = Path(staging) / "aggregate.parquet"
        _write_parquet(staged_artifact, rows)
        artifact_sha = sha256(staged_artifact.read_bytes()).hexdigest()
        lineage = {
            "lineage_version": "eidos-analytics-lineage-v1",
            "source_id": binding["source_id"],
            "source_revision": binding["source_revision"],
            "source_sha256": binding["source_sha256"],
            "rights_manifest_version": binding["rights_manifest_version"],
            "rights_manifest_sha256": binding["rights_manifest_sha256"],
            "terms_id": binding["terms_id"],
            "terms_version": binding["terms_version"],
            "m2_contract_version": profile["contract_version"],
            "m2_profile_id": profile["profile_id"],
            "m2_profile_version": profile["profile_version"],
            "m2_profile_sha256": sha256(profile_bytes).hexdigest(),
            "code_version": code_version,
            "config_sha256": config_sha256,
            "duckdb_version": duckdb_version,
            "artifact_sha256": artifact_sha,
            "quality_report": quality_report,
        }
        lineage_bytes = (json.dumps(lineage, sort_keys=True, separators=(",", ":")) + "\n").encode()
        staged_lineage = Path(staging) / "aggregate.lineage.json"
        with staged_lineage.open("xb") as stream:
            stream.write(lineage_bytes)
            stream.flush()
            os.fsync(stream.fileno())

        # Re-read the canonical manifest immediately before publication. The
        # read-time bytes cannot establish that rights remain current after
        # payload processing and aggregate calculation.
        _authorize_current_publication(
            rights_manifest_path=rights_manifest_path,
            accepted_rights_bytes=rights_bytes,
            profile=profile,
            evaluated_at=evaluated_at,
        )

        artifact_installed = False
        try:
            os.link(staged_artifact, artifact_path)
            artifact_installed = True
            os.link(staged_lineage, lineage_path)
        except BaseException:
            if artifact_installed:
                artifact_path.unlink(missing_ok=True)
            raise
        directory_fd = os.open(artifact_path.parent, os.O_RDONLY)
        try:
            os.fsync(directory_fd)
        finally:
            os.close(directory_fd)

    return AggregateResult(
        artifact_path=artifact_path,
        lineage_path=lineage_path,
        artifact_sha256=artifact_sha,
        lineage_sha256=sha256(lineage_bytes).hexdigest(),
        profile_sha256=sha256(profile_bytes).hexdigest(),
        duckdb_version=duckdb_version,
    )
