from __future__ import annotations

import hashlib
from contextlib import contextmanager

from eidos.storage.external_deletion_ledger import ExternalDeletionLedger
from eidos.storage.pilot_backup_archive import PilotBackupArchiveStore
from eidos.storage.pilot_backup_manifest import create_backup_manifest


class _Result:
    def __init__(self, values=()):
        self.values = values

    def scalars(self):
        return self

    def all(self):
        return list(self.values)


class _Connection:
    def __init__(self, membership):
        self.membership = membership

    def execute(self, statement, parameters):
        if "set_config" in str(statement):
            return _Result()
        assert parameters["tenant"] == "e103-archive-policy-synthetic"
        return _Result(self.membership)


class _ScratchEngine:
    def __init__(self, membership):
        self.membership = membership

    @contextmanager
    def begin(self):
        yield _Connection(self.membership)


def test_stale_archive_is_not_promoted_and_current_backup_is_retained(tmp_path) -> None:
    tenant_id = "e103-archive-policy-synthetic"
    digest_a, digest_b = "a" * 64, "b" * 64
    signing_key = b"eidos-synthetic-backup-archive-key-32-bytes"
    ledger = ExternalDeletionLedger(tmp_path / "external-deletions.json")
    ledger.initialize()
    store = PilotBackupArchiveStore(
        tmp_path / "backup-store",
        ledger=ledger,
        trusted_signing_key=signing_key,
    )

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
    assert store.current_backup() is None
    assert store.promote(
        tenant_id=tenant_id,
        archive_bytes=stale_archive,
        manifest_bytes=stale_manifest,
        scratch_engine=_ScratchEngine((digest_a, digest_b)),
    )
    old_archive_path = store.root / "archives" / f"{store.current_backup().manifest.archive_sha256}.backup"
    assert store.restore_preflight(
        tenant_id=tenant_id,
        archive_bytes=stale_archive,
        manifest_bytes=stale_manifest,
        scratch_engine=_ScratchEngine((digest_a, digest_b)),
    )

    ledger.record_file_deletion(tenant_id, digest_a)
    assert store.prune_affected_archives() == 0
    assert old_archive_path.read_bytes() == stale_archive

    current_archive = b"synthetic current backup with B"
    current_manifest = create_backup_manifest(
        current_archive,
        tenant_id=tenant_id,
        backup_generation=1,
        source_digests=[digest_b],
        signing_key=signing_key,
    )
    previous_current = store.current_backup()
    assert previous_current is not None
    assert not store.promote(
        tenant_id=tenant_id,
        archive_bytes=current_archive,
        manifest_bytes=current_manifest,
        scratch_engine=_ScratchEngine((digest_a, digest_b)),
    )
    assert store.current_backup() == previous_current
    assert old_archive_path.read_bytes() == stale_archive
    assert not (
        store.root / "archives" / f"{hashlib.sha256(current_archive).hexdigest()}.backup"
    ).exists()
    assert store.promote(
        tenant_id=tenant_id,
        archive_bytes=current_archive,
        manifest_bytes=current_manifest,
        scratch_engine=_ScratchEngine((digest_b,)),
    )
    retained_current = store.current_backup()
    assert retained_current is not None
    assert store.restore_preflight(
        tenant_id=tenant_id,
        archive_bytes=current_archive,
        manifest_bytes=current_manifest,
        scratch_engine=_ScratchEngine((digest_b,)),
    )
    assert not store.restore_preflight(
        tenant_id=tenant_id,
        archive_bytes=current_archive,
        manifest_bytes=current_manifest,
        scratch_engine=_ScratchEngine((digest_a, digest_b)),
    )
    assert not store.promote(
        tenant_id=tenant_id,
        archive_bytes=b"unmanifested synthetic archive",
        manifest_bytes=None,
        scratch_engine=_ScratchEngine((digest_b,)),
    )
    assert store.current_backup() == retained_current
    assert not store.promote(
        tenant_id=tenant_id,
        archive_bytes=stale_archive,
        manifest_bytes=stale_manifest,
        scratch_engine=_ScratchEngine((digest_a, digest_b)),
    )
    assert not store.restore_preflight(
        tenant_id=tenant_id,
        archive_bytes=stale_archive,
        manifest_bytes=stale_manifest,
        scratch_engine=_ScratchEngine((digest_a, digest_b)),
    )
    assert store.current_backup() == retained_current
    assert store.current_backup().archive_bytes == current_archive
    assert store.prune_affected_archives() == 1
    assert not old_archive_path.exists()
    assert store.current_backup().archive_bytes == current_archive

    # A later tombstone blocks pruning until a verified successor exists.
    ledger.record_file_deletion(tenant_id, "c" * 64)
    assert store.prune_affected_archives() == 0
    assert store.current_backup().archive_bytes == current_archive
    assert not store.restore_preflight(
        tenant_id=tenant_id,
        archive_bytes=current_archive,
        manifest_bytes=current_manifest,
        scratch_engine=_ScratchEngine((digest_b,)),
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
        scratch_engine=_ScratchEngine((digest_b,)),
    )
    assert store.current_backup().archive_bytes == newer_archive
    assert store.restore_preflight(
        tenant_id=tenant_id,
        archive_bytes=newer_archive,
        manifest_bytes=newer_manifest,
        scratch_engine=_ScratchEngine((digest_b,)),
    )
    old_current_path = store.root / "archives" / f"{retained_current.manifest.archive_sha256}.backup"
    assert store.prune_affected_archives() == 1
    assert not old_current_path.exists()
    assert store.current_backup().archive_bytes == newer_archive
