"""Fail-closed rights decision for a self-authored synthetic evaluation release.

Call ``authorize`` immediately before each operation. A prior allow decision is
not a reusable capability: withdrawal and expiry are checked again every time.
This module reads metadata bytes supplied by the caller, never source payloads.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from hashlib import sha256
import json
import os
from pathlib import Path
import re
from typing import Literal

Operation = Literal["read", "transform", "review", "regenerate", "publish"]
OPERATIONS: tuple[Operation, ...] = ("read", "transform", "review", "regenerate", "publish")
MANIFEST_VERSION = "eidos-v05-evaluation-rights-v1"
TERMS_ID = "eidos-self-authored-synthetic-evaluation"
TERMS_VERSION = "v1-local-only"
_SHA = re.compile(r"[0-9a-f]{64}\Z")
_FIELDS = frozenset({
    "manifest_version", "release_id", "source_id", "source_revision",
    "m3_descriptor_version", "m3_descriptor_sha256", "terms_id",
    "terms_version", "provenance", "purpose", "scope", "permissions",
    "retention_until", "verified_by",
})


@dataclass(frozen=True)
class DescriptorBinding:
    version: str
    sha256: str
    source_id: str
    source_revision: str


@dataclass(frozen=True)
class Decision:
    allowed: bool
    reason: str
    manifest_sha256: str
    operation: Operation


def _unique_fields(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate metadata key")
        result[key] = value
    return result


def _utc(value: object) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        return None
    return parsed.astimezone(timezone.utc)


def authorize(
    manifest_bytes: bytes,
    *,
    expected_manifest_sha256: str,
    expected_descriptor: DescriptorBinding,
    operation: Operation,
    evaluated_at: datetime,
    withdrawn_manifest_sha256s: frozenset[str],
) -> Decision:
    """Check exact frozen metadata and current withdrawal state before one action.

    ``withdrawn_manifest_sha256s`` must be loaded from the authoritative local
    withdrawal state for every call; a cached empty set is not sufficient.
    M4 must wire this gate before opening any evaluation source payload.
    """
    digest = sha256(manifest_bytes).hexdigest() if isinstance(manifest_bytes, bytes) else ""

    def deny(reason: str) -> Decision:
        return Decision(False, reason, digest, operation)

    if operation not in OPERATIONS:
        return deny("unknown_operation")
    if not isinstance(manifest_bytes, bytes) or not _SHA.fullmatch(expected_manifest_sha256):
        return deny("invalid_manifest")
    if digest != expected_manifest_sha256:
        return deny("manifest_mismatch")
    if not isinstance(withdrawn_manifest_sha256s, frozenset) or digest in withdrawn_manifest_sha256s:
        return deny("withdrawn_or_unknown_state")
    if not isinstance(expected_descriptor, DescriptorBinding) or not _SHA.fullmatch(expected_descriptor.sha256):
        return deny("invalid_descriptor_binding")
    try:
        manifest = json.loads(manifest_bytes.decode("utf-8"), object_pairs_hook=_unique_fields)
    except (UnicodeDecodeError, json.JSONDecodeError, ValueError):
        return deny("invalid_manifest")
    if not isinstance(manifest, dict) or set(manifest) != _FIELDS:
        return deny("invalid_manifest_fields")
    if manifest["manifest_version"] != MANIFEST_VERSION:
        return deny("unknown_manifest_version")
    if (manifest["terms_id"], manifest["terms_version"]) != (TERMS_ID, TERMS_VERSION):
        return deny("unknown_terms")
    if manifest["provenance"] != "eidos_self_authored_synthetic":
        return deny("unapproved_provenance")
    if manifest["purpose"] != "local_synthetic_evaluation" or manifest["scope"] != "local_only_no_redistribution":
        return deny("unapproved_scope")
    if not all(isinstance(manifest[field], str) and manifest[field].strip()
               for field in ("release_id", "source_id", "source_revision", "verified_by")):
        return deny("missing_identity_or_verifier")
    if not str(manifest["release_id"]).startswith("invented:") or not str(manifest["source_id"]).startswith("synthetic:"):
        return deny("non_synthetic_identity")
    if (manifest["m3_descriptor_version"], manifest["m3_descriptor_sha256"],
            manifest["source_id"], manifest["source_revision"]) != (
                expected_descriptor.version, expected_descriptor.sha256,
                expected_descriptor.source_id, expected_descriptor.source_revision):
        return deny("descriptor_mismatch")
    permissions = manifest["permissions"]
    if not isinstance(permissions, dict) or set(permissions) != set(OPERATIONS) or any(
        type(value) is not bool for value in permissions.values()
    ):
        return deny("ambiguous_permissions")
    expiry = _utc(manifest["retention_until"])
    now = _utc(evaluated_at.isoformat()) if isinstance(evaluated_at, datetime) else None
    if expiry is None or now is None:
        return deny("invalid_time")
    if now >= expiry:
        return deny("expired")
    if not permissions[operation]:
        return deny("permission_denied")
    return Decision(True, "allowed", digest, operation)


def withdraw(registry: Path, manifest_sha256: str) -> None:
    """Permanently mark a frozen manifest withdrawn in an existing local registry.

    The caller controls the registry path. A missing registry fails closed; this
    operation never opens evaluation source content.
    """
    if not _SHA.fullmatch(manifest_sha256) or not registry.is_dir():
        raise ValueError("invalid manifest checksum or withdrawal registry")
    marker = registry / manifest_sha256
    try:
        fd = os.open(marker, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        if not marker.is_file():
            raise ValueError("invalid withdrawal marker") from None
        return
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write((manifest_sha256 + "\n").encode("ascii"))
            handle.flush()
            os.fsync(handle.fileno())
        directory_fd = os.open(registry, os.O_RDONLY)
        try:
            os.fsync(directory_fd)
        finally:
            os.close(directory_fd)
    except BaseException:
        # A marker created before an interruption still revokes the release.
        raise


def authorize_current(
    manifest_bytes: bytes, *, registry: Path, expected_manifest_sha256: str,
    expected_descriptor: DescriptorBinding, operation: Operation,
    evaluated_at: datetime,
) -> Decision:
    """Re-read withdrawal state for every action; fail closed if unavailable."""
    digest = sha256(manifest_bytes).hexdigest() if isinstance(manifest_bytes, bytes) else ""
    if not registry.is_dir():
        return Decision(False, "withdrawal_state_unavailable", digest, operation)
    marker = registry / digest
    try:
        marker.lstat()
    except FileNotFoundError:
        if not registry.is_dir():
            return Decision(False, "withdrawal_state_unavailable", digest, operation)
        withdrawn = False
    except OSError:
        return Decision(False, "withdrawal_state_unavailable", digest, operation)
    else:
        withdrawn = True
    return authorize(
        manifest_bytes, expected_manifest_sha256=expected_manifest_sha256,
        expected_descriptor=expected_descriptor, operation=operation,
        evaluated_at=evaluated_at,
        withdrawn_manifest_sha256s=frozenset({digest}) if withdrawn else frozenset(),
    )
