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
    manifest_bytes: bytes | None,
    archive_bytes: bytes,
    expected_tenant_id: str,
    trusted_signing_key: bytes,
) -> bool:
    """Check actual restored tenant membership against external deletion state.

    First verify the signed manifest against exact archive bytes and the expected
    tenant. Then compare its complete source membership with the restored scratch
    database across request aliases, canonical imports, and quarantine. Caller
    supplied digest lists or generations are never trusted independently.
    """
    expected_tenant_id = _required_tenant(expected_tenant_id)
    manifest = verify_backup_manifest(
        manifest_bytes,
        archive_bytes=archive_bytes,
        expected_tenant_id=expected_tenant_id,
        trusted_signing_key=trusted_signing_key,
    )
    if manifest is None:
        return False

    with scratch_engine.begin() as connection:
        _set_tenant(connection, expected_tenant_id)
        archive_digests = connection.execute(text(
            "WITH archive_sources AS ("
            " SELECT source_sha256 AS digest FROM eidos_import_request_items WHERE tenant_id=:tenant"
            " UNION SELECT source_sha256 AS digest FROM eidos_imports WHERE tenant_id=:tenant"
            " UNION SELECT source_sha256_utf8 AS digest FROM eidos_parser_quarantine_records WHERE tenant_id=:tenant"
            ") SELECT DISTINCT digest FROM archive_sources WHERE digest IS NOT NULL ORDER BY digest"
        ), {"tenant": expected_tenant_id}).scalars().all()

    actual_membership = tuple(archive_digests)
    if actual_membership != manifest.source_digests:
        return False

    return ledger.is_archive_restore_allowed(
        manifest.tenant_id,
        archive_digests=actual_membership,
        backup_generation=manifest.backup_generation,
    )
