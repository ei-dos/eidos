from __future__ import annotations

from contextlib import contextmanager

from eidos.storage.external_deletion_ledger import ExternalDeletionLedger
from eidos.storage.pilot_backup_fence import restored_scratch_database_allowed
from eidos.storage.pilot_backup_manifest import (
    create_backup_manifest,
    verify_backup_manifest,
)


def test_missing_or_forged_backup_manifest_fails_closed() -> None:
    archive_bytes = b"EIDOS synthetic backup archive"
    trusted_key = b"eidos-test-backup-manifest-key-32-bytes"
    manifest = create_backup_manifest(
        archive_bytes,
        tenant_id="e103-manifest-synthetic",
        backup_generation=7,
        source_digests=["a" * 64, "b" * 64],
        signing_key=trusted_key,
    )

    verified = verify_backup_manifest(
        manifest,
        archive_bytes=archive_bytes,
        expected_tenant_id="e103-manifest-synthetic",
        trusted_signing_key=trusted_key,
    )
    assert verified is not None
    assert verified.archive_sha256
    assert verified.backup_generation == 7
    assert verified.source_digests == ("a" * 64, "b" * 64)

    assert verify_backup_manifest(
        None,
        archive_bytes=archive_bytes,
        expected_tenant_id="e103-manifest-synthetic",
        trusted_signing_key=trusted_key,
    ) is None
    assert verify_backup_manifest(
        manifest.replace(b'"backup_generation":7', b'"backup_generation":8'),
        archive_bytes=archive_bytes,
        expected_tenant_id="e103-manifest-synthetic",
        trusted_signing_key=trusted_key,
    ) is None
    assert verify_backup_manifest(
        manifest,
        archive_bytes=archive_bytes + b"tampered",
        expected_tenant_id="e103-manifest-synthetic",
        trusted_signing_key=trusted_key,
    ) is None
    assert verify_backup_manifest(
        manifest,
        archive_bytes=archive_bytes,
        expected_tenant_id="e103-other-tenant",
        trusted_signing_key=trusted_key,
    ) is None
    assert verify_backup_manifest(
        manifest,
        archive_bytes=archive_bytes,
        expected_tenant_id="e103-manifest-synthetic",
        trusted_signing_key=b"different-eidos-synthetic-key-32-bytes",
    ) is None


class _Result:
    def __init__(self, values=()):
        self._values = values

    def scalars(self):
        return self

    def all(self):
        return list(self._values)


class _Connection:
    def __init__(self, membership):
        self.membership = membership

    def execute(self, statement, parameters):
        if "set_config" in str(statement):
            return _Result()
        assert parameters["tenant"] == "e103-manifest-synthetic"
        return _Result(self.membership)


class _ScratchEngine:
    def __init__(self, membership):
        self.membership = membership

    @contextmanager
    def begin(self):
        yield _Connection(self.membership)


def test_scratch_membership_must_match_signed_archive_manifest(tmp_path) -> None:
    tenant_id = "e103-manifest-synthetic"
    digest_a, digest_b = "a" * 64, "b" * 64
    archive_bytes = b"EIDOS synthetic A+B archive"
    signing_key = b"eidos-synthetic-backup-manifest-key-32-bytes"
    scratch_engine = _ScratchEngine((digest_a, digest_b))
    ledger = ExternalDeletionLedger(tmp_path / "external-deletions.json")
    ledger.initialize()
    clean_ledger = ExternalDeletionLedger(tmp_path / "clean-external-deletions.json")
    clean_ledger.initialize()
    valid_manifest = create_backup_manifest(
        archive_bytes,
        tenant_id=tenant_id,
        backup_generation=0,
        source_digests=[digest_a, digest_b],
        signing_key=signing_key,
    )
    assert restored_scratch_database_allowed(
        scratch_engine,
        clean_ledger,
        manifest_bytes=valid_manifest,
        archive_bytes=archive_bytes,
        expected_tenant_id=tenant_id,
        trusted_signing_key=signing_key,
    )
    ledger.record_file_deletion(tenant_id, digest_a)

    incomplete_manifest = create_backup_manifest(
        archive_bytes,
        tenant_id=tenant_id,
        backup_generation=1,
        source_digests=[digest_b],
        signing_key=signing_key,
    )
    assert not restored_scratch_database_allowed(
        scratch_engine,
        ledger,
        manifest_bytes=incomplete_manifest,
        archive_bytes=archive_bytes,
        expected_tenant_id=tenant_id,
        trusted_signing_key=signing_key,
    )

    stale_manifest = create_backup_manifest(
        archive_bytes,
        tenant_id=tenant_id,
        backup_generation=0,
        source_digests=[digest_a, digest_b],
        signing_key=signing_key,
    )
    assert not restored_scratch_database_allowed(
        scratch_engine,
        ledger,
        manifest_bytes=stale_manifest,
        archive_bytes=archive_bytes,
        expected_tenant_id=tenant_id,
        trusted_signing_key=signing_key,
    )


def test_unsigned_legacy_restore_is_denied_without_opening_scratch_or_ledger():
    class NeverRead:
        def __getattr__(self, name):
            raise AssertionError(f"unsigned restore attempted {name}")

    assert not restored_scratch_database_allowed(
        NeverRead(), NeverRead(), tenant_id="e103-unsigned-synthetic", backup_generation=0,
    )
