"""Caller-path storage for non-runnable v0.6 preparation manifests."""

from __future__ import annotations

import os
from pathlib import Path
import stat
import tempfile
from typing import TypeAlias

from eidos.retrieval.v06_manifest_artifact import (
    V06ManifestArtifactError,
    decode_run_manifest_artifact,
    encode_run_manifest_artifact,
)
from eidos.retrieval.v06_run_manifest import RunManifest


PathLike: TypeAlias = str | os.PathLike[str]


class V06PreparationManifestStoreError(ValueError):
    """Content-free failure while storing a preparation manifest."""

    def __init__(self, code: str) -> None:
        self.code = code
        super().__init__(code)


def write_preparation_manifest_artifact(path: PathLike, manifest: RunManifest) -> None:
    """Create a canonical artifact, or accept exact-byte replay at ``path``.

    Existing destinations are never overwritten. A differing, corrupt, or
    noncanonical destination returns a conflict and must be resolved by the
    caller; this API does not repair or remove existing files.
    """
    try:
        payload = encode_run_manifest_artifact(manifest)
    except V06ManifestArtifactError:
        raise V06PreparationManifestStoreError("PREPARATION_MANIFEST_INVALID") from None

    target = _target_path(path)
    parent = target.parent
    temporary_path: str | None = None
    try:
        if not stat.S_ISDIR(parent.stat().st_mode):
            raise OSError("PARENT_NOT_DIRECTORY")
        descriptor, temporary_path = tempfile.mkstemp(
            prefix=".v06-preparation-manifest-",
            suffix=".tmp",
            dir=parent,
        )
        with os.fdopen(descriptor, "wb") as temporary_file:
            temporary_file.write(payload)
            temporary_file.flush()
            os.fsync(temporary_file.fileno())
        try:
            os.link(temporary_path, target)
        except FileExistsError:
            try:
                existing_manifest = read_preparation_manifest_artifact(target)
            except V06PreparationManifestStoreError:
                raise V06PreparationManifestStoreError(
                    "PREPARATION_MANIFEST_CONFLICT"
                ) from None
            if existing_manifest.canonical_bytes != payload:
                raise V06PreparationManifestStoreError("PREPARATION_MANIFEST_CONFLICT")
        else:
            _fsync_directory(parent)
    except V06PreparationManifestStoreError:
        raise
    except (OSError, ValueError, TypeError):
        raise V06PreparationManifestStoreError("PREPARATION_MANIFEST_WRITE_FAILED") from None
    finally:
        if temporary_path is not None:
            try:
                os.unlink(temporary_path)
            except FileNotFoundError:
                pass
            except OSError:
                pass


def _fsync_directory(directory: Path) -> None:
    directory_flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0)
    directory_descriptor = os.open(directory, directory_flags)
    try:
        os.fsync(directory_descriptor)
    finally:
        os.close(directory_descriptor)


def read_preparation_manifest_artifact(path: PathLike) -> RunManifest:
    """Read one regular file and validate its canonical, non-runnable bytes."""
    target = _target_path(path)
    descriptor: int | None = None
    try:
        flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
        descriptor = os.open(target, flags)
        if not stat.S_ISREG(os.fstat(descriptor).st_mode):
            raise OSError("TARGET_NOT_REGULAR_FILE")
        with os.fdopen(descriptor, "rb") as artifact_file:
            descriptor = None
            payload = artifact_file.read()
    except (OSError, ValueError, TypeError):
        raise V06PreparationManifestStoreError("PREPARATION_MANIFEST_READ_FAILED") from None
    finally:
        if descriptor is not None:
            os.close(descriptor)

    try:
        return decode_run_manifest_artifact(payload)
    except V06ManifestArtifactError:
        raise V06PreparationManifestStoreError("PREPARATION_MANIFEST_INVALID") from None


def _target_path(path: PathLike) -> Path:
    if not isinstance(path, (str, os.PathLike)):
        raise V06PreparationManifestStoreError("PREPARATION_MANIFEST_PATH_INVALID")
    try:
        target = Path(path)
    except (TypeError, ValueError):
        raise V06PreparationManifestStoreError("PREPARATION_MANIFEST_PATH_INVALID") from None
    if not target.name or target.name in {".", ".."}:
        raise V06PreparationManifestStoreError("PREPARATION_MANIFEST_PATH_INVALID")
    return target
