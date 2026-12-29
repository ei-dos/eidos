"""Signed, immutable metadata for synthetic Native pilot database backups."""
from __future__ import annotations

import hashlib
import hmac
import json
import re
from dataclasses import dataclass
from typing import Sequence


_FORMAT = "eidos-pilot-backup-manifest-v1"
_SHA256 = re.compile(r"^[0-9a-f]{64}$")
_FIELDS = {
    "format", "tenant_id", "archive_sha256", "backup_generation",
    "source_digests", "signature",
}


@dataclass(frozen=True)
class TrustedBackupManifest:
    tenant_id: str
    archive_sha256: str
    backup_generation: int
    source_digests: tuple[str, ...]


def create_backup_manifest(
    archive_bytes: bytes,
    *,
    tenant_id: str,
    backup_generation: int,
    source_digests: Sequence[str],
    signing_key: bytes,
) -> bytes:
    """Build canonical signed metadata at the trusted backup creation boundary."""
    tenant = _tenant(tenant_id)
    generation = _generation(backup_generation)
    key = _key(signing_key)
    digests = _digests(source_digests)
    payload = {
        "format": _FORMAT,
        "tenant_id": tenant,
        "archive_sha256": _sha256(archive_bytes),
        "backup_generation": generation,
        "source_digests": list(digests),
    }
    signature = hmac.new(key, _canonical(payload), hashlib.sha256).hexdigest()
    return _canonical({**payload, "signature": signature}) + b"\n"


def verify_backup_manifest(
    manifest_bytes: bytes | None,
    *,
    archive_bytes: bytes,
    expected_tenant_id: str,
    trusted_signing_key: bytes,
) -> TrustedBackupManifest | None:
    """Verify signature and archive/tenant binding; malformed input fails closed."""
    if manifest_bytes is None or not isinstance(manifest_bytes, bytes):
        return None
    try:
        expected_tenant = _tenant(expected_tenant_id)
        key = _key(trusted_signing_key)
        if not isinstance(archive_bytes, bytes):
            return None
        decoded = json.loads(manifest_bytes)
        if not isinstance(decoded, dict) or set(decoded) != _FIELDS:
            return None
        if manifest_bytes != _canonical(decoded) + b"\n":
            return None
        if decoded.get("format") != _FORMAT:
            return None
        tenant = _tenant(decoded.get("tenant_id"))
        generation = _generation(decoded.get("backup_generation"))
        archive_sha256 = _digest(decoded.get("archive_sha256"))
        digests = _digests(decoded.get("source_digests"))
        signature = decoded.get("signature")
        if not isinstance(signature, str) or not _SHA256.fullmatch(signature):
            return None
        payload = {
            "format": _FORMAT,
            "tenant_id": tenant,
            "archive_sha256": archive_sha256,
            "backup_generation": generation,
            "source_digests": list(digests),
        }
        expected_signature = hmac.new(key, _canonical(payload), hashlib.sha256).hexdigest()
        if (
            not hmac.compare_digest(signature, expected_signature)
            or tenant != expected_tenant
            or archive_sha256 != _sha256(archive_bytes)
        ):
            return None
        return TrustedBackupManifest(tenant, archive_sha256, generation, digests)
    except (TypeError, ValueError, UnicodeDecodeError, json.JSONDecodeError):
        return None


def _canonical(value: dict[str, object]) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


def _tenant(value: object) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError("tenant_id must be a non-empty string")
    return value


def _generation(value: object) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ValueError("backup_generation must be a non-negative integer")
    return value


def _digest(value: object) -> str:
    if not isinstance(value, str) or not _SHA256.fullmatch(value):
        raise ValueError("value must be a lowercase SHA-256 digest")
    return value


def _digests(values: object) -> tuple[str, ...]:
    if not isinstance(values, (list, tuple)):
        raise ValueError("source_digests must be a list or tuple")
    digests = tuple(_digest(value) for value in values)
    if len(digests) != len(set(digests)):
        raise ValueError("source_digests must not contain duplicates")
    return tuple(sorted(digests))


def _key(value: object) -> bytes:
    if not isinstance(value, bytes) or len(value) < 32:
        raise ValueError("trusted signing key must contain at least 32 bytes")
    return value


def _sha256(value: bytes) -> str:
    if not isinstance(value, bytes):
        raise ValueError("archive_bytes must be bytes")
    return hashlib.sha256(value).hexdigest()
