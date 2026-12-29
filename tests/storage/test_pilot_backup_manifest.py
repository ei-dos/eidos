from __future__ import annotations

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
