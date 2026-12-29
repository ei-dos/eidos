from __future__ import annotations

from eidos.storage.external_deletion_ledger import ExternalDeletionLedger
from eidos.storage.pilot_backup_archive import PilotBackupArchiveStore
from eidos.storage.pilot_backup_manifest import create_backup_manifest


def test_stale_archive_is_not_promoted_and_current_backup_is_retained(tmp_path) -> None:
    tenant_id = "e103-archive-policy-synthetic"
    digest_a, digest_b = "a" * 64, "b" * 64
    signing_key = b"eidos-synthetic-backup-archive-key-32-bytes"
    ledger = ExternalDeletionLedger(tmp_path / "external-deletions.json")
    ledger.initialize()
    ledger.record_file_deletion(tenant_id, digest_a)
    store = PilotBackupArchiveStore(
        tmp_path / "backup-store",
        ledger=ledger,
        trusted_signing_key=signing_key,
    )

    current_archive = b"synthetic current backup with B"
    current_manifest = create_backup_manifest(
        current_archive,
        tenant_id=tenant_id,
        backup_generation=1,
        source_digests=[digest_b],
        signing_key=signing_key,
    )
    assert store.promote(
        tenant_id=tenant_id,
        archive_bytes=current_archive,
        manifest_bytes=current_manifest,
    )
    retained_current = store.current_backup()
    assert retained_current is not None
    assert store.restore_preflight(
        tenant_id=tenant_id,
        archive_bytes=current_archive,
        manifest_bytes=current_manifest,
    )
    assert not store.promote(
        tenant_id=tenant_id,
        archive_bytes=b"unmanifested synthetic archive",
        manifest_bytes=None,
    )
    assert store.current_backup() == retained_current

    stale_archive = b"synthetic stale backup with A and B"
    stale_manifest = create_backup_manifest(
        stale_archive,
        tenant_id=tenant_id,
        backup_generation=0,
        source_digests=[digest_a, digest_b],
        signing_key=signing_key,
    )
    assert not store.promote(
        tenant_id=tenant_id,
        archive_bytes=stale_archive,
        manifest_bytes=stale_manifest,
    )
    assert not store.restore_preflight(
        tenant_id=tenant_id,
        archive_bytes=stale_archive,
        manifest_bytes=stale_manifest,
    )
    assert store.current_backup() == retained_current
    assert store.current_backup().archive_bytes == current_archive

    # A newer verified backup may become current; the older archive remains
    # on disk for recovery and is never pruned by promotion.
    ledger.record_file_deletion(tenant_id, "c" * 64)
    assert not store.restore_preflight(
        tenant_id=tenant_id,
        archive_bytes=current_archive,
        manifest_bytes=current_manifest,
    )
    newer_archive = b"synthetic newer backup with B"
    newer_manifest = create_backup_manifest(
        newer_archive,
        tenant_id=tenant_id,
        backup_generation=2,
        source_digests=[digest_b],
        signing_key=signing_key,
    )
    assert store.promote(
        tenant_id=tenant_id,
        archive_bytes=newer_archive,
        manifest_bytes=newer_manifest,
    )
    assert store.current_backup().archive_bytes == newer_archive
    assert store.restore_preflight(
        tenant_id=tenant_id,
        archive_bytes=newer_archive,
        manifest_bytes=newer_manifest,
    )
    retained_path = store.root / "archives" / f"{retained_current.manifest.archive_sha256}.backup"
    assert retained_path.read_bytes() == current_archive
