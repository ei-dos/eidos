"""Preflight a restored scratch database before any pilot data is served."""
from __future__ import annotations

from sqlalchemy import text
from sqlalchemy.engine import Engine

from eidos.storage.external_deletion_ledger import ExternalDeletionLedger
from eidos.storage.repositories.common import _required_tenant, _set_tenant


def restored_scratch_database_allowed(
    scratch_engine: Engine,
    ledger: ExternalDeletionLedger,
    *,
    tenant_id: str,
    backup_generation: int,
) -> bool:
    """Check actual restored tenant membership against external deletion state.

    Membership is read from the restored scratch database itself, across request
    aliases, canonical imports, and quarantine. Callers cannot weaken the check
    by omitting a source digest. ``backup_generation`` must come from trusted
    backup metadata outside the restored database; missing or inconsistent
    metadata must be treated as a failed preflight by the restore caller.
    """
    tenant_id = _required_tenant(tenant_id)
    with scratch_engine.begin() as connection:
        _set_tenant(connection, tenant_id)
        archive_digests = connection.execute(text(
            "WITH archive_sources AS ("
            " SELECT source_sha256 AS digest FROM eidos_import_request_items WHERE tenant_id=:tenant"
            " UNION SELECT source_sha256 AS digest FROM eidos_imports WHERE tenant_id=:tenant"
            " UNION SELECT source_sha256_utf8 AS digest FROM eidos_parser_quarantine_records WHERE tenant_id=:tenant"
            ") SELECT DISTINCT digest FROM archive_sources WHERE digest IS NOT NULL ORDER BY digest"
        ), {"tenant": tenant_id}).scalars().all()

    return ledger.is_archive_restore_allowed(
        tenant_id,
        archive_digests=archive_digests,
        backup_generation=backup_generation,
    )
