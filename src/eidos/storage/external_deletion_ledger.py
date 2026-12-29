"""Durable tenant deletion fences stored outside restorable PostgreSQL archives."""
from __future__ import annotations

import fcntl
import json
import os
import re
import tempfile
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator, Sequence


_LEDGER_VERSION = "eidos-external-deletion-ledger-v1"
_SHA256 = re.compile(r"^[0-9a-f]{64}$")


class _MissingExternalDeletionLedger(RuntimeError):
    """The restore fence cannot be verified because the external file is absent."""


class ExternalDeletionLedger:
    """File-backed append-only deletion generation and archive membership fence.

    The configured file must live on durable storage outside the PostgreSQL
    volume being restored. Missing, malformed or unwritable state fails closed.
    """

    def __init__(self, path: str | Path) -> None:
        candidate = Path(path)
        if not candidate.is_absolute():
            raise ValueError("external deletion ledger path must be absolute")
        if not candidate.parent.is_dir():
            raise ValueError("external deletion ledger parent directory must already exist")
        if candidate.exists() and candidate.is_symlink():
            raise ValueError("external deletion ledger must not be a symlink")
        self.path = candidate
        self.lock_path = candidate.with_name(candidate.name + ".lock")

    @classmethod
    def from_environment(cls) -> ExternalDeletionLedger:
        value = os.environ.get("EIDOS_DELETION_LEDGER_PATH")
        if not value:
            raise RuntimeError("EIDOS_DELETION_LEDGER_PATH must point outside restorable database storage")
        return cls(value)

    def initialize(self) -> None:
        """Provision an empty ledger explicitly; normal reads/writes never recreate loss."""
        with self._locked():
            if self.path.exists():
                self._read()
                return
            self._write(self._empty())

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

    def generation(self, tenant_id: str) -> int:
        tenant = self._tenant(tenant_id)
        with self._locked():
            data = self._read()
            return self._tenant_record(data, tenant, create=False).get("generation", 0)

    def record_file_deletion(self, tenant_id: str, source_sha256: str) -> int:
        tenant = self._tenant(tenant_id)
        digest = self._digest(source_sha256)
        with self._locked():
            data = self._read()
            record = self._tenant_record(data, tenant, create=True)
            previous = record["file_deletions"].get(digest)
            if previous is not None:
                return previous
            record["generation"] += 1
            record["file_deletions"][digest] = record["generation"]
            self._write(data)
            return record["generation"]

    def record_all_data_deletion(self, tenant_id: str) -> int:
        tenant = self._tenant(tenant_id)
        with self._locked():
            data = self._read()
            record = self._tenant_record(data, tenant, create=True)
            if record["all_data_generation"] is not None:
                return record["all_data_generation"]
            record["generation"] += 1
            record["all_data_generation"] = record["generation"]
            self._write(data)
            return record["generation"]

    def is_archive_restore_allowed(
        self, tenant_id: str, *, archive_digests: Sequence[str], backup_generation: int,
    ) -> bool:
        tenant = self._tenant(tenant_id)
        digests = self._archive_digests(archive_digests)
        generation = self._generation(backup_generation)
        with self._locked():
            try:
                data = self._read()
            except _MissingExternalDeletionLedger:
                return False
            record = self._tenant_record(data, tenant, create=False)
            ledger_generation = record.get("generation", 0)
            if generation > ledger_generation:
                return False
            if any(generation < deleted_at for deleted_at in record.get("file_deletions", {}).values()):
                return False
            if record.get("all_data_generation") is not None:
                return not digests and generation >= record["all_data_generation"]
            revoked = record.get("file_deletions", {})
            return not any(digest in revoked for digest in digests)

    @staticmethod
    def _tenant(tenant_id: str) -> str:
        if not isinstance(tenant_id, str) or not tenant_id.strip():
            raise ValueError("tenant_id must be a non-empty trusted tenant identifier")
        return tenant_id

    @staticmethod
    def _digest(value: str) -> str:
        if not isinstance(value, str) or not _SHA256.fullmatch(value):
            raise ValueError("source digest must be a lowercase SHA-256 value")
        return value

    @classmethod
    def _archive_digests(cls, values: Sequence[str]) -> tuple[str, ...]:
        if not isinstance(values, Sequence) or isinstance(values, (str, bytes)):
            raise ValueError("archive_digests must be the complete ordered archive digest list")
        digests = tuple(cls._digest(value) for value in values)
        if len(digests) != len(set(digests)):
            raise ValueError("archive digest membership must not contain duplicates")
        return digests

    @staticmethod
    def _generation(value: int) -> int:
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            raise ValueError("backup_generation must be a non-negative integer")
        return value

    @staticmethod
    def _empty() -> dict[str, Any]:
        return {"version": _LEDGER_VERSION, "tenants": {}}

    def _read(self) -> dict[str, Any]:
        if not self.path.exists():
            raise _MissingExternalDeletionLedger(
                "external deletion ledger is missing; restore is blocked until it is recovered"
            )
        if self.path.is_symlink() or not self.path.is_file():
            raise RuntimeError("external deletion ledger is not a regular file")
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise RuntimeError("external deletion ledger is unreadable or malformed") from exc
        if (not isinstance(data, dict) or data.get("version") != _LEDGER_VERSION
                or not isinstance(data.get("tenants"), dict)):
            raise RuntimeError("external deletion ledger has an unsupported format")
        return data

    @staticmethod
    def _tenant_record(data: dict[str, Any], tenant: str, *, create: bool) -> dict[str, Any]:
        record = data["tenants"].get(tenant)
        if record is None and create:
            record = {"generation": 0, "all_data_generation": None, "file_deletions": {}}
            data["tenants"][tenant] = record
        if record is None:
            return {"generation": 0, "all_data_generation": None, "file_deletions": {}}
        if (not isinstance(record, dict) or isinstance(record.get("generation"), bool)
                or not isinstance(record.get("generation"), int) or record["generation"] < 0
                or not isinstance(record.get("file_deletions"), dict)):
            raise RuntimeError("external tenant deletion record is malformed")
        all_data_generation = record.get("all_data_generation")
        if all_data_generation is not None and (
            isinstance(all_data_generation, bool) or not isinstance(all_data_generation, int)
            or all_data_generation < 1 or all_data_generation > record["generation"]
        ):
            raise RuntimeError("external all-data deletion generation is malformed")
        if any(not _SHA256.fullmatch(digest) or isinstance(deleted_at, bool)
               or not isinstance(deleted_at, int) or deleted_at < 1
               or deleted_at > record["generation"]
               for digest, deleted_at in record["file_deletions"].items()):
            raise RuntimeError("external file deletion record is malformed")
        return record

    def _write(self, data: dict[str, Any]) -> None:
        encoded = (json.dumps(data, sort_keys=True, separators=(",", ":")) + "\n").encode("utf-8")
        descriptor, temporary_name = tempfile.mkstemp(prefix=f".{self.path.name}.", dir=self.path.parent)
        try:
            os.fchmod(descriptor, 0o600)
            with os.fdopen(descriptor, "wb", closefd=False) as stream:
                stream.write(encoded)
                stream.flush()
                os.fsync(stream.fileno())
            os.close(descriptor)
            os.replace(temporary_name, self.path)
            directory_fd = os.open(self.path.parent, os.O_RDONLY)
            try:
                os.fsync(directory_fd)
            finally:
                os.close(directory_fd)
        except BaseException:
            try:
                os.close(descriptor)
            except OSError:
                pass
            try:
                os.unlink(temporary_name)
            except FileNotFoundError:
                pass
            raise
