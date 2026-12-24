"""Frozen synthetic source path, rights and profile validation."""
from __future__ import annotations

import json
import os
import stat
from datetime import datetime, timezone
from hashlib import sha256
from pathlib import Path
from typing import Any

from eidos.paths import PROJECT_ROOT

from .contracts import (
    _PROFILE_BINDING_FIELDS,
    _PROFILE_FIELDS,
    K_MIN,
    M2_CONTRACT_VERSION,
    M2_PROFILE_ID,
    M2_PROFILE_SHA256,
    M2_PROFILE_V2_ID,
    M2_PROFILE_V2_SHA256,
    M2_PROFILE_V2_VERSION,
    M2_PROFILE_VERSION,
    M6_FRESHNESS_SIDECAR_SHA256,
    AnalyticsGateError,
)
from .rights import (
    RIGHTS_MANIFEST_VERSION,
    OperationDecision,
    SourceIdentity,
    evaluate_rights,
)

_PROJECT_ROOT = PROJECT_ROOT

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
