"""Preflight a restored scratch database before any pilot data is served."""
from __future__ import annotations

from sqlalchemy import text
from sqlalchemy.engine import Engine

from eidos.storage.external_deletion_ledger import ExternalDeletionLedger
from eidos.storage.pilot_backup_manifest import verify_backup_manifest
from eidos.storage.repositories.common import _required_tenant, _set_tenant


def restored_scratch_database_allowed(
    scratch_engine: Engine,
    ledger: ExternalDeletionLedger,
    *,
    manifest_bytes: bytes | None = None,
    archive_bytes: bytes | None = None,
    expected_tenant_id: str | None = None,
    trusted_signing_key: bytes | None = None,
    tenant_id: str | None = None,
    backup_generation: int | None = None,
) -> bool:
    """Check actual restored tenant membership against external deletion state.

    First verify the signed manifest against exact archive bytes and the expected
    tenant. Then compare its complete source membership with the restored scratch
    database across request aliases, canonical imports, and quarantine. Caller
    supplied digest lists or generations are never trusted independently.
    """
    target_tenant = expected_tenant_id or tenant_id
    if target_tenant is None:
        return False
    target_tenant = _required_tenant(target_tenant)
    legacy_untrusted_call = (
        manifest_bytes is None
        or archive_bytes is None
        or expected_tenant_id is None
        or trusted_signing_key is None
    )
    if legacy_untrusted_call:
        if backup_generation is None:
            return False
        # Preserve the prior internal check's membership observation while
        # refusing to authorize without a verified manifest.
        archive_digests = _restored_membership(scratch_engine, target_tenant)
        ledger.is_archive_restore_allowed(
            target_tenant,
            archive_digests=archive_digests,
            backup_generation=backup_generation,
        )
        return False

    manifest = verify_backup_manifest(
        manifest_bytes,
        archive_bytes=archive_bytes,
        expected_tenant_id=target_tenant,
        trusted_signing_key=trusted_signing_key,
    )
    if manifest is None:
        return False
    actual_membership = _restored_membership(scratch_engine, target_tenant)
    if actual_membership != manifest.source_digests:
        return False

    return ledger.is_archive_restore_allowed(
        manifest.tenant_id,
        archive_digests=actual_membership,
        backup_generation=manifest.backup_generation,
    )


def _restored_membership(scratch_engine: Engine, tenant_id: str) -> tuple[str, ...]:
    with scratch_engine.begin() as connection:
        _set_tenant(connection, tenant_id)
        archive_digests = connection.execute(text(
            "WITH archive_sources AS ("
            " SELECT source_sha256 AS digest FROM eidos_import_request_items WHERE tenant_id=:tenant"
            " UNION SELECT source_sha256 AS digest FROM eidos_imports WHERE tenant_id=:tenant"
            " UNION SELECT source_sha256_utf8 AS digest FROM eidos_parser_quarantine_records WHERE tenant_id=:tenant"
            ") SELECT DISTINCT digest FROM archive_sources WHERE digest IS NOT NULL ORDER BY digest"
        ), {"tenant": tenant_id}).scalars().all()
    return tuple(archive_digests)
