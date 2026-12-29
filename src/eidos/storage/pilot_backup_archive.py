"""Local immutable pilot backup archive store and restore preflight."""
from __future__ import annotations

import fcntl
import hashlib
import json
import os
import re
import tempfile
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Iterator

from sqlalchemy.engine import Engine

from eidos.storage.external_deletion_ledger import ExternalDeletionLedger
from eidos.storage.pilot_backup_fence import restored_scratch_database_allowed
from eidos.storage.pilot_backup_manifest import TrustedBackupManifest, verify_backup_manifest


_POINTER_FORMAT = "eidos-pilot-current-backup-v2"
_LEGACY_POINTER_FORMAT = "eidos-pilot-current-backup-v1"
_SHA256 = re.compile(r"^[0-9a-f]{64}$")


@dataclass(frozen=True)
class StoredPilotBackup:
    manifest: TrustedBackupManifest
    manifest_bytes: bytes
    archive_bytes: bytes
    scratch_membership_sha256: str | None = None


class PilotBackupArchiveStore:
    """Promote signed eligible archives atomically and retain old archive files."""

    def __init__(
        self,
        root: str | Path,
        *,
        ledger: ExternalDeletionLedger,
        trusted_signing_key: bytes,
    ) -> None:
        self.root = Path(root)
        if not self.root.is_absolute():
            raise ValueError("backup archive root must be absolute")
        if not self.root.parent.is_dir():
            raise ValueError("backup archive root parent must already exist")
        if self.root.is_symlink():
            raise ValueError("backup archive root must not be a symlink")
        if not isinstance(trusted_signing_key, bytes) or len(trusted_signing_key) < 32:
            raise ValueError("trusted signing key must contain at least 32 bytes")
        self.ledger = ledger
        self.trusted_signing_key = trusted_signing_key
        self.current_path = self.root / "current.json"
        self.lock_path = self.root / ".backup-archive.lock"

    def promote(
        self,
        *,
        tenant_id: str,
        archive_bytes: bytes,
        manifest_bytes: bytes | None,
        scratch_engine: Engine | None = None,
    ) -> bool:
        """Promote only a signed backup matching verified scratch membership."""
        if scratch_engine is None:
            return False
        manifest = verify_backup_manifest(
            manifest_bytes,
            archive_bytes=archive_bytes,
            expected_tenant_id=tenant_id,
            trusted_signing_key=self.trusted_signing_key,
        )
        if manifest is None or not self._ledger_allows(manifest):
            return False
        if not restored_scratch_database_allowed(
            scratch_engine,
            self.ledger,
            manifest_bytes=manifest_bytes,
            archive_bytes=archive_bytes,
            expected_tenant_id=tenant_id,
            trusted_signing_key=self.trusted_signing_key,
        ):
            return False
        membership_sha256 = self._membership_sha256(manifest.source_digests)

        if self.root.is_symlink():
            return False
        self.root.mkdir(mode=0o700, exist_ok=True)
        with self._locked():
            try:
                current = self._read_current_unlocked()
            except (OSError, ValueError, RuntimeError, json.JSONDecodeError):
                return False
            if current is not None:
                if current.manifest.tenant_id != tenant_id:
                    return False
                if manifest.backup_generation < current.manifest.backup_generation:
                    return False
                if manifest.backup_generation == current.manifest.backup_generation:
                    same_backup = (
                        manifest.archive_sha256 == current.manifest.archive_sha256
                        and manifest_bytes == current.manifest_bytes
                    )
                    if not same_backup:
                        return False
                    if current.scratch_membership_sha256 == membership_sha256:
                        return True

            archive_path = self._archive_path(manifest.archive_sha256)
            manifest_path = self._manifest_path(manifest.archive_sha256)
            if not self._write_immutable(archive_path, archive_bytes):
                return False
            if not self._write_immutable(manifest_path, manifest_bytes):
                return False
            if (
                not self._ledger_allows(manifest)
                or not restored_scratch_database_allowed(
                    scratch_engine,
                    self.ledger,
                    manifest_bytes=manifest_bytes,
                    archive_bytes=archive_bytes,
                    expected_tenant_id=tenant_id,
                    trusted_signing_key=self.trusted_signing_key,
                )
            ):
                return False

            pointer = {
                "format": _POINTER_FORMAT,
                "tenant_id": manifest.tenant_id,
                "backup_generation": manifest.backup_generation,
                "archive_sha256": manifest.archive_sha256,
                "manifest_sha256": hashlib.sha256(manifest_bytes).hexdigest(),
                "scratch_membership_sha256": membership_sha256,
            }
            self._atomic_write(self.current_path, self._canonical(pointer) + b"\n")
            return True

    def current_backup(self) -> StoredPilotBackup | None:
        """Return the integrity-checked current files, even if later tombstoned."""
        if self.root.is_symlink():
            raise RuntimeError("backup archive root must not be a symlink")
        if not self.root.exists():
            return None
        with self._locked():
            return self._read_current_unlocked()

    def restore_preflight(
        self,
        *,
        tenant_id: str,
        archive_bytes: bytes,
        manifest_bytes: bytes | None,
        scratch_engine: Engine | None = None,
    ) -> bool:
        """Check signed identity, actual scratch membership and external tombstones."""
        if scratch_engine is None:
            return False
        return restored_scratch_database_allowed(
            scratch_engine,
            self.ledger,
            manifest_bytes=manifest_bytes,
            archive_bytes=archive_bytes,
            expected_tenant_id=tenant_id,
            trusted_signing_key=self.trusted_signing_key,
        )

    def prune_affected_archives(self) -> int:
        """Prune only tombstoned archives after the current backup is verified."""
        if self.root.is_symlink() or not self.root.exists():
            return 0
        with self._locked():
            try:
                current = self._read_current_unlocked()
                if (
                    current is None
                    or current.scratch_membership_sha256
                    != self._membership_sha256(current.manifest.source_digests)
                    or not self._ledger_allows(current.manifest)
                ):
                    return 0
                ledger_generation = self.ledger.generation(current.manifest.tenant_id)
            except (OSError, ValueError, RuntimeError, json.JSONDecodeError):
                return 0

            manifest_directory = self.root / "manifests"
            archive_directory = self.root / "archives"
            if (
                manifest_directory.is_symlink()
                or archive_directory.is_symlink()
                or not manifest_directory.is_dir()
                or not archive_directory.is_dir()
            ):
                return 0

            removed = 0
            for manifest_path in sorted(manifest_directory.glob("*.json")):
                digest = manifest_path.stem
                if digest == current.manifest.archive_sha256 or not _SHA256.fullmatch(digest):
                    continue
                if manifest_path.is_symlink() or not manifest_path.is_file():
                    continue
                archive_path = self._archive_path(digest)
                if archive_path.is_symlink() or not archive_path.is_file():
                    continue
                manifest_bytes = manifest_path.read_bytes()
                try:
                    raw = json.loads(manifest_bytes)
                except (UnicodeDecodeError, json.JSONDecodeError):
                    continue
                if not isinstance(raw, dict) or not isinstance(raw.get("tenant_id"), str):
                    continue
                if raw["tenant_id"] != current.manifest.tenant_id:
                    continue
                archive_bytes = archive_path.read_bytes()
                manifest = verify_backup_manifest(
                    manifest_bytes,
                    archive_bytes=archive_bytes,
                    expected_tenant_id=current.manifest.tenant_id,
                    trusted_signing_key=self.trusted_signing_key,
                )
                if (
                    manifest is None
                    or manifest.archive_sha256 != digest
                    or manifest.backup_generation > ledger_generation
                    or self._ledger_allows(manifest)
                ):
                    continue
                manifest_path.unlink()
                archive_path.unlink()
                removed += 1
            return removed

    def _ledger_allows(self, manifest: TrustedBackupManifest) -> bool:
        return self.ledger.is_archive_restore_allowed(
            manifest.tenant_id,
            archive_digests=manifest.source_digests,
            backup_generation=manifest.backup_generation,
        )

    def _read_current_unlocked(self) -> StoredPilotBackup | None:
        if not self.current_path.exists():
            return None
        if self.current_path.is_symlink() or not self.current_path.is_file():
            raise RuntimeError("current backup pointer is not a regular file")
        pointer_bytes = self.current_path.read_bytes()
        pointer = json.loads(pointer_bytes)
        if not isinstance(pointer, dict):
            raise RuntimeError("current backup pointer is malformed")
        pointer_format = pointer.get("format")
        base_fields = {"format", "tenant_id", "backup_generation", "archive_sha256", "manifest_sha256"}
        expected_fields = (
            base_fields | {"scratch_membership_sha256"}
            if pointer_format == _POINTER_FORMAT
            else base_fields
        )
        if set(pointer) != expected_fields:
            raise RuntimeError("current backup pointer is malformed")
        if pointer_bytes != self._canonical(pointer) + b"\n" or pointer_format not in {
            _POINTER_FORMAT, _LEGACY_POINTER_FORMAT,
        }:
            raise RuntimeError("current backup pointer is not canonical")
        if not isinstance(pointer["tenant_id"], str) or not pointer["tenant_id"].strip():
            raise RuntimeError("current backup tenant is invalid")
        if (
            isinstance(pointer["backup_generation"], bool)
            or not isinstance(pointer["backup_generation"], int)
            or pointer["backup_generation"] < 0
        ):
            raise RuntimeError("current backup generation is invalid")
        archive_sha256 = pointer["archive_sha256"]
        manifest_sha256 = pointer["manifest_sha256"]
        if not isinstance(archive_sha256, str) or not _SHA256.fullmatch(archive_sha256):
            raise RuntimeError("current backup archive digest is invalid")
        if not isinstance(manifest_sha256, str) or not _SHA256.fullmatch(manifest_sha256):
            raise RuntimeError("current backup manifest digest is invalid")
        membership_sha256 = pointer.get("scratch_membership_sha256")
        if pointer_format == _POINTER_FORMAT and (
            not isinstance(membership_sha256, str) or not _SHA256.fullmatch(membership_sha256)
        ):
            raise RuntimeError("current backup scratch membership digest is invalid")
        archive_bytes = self._read_regular(self._archive_path(archive_sha256))
        manifest_bytes = self._read_regular(self._manifest_path(archive_sha256))
        if hashlib.sha256(manifest_bytes).hexdigest() != manifest_sha256:
            raise RuntimeError("current backup manifest digest did not match")
        manifest = verify_backup_manifest(
            manifest_bytes,
            archive_bytes=archive_bytes,
            expected_tenant_id=pointer["tenant_id"],
            trusted_signing_key=self.trusted_signing_key,
        )
        if (
            manifest is None
            or manifest.archive_sha256 != archive_sha256
            or manifest.backup_generation != pointer["backup_generation"]
        ):
            raise RuntimeError("current backup manifest does not match its pointer")
        if pointer_format == _POINTER_FORMAT and membership_sha256 != self._membership_sha256(
            manifest.source_digests
        ):
            raise RuntimeError("current backup scratch membership does not match its manifest")
        return StoredPilotBackup(manifest, manifest_bytes, archive_bytes, membership_sha256)

    @classmethod
    def _membership_sha256(cls, source_digests: tuple[str, ...]) -> str:
        return hashlib.sha256(cls._canonical({"source_digests": list(source_digests)})).hexdigest()

    @staticmethod
    def _read_regular(path: Path) -> bytes:
        if path.is_symlink() or not path.is_file():
            raise RuntimeError("backup archive file is missing or not regular")
        return path.read_bytes()

    def _archive_path(self, digest: str) -> Path:
        return self.root / "archives" / f"{digest}.backup"

    def _manifest_path(self, digest: str) -> Path:
        return self.root / "manifests" / f"{digest}.json"

    @staticmethod
    def _write_immutable(path: Path, value: bytes) -> bool:
        if path.parent.is_symlink():
            return False
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        if path.parent.is_symlink() or not path.parent.is_dir():
            return False
        if path.is_symlink():
            return False
        if path.exists():
            return path.is_file() and path.read_bytes() == value
        PilotBackupArchiveStore._atomic_write(path, value)
        return True

    @staticmethod
    def _atomic_write(path: Path, value: bytes) -> None:
        descriptor, temporary = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
        try:
            os.fchmod(descriptor, 0o600)
            with os.fdopen(descriptor, "wb", closefd=False) as stream:
                stream.write(value)
                stream.flush()
                os.fsync(stream.fileno())
            os.close(descriptor)
            os.replace(temporary, path)
            directory = os.open(path.parent, os.O_RDONLY)
            try:
                os.fsync(directory)
            finally:
                os.close(directory)
        except BaseException:
            try:
                os.close(descriptor)
            except OSError:
                pass
            try:
                os.unlink(temporary)
            except FileNotFoundError:
                pass
            raise

    @contextmanager
    def _locked(self) -> Iterator[None]:
        flags = os.O_CREAT | os.O_RDWR
        if hasattr(os, "O_NOFOLLOW"):
            flags |= os.O_NOFOLLOW
        descriptor = os.open(self.lock_path, flags, 0o600)
        try:
            os.fchmod(descriptor, 0o600)
            fcntl.flock(descriptor, fcntl.LOCK_EX)
            yield
        finally:
            fcntl.flock(descriptor, fcntl.LOCK_UN)
            os.close(descriptor)

    @staticmethod
    def _canonical(value: dict[str, object]) -> bytes:
        return json.dumps(value, sort_keys=True, separators=(",", ":")).encode("utf-8")
