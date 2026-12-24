"""Pure metadata-only rights gate for explicitly approved synthetic analytics.

The gate accepts rights-manifest metadata bytes and an immutable source identity.
It never opens, transforms, or publishes source payloads. Callers supply the
evaluation time so expiration decisions are deterministic and replayable.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from hashlib import sha256
from typing import Any

RIGHTS_MANIFEST_VERSION = "eidos-analytics-rights-v1"
SELF_AUTHORED_TERMS_ID = "eidos-self-authored-synthetic-aggregation"
SELF_AUTHORED_TERMS_VERSION = "v1"

_SHA256 = re.compile(r"^[0-9a-f]{64}$")
_APPROVED_INVENTED_SOURCE_ID = re.compile(r"^invented:[a-z0-9][a-z0-9._-]{0,63}$")
_REQUIRED_FIELDS = frozenset({
    "manifest_version",
    "source_id",
    "source_revision",
    "source_sha256",
    "terms_id",
    "terms_version",
    "provenance",
    "license",
    "attribution",
    "purpose",
    "read_transform_allowed",
    "derivative_rights",
    "local_publication_allowed",
    "redistribution_rights",
    "rights_expires_at",
    "retention_until",
})
_TERMS = {
    (SELF_AUTHORED_TERMS_ID, SELF_AUTHORED_TERMS_VERSION): {
        "provenance": "self_authored_synthetic",
        "license": "self_authored_local_synthetic_aggregation",
        "purpose": "local_synthetic_aggregation",
        "redistribution_rights": "deny",
    }
}


@dataclass(frozen=True)
class SourceIdentity:
    """Immutable source metadata expected by the rights manifest."""

    source_id: str
    revision: str
    sha256: str


@dataclass(frozen=True)
class OperationDecision:
    """One authorization result bound to the exact metadata manifest bytes."""

    allowed: bool
    reason_codes: tuple[str, ...]
    manifest_version: str | None
    manifest_sha256: str
    source: SourceIdentity | None


@dataclass(frozen=True)
class RightsGateDecision:
    """Separate source read/transform and local publication authorizations."""

    read_transform: OperationDecision
    local_publication: OperationDecision


def _timestamp(value: Any) -> datetime:
    if not isinstance(value, str) or not value.strip():
        raise ValueError("timestamp is missing")
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise ValueError("timestamp is invalid") from exc
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise ValueError("timestamp must include a timezone")
    return parsed.astimezone(timezone.utc)


def _nonempty_text(value: Any) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate manifest field")
        result[key] = value
    return result


def _decision(
    *,
    allowed: bool,
    reasons: set[str],
    manifest_version: str | None,
    manifest_sha256: str,
    source: SourceIdentity | None,
) -> OperationDecision:
    return OperationDecision(
        allowed=allowed,
        reason_codes=tuple(sorted(reasons)),
        manifest_version=manifest_version,
        manifest_sha256=manifest_sha256,
        source=source,
    )


def evaluate_rights(
    manifest_metadata: bytes,
    *,
    expected_source: SourceIdentity,
    evaluated_at: datetime,
    expected_manifest_sha256: str | None = None,
) -> RightsGateDecision:
    """Authorize metadata under the known self-authored local synthetic terms.

    The initial decision returns the exact manifest-byte SHA-256. A caller
    retaining that decision can pass its checksum as ``expected_manifest_sha256``
    on re-evaluation; any byte-level manifest change then denies both operations.
    No wall clock or source payload access is used.
    """
    manifest_sha = sha256(manifest_metadata).hexdigest() if isinstance(manifest_metadata, bytes) else ""
    manifest: dict[str, Any] | None = None
    reasons: set[str] = set()
    version: str | None = None
    source: SourceIdentity | None = None

    try:
        evaluation_time = _timestamp(evaluated_at.isoformat())
    except (AttributeError, ValueError):
        evaluation_time = None
        reasons.add("invalid_evaluation_time")

    if not isinstance(manifest_metadata, bytes):
        reasons.add("manifest_invalid")
    else:
        try:
            decoded: Any = json.loads(
                manifest_metadata.decode("utf-8"), object_pairs_hook=_unique_object
            )
            if isinstance(decoded, dict):
                manifest = decoded
            else:
                reasons.add("manifest_invalid")
        except (UnicodeDecodeError, json.JSONDecodeError, ValueError):
            reasons.add("manifest_invalid")

    if manifest is not None:
        if set(manifest) != _REQUIRED_FIELDS:
            reasons.add("manifest_fields_invalid")
        candidate_version = manifest.get("manifest_version")
        version = candidate_version if isinstance(candidate_version, str) else None
        if version != RIGHTS_MANIFEST_VERSION:
            reasons.add("unknown_manifest_version")

        source_id = manifest.get("source_id")
        revision = manifest.get("source_revision")
        source_sha = manifest.get("source_sha256")
        if (_nonempty_text(source_id) and _nonempty_text(revision)
                and isinstance(source_sha, str) and _SHA256.fullmatch(source_sha)):
            source = SourceIdentity(source_id, revision, source_sha)
            if not _APPROVED_INVENTED_SOURCE_ID.fullmatch(source_id):
                reasons.add("source_identity_not_approved")
        else:
            reasons.add("source_identity_invalid")

        if not isinstance(expected_source, SourceIdentity):
            reasons.add("expected_source_invalid")
        elif source != expected_source:
            reasons.add("source_identity_mismatch")

        terms_id = manifest.get("terms_id")
        terms_version = manifest.get("terms_version")
        terms = (
            _TERMS.get((terms_id, terms_version))
            if isinstance(terms_id, str) and isinstance(terms_version, str)
            else None
        )
        if terms is None:
            reasons.add("unknown_terms")
        else:
            for field, required_value in terms.items():
                if manifest.get(field) != required_value:
                    reasons.add("rights_conflict")

        if (not _nonempty_text(manifest.get("attribution"))
                or not _nonempty_text(manifest.get("provenance"))
                or not _nonempty_text(manifest.get("license"))):
            reasons.add("provenance_incomplete")

        if type(manifest.get("read_transform_allowed")) is not bool:
            reasons.add("unknown_rights")
        if type(manifest.get("local_publication_allowed")) is not bool:
            reasons.add("unknown_rights")
        if (not isinstance(manifest.get("derivative_rights"), str)
                or manifest["derivative_rights"] not in {"allow", "deny"}):
            reasons.add("unknown_rights")
        if (not isinstance(manifest.get("redistribution_rights"), str)
                or manifest["redistribution_rights"] not in {"allow", "deny"}):
            reasons.add("unknown_rights")

        if (manifest.get("read_transform_allowed") is True
                and manifest.get("derivative_rights") != "allow"):
            reasons.add("rights_conflict")
        if (manifest.get("local_publication_allowed") is True
                and manifest.get("derivative_rights") != "allow"):
            reasons.add("rights_conflict")

        try:
            rights_expiry = _timestamp(manifest.get("rights_expires_at"))
            retention_end = _timestamp(manifest.get("retention_until"))
            if evaluation_time is not None:
                if evaluation_time >= rights_expiry:
                    reasons.add("rights_expired")
                if evaluation_time >= retention_end:
                    reasons.add("retention_expired")
        except ValueError:
            reasons.add("expiry_metadata_invalid")

    if expected_manifest_sha256 is not None and expected_manifest_sha256 != manifest_sha:
        reasons.add("manifest_checksum_mismatch")

    read_reasons = set(reasons)
    if manifest is not None:
        if manifest.get("purpose") != "local_synthetic_aggregation":
            read_reasons.add("purpose_not_authorized")
        if manifest.get("read_transform_allowed") is not True:
            read_reasons.add("read_transform_not_granted")
        if manifest.get("derivative_rights") != "allow":
            read_reasons.add("derivative_rights_not_granted")

    publication_reasons = set(reasons)
    if manifest is not None:
        if manifest.get("purpose") != "local_synthetic_aggregation":
            publication_reasons.add("purpose_not_authorized")
        if manifest.get("local_publication_allowed") is not True:
            publication_reasons.add("local_publication_not_granted")
        if manifest.get("derivative_rights") != "allow":
            publication_reasons.add("derivative_rights_not_granted")
        if manifest.get("redistribution_rights") != "deny":
            publication_reasons.add("redistribution_not_authorized")

    return RightsGateDecision(
        read_transform=_decision(
            allowed=not read_reasons,
            reasons=read_reasons,
            manifest_version=version,
            manifest_sha256=manifest_sha,
            source=source,
        ),
        local_publication=_decision(
            allowed=not publication_reasons,
            reasons=publication_reasons,
            manifest_version=version,
            manifest_sha256=manifest_sha,
            source=source,
        ),
    )
