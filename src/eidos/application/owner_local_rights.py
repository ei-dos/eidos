"""Fail-closed server-side authorization for one owner-local pilot grant.

The module consumes only grant metadata. Callers must read the configured grant
again at each authorization boundary; owner source bytes are not read here.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import re
import stat
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

_GRANT_VERSION = "eidos-owner-local-rights-v1"
_ALLOWED_OPERATIONS = frozenset({"project", "index", "read"})
_MAX_GRANT_BYTES = 64 * 1024
_REQUEST_ID = re.compile(r"^eidos-v08-admin-[0-9a-f]{32}(?:-item-[0-9]{4}(?:-repair-v1)?)?$")
_REQUEST_NAMESPACE = re.compile(r"^eidos-v08-admin-[0-9a-f]{32}$")
_FILE_LOCATOR = re.compile(r"^(.+)#/(0|[1-9][0-9]*)$")


class _InvalidGrant(ValueError):
    """Private parse failure used to keep authorization errors generic."""


@dataclass(frozen=True, slots=True)
class OwnerLocalRightsConfig:
    """Server-owned grant locator, expected digest and issued pilot tenant."""

    manifest_path: Path
    expected_sha256: str
    issued_owner_tenant_id: str


@dataclass(frozen=True, slots=True)
class OwnerLocalGrant:
    """Validated immutable metadata; never contains source payload bytes."""

    manifest_sha256: str
    tenant_id: str
    request_namespace: str
    source_pairs: tuple[tuple[str, str], ...]
    operations: frozenset[str]

    def permits(self, tenant_id: str, source_id: str, source_sha256: str,
                operation: str, *, request_id: str | None = None,
                source_locator: str | None = None) -> bool:
        locator_match = _FILE_LOCATOR.fullmatch(source_locator or "")
        request_matches = (
            isinstance(request_id, str) and _REQUEST_ID.fullmatch(request_id) is not None
            and (request_id == self.request_namespace
                 or request_id.startswith(self.request_namespace + "-item-"))
            and isinstance(source_id, str)
            and source_id.startswith(f"chatgpt-native:{self.request_namespace}:")
        )
        return bool(
            tenant_id == self.tenant_id and isinstance(source_id, str)
            and _valid_digest(source_sha256) and operation in self.operations
            and request_matches and locator_match is not None
            and any(
                source_sha256 == approved_digest
                and locator_match.group(1) == approved_file_locator
                for approved_digest, approved_file_locator in self.source_pairs
            )
        )


def _unique_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise _InvalidGrant("duplicate grant field")
        result[key] = value
    return result


def _valid_digest(value: object) -> bool:
    return (isinstance(value, str) and len(value) == 64
            and all(character in "0123456789abcdef" for character in value))


def load_owner_local_grant(
    raw: bytes | None,
    *,
    expected_sha256: str | None,
    issued_owner_tenant_id: str | None,
) -> OwnerLocalGrant:
    """Validate grant bytes against server-pinned digest and issued tenant.

    Tenant binding comes from the server-issued target, not the grant file.
    The expected digest is supplied by the private preflight configuration and
    is never inferred from these bytes. Unknown fields, duplicate entries,
    changed content, missing operations, revoked state and source mismatches
    all fail closed.
    """
    if (not isinstance(raw, bytes) or not 1 <= len(raw) <= _MAX_GRANT_BYTES
            or not _valid_digest(expected_sha256)
            or not isinstance(issued_owner_tenant_id, str) or not issued_owner_tenant_id):
        raise LookupError("owner-local rights are unavailable")
    actual_sha256 = hashlib.sha256(raw).hexdigest()
    if not hmac.compare_digest(actual_sha256, expected_sha256):
        raise LookupError("owner-local rights are unavailable")
    try:
        manifest = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique_object)
    except (UnicodeDecodeError, json.JSONDecodeError, _InvalidGrant, RecursionError) as error:
        raise LookupError("owner-local rights are unavailable") from error
    expected_fields = {
        "grant_version", "grant_id", "status", "purpose", "scope",
        "operations", "request_namespace", "sources",
    }
    if (not isinstance(manifest, dict) or set(manifest) != expected_fields
            or manifest.get("grant_version") != _GRANT_VERSION
            or not isinstance(manifest.get("grant_id"), str)
            or not manifest["grant_id"] or len(manifest["grant_id"]) > 128
            or manifest.get("status") != "active"
            or manifest.get("purpose") != "owner_local_pilot"
            or manifest.get("scope") != "local_only"
            or not isinstance(manifest.get("request_namespace"), str)
            or _REQUEST_NAMESPACE.fullmatch(manifest["request_namespace"]) is None):
        raise LookupError("owner-local rights are unavailable")
    operations = manifest.get("operations")
    if (not isinstance(operations, list) or not operations
            or any(not isinstance(operation, str) or operation not in _ALLOWED_OPERATIONS
                   for operation in operations)
            or len(operations) != len(set(operations))):
        raise LookupError("owner-local rights are unavailable")
    sources = manifest.get("sources")
    if not isinstance(sources, list) or len(sources) != 2:
        raise LookupError("owner-local rights are unavailable")
    source_pairs: list[tuple[str, str]] = []
    for source in sources:
        if (not isinstance(source, dict)
                or set(source) != {"source_sha256", "file_locator"}
                or not _valid_digest(source.get("source_sha256"))
                or not isinstance(source.get("file_locator"), str)
                or not source["file_locator"] or len(source["file_locator"]) > 256
                or "#/" in source["file_locator"]):
            raise LookupError("owner-local rights are unavailable")
        source_pairs.append((source["source_sha256"], source["file_locator"]))
    if (len(set(source_pairs)) != 2
            or len({digest for digest, _ in source_pairs}) != 2
            or len({file_locator for _, file_locator in source_pairs}) != 2):
        raise LookupError("owner-local rights are unavailable")
    return OwnerLocalGrant(
        manifest_sha256=actual_sha256,
        tenant_id=issued_owner_tenant_id,
        request_namespace=manifest["request_namespace"],
        source_pairs=tuple(sorted(source_pairs)),
        operations=frozenset(operations),
    )


def owner_local_operation_allowed(
    grant: OwnerLocalGrant | None,
    *,
    tenant_id: str,
    source_id: str,
    source_sha256: str,
    operation: str,
    request_id: str | None,
    source_locator: str | None,
    current_grant_sha256: str | None,
) -> bool:
    """Check exact current tenant/source binding for one approved operation."""
    return bool(
        isinstance(grant, OwnerLocalGrant)
        and grant.permits(tenant_id, source_id, source_sha256, operation,
                          request_id=request_id, source_locator=source_locator)
        and isinstance(current_grant_sha256, str)
        and hmac.compare_digest(grant.manifest_sha256, current_grant_sha256)
    )


def load_current_owner_local_grant(
    config: OwnerLocalRightsConfig | None,
) -> OwnerLocalGrant | None:
    """Read and validate only the configured metadata file on each call."""
    if not isinstance(config, OwnerLocalRightsConfig):
        return None
    path = config.manifest_path
    try:
        descriptor = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
        try:
            metadata = os.fstat(descriptor)
            if not stat.S_ISREG(metadata.st_mode) or metadata.st_size > _MAX_GRANT_BYTES:
                return None
            with os.fdopen(descriptor, "rb", closefd=False) as handle:
                raw = handle.read(_MAX_GRANT_BYTES + 1)
        finally:
            os.close(descriptor)
        return load_owner_local_grant(
            raw,
            expected_sha256=config.expected_sha256,
            issued_owner_tenant_id=config.issued_owner_tenant_id,
        )
    except (OSError, LookupError, ValueError):
        return None


def owner_local_grant_provider(
    config: OwnerLocalRightsConfig | None,
) -> Callable[[], OwnerLocalGrant | None] | None:
    """Return a fresh-read provider; no owner grant is cached across requests."""
    if config is None:
        return None
    return lambda: load_current_owner_local_grant(config)


def current_owner_local_operation_allowed(
    provider: Callable[[], OwnerLocalGrant | None] | None,
    *,
    tenant_id: str,
    source_id: str,
    source_sha256: str,
    operation: str,
    request_id: str | None = None,
    source_locator: str | None = None,
) -> bool:
    """Authorize against a fresh metadata read at this exact operation boundary."""
    if provider is None:
        return False
    grant = provider()
    return owner_local_operation_allowed(
        grant,
        tenant_id=tenant_id,
        source_id=source_id,
        source_sha256=source_sha256,
        operation=operation,
        request_id=request_id,
        source_locator=source_locator,
        current_grant_sha256=(grant.manifest_sha256 if grant is not None else None),
    )
