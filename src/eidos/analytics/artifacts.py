"""Safe local publication of release-level synthetic analytics artifacts."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, timezone
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import tempfile
from types import MappingProxyType
from typing import Any


_SHA256 = re.compile(r"[0-9a-f]{64}\Z")
_VERSION = re.compile(r"[A-Za-z0-9][A-Za-z0-9._+-]{0,127}\Z")
_COMPONENT = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}\Z")
_ANALYTICS_DIMENSIONS = frozenset({"role", "locale", "time_status"})
_ANALYTICS_BUCKETS = {
    "role": frozenset({"assistant", "developer", "system", "tool", "user"}),
    "locale": frozenset({"unknown"}),
    "time_status": frozenset({"known", "unknown"}),
}
_MANIFEST_FIELDS = frozenset({
    "manifest_version", "source_release_id", "source_sha256",
    "source_manifest_sha256", "run_key", "code_revision", "transform_version", "schema_version",
    "duckdb_version", "transform_config_sha256", "parquet_sha256", "row_count",
    "dimensions",
})


class ArtifactValidationError(ValueError):
    """Raised when an artifact or its content-free manifest is invalid."""

    def __init__(self, code: str = "ANALYTICS_ARTIFACT_INVALID") -> None:
        self.code = code
        super().__init__(code)


class ArtifactConflictError(RuntimeError):
    """Raised when immutable artifact data conflicts with a prior publication."""

    def __init__(self, code: str = "ANALYTICS_ARTIFACT_CONFLICT") -> None:
        self.code = code
        super().__init__(code)


class ArtifactStorageError(RuntimeError):
    """Raised when a safe local filesystem operation fails."""

    def __init__(self, code: str = "ANALYTICS_ARTIFACT_STORAGE_FAILED") -> None:
        self.code = code
        super().__init__(code)


@dataclass(frozen=True)
class PublishedArtifact:
    """Content-free metadata and local paths for one immutable publication."""

    release_id: str
    run_key: str
    artifact_path: Path
    manifest_path: Path
    latest_success_path: Path
    source_sha256: str
    source_manifest_sha256: str
    code_revision: str
    transform_version: str
    schema_version: str
    duckdb_version: str
    transform_config_sha256: str
    parquet_sha256: str
    manifest_sha256: str
    row_count: int
    dimensions: tuple[str, ...]
    published_at: str
    manifest: Mapping[str, object]


def stage_attempt(
    root: Path,
    *,
    run_key: str,
    attempt_id: str,
    release_id: str,
    state: str = "running",
    safe_error_code: str | None = None,
) -> Path:
    """Record an attempt state without writing source or aggregate rows."""
    root_path = _validate_location(root, run_key, attempt_id, release_id)
    if state not in {"running", "failed", "cancelled", "succeeded"}:
        raise ArtifactValidationError("ATTEMPT_STATE_INVALID")
    if safe_error_code is not None and (
        not isinstance(safe_error_code, str) or not _COMPONENT.fullmatch(safe_error_code)
    ):
        raise ArtifactValidationError("ATTEMPT_ERROR_CODE_INVALID")
    path = _directory(root_path, "artifacts", "v04", "staging", run_key, attempt_id) / "attempt.json"
    _write_attempt(path, run_key, attempt_id, release_id, state, safe_error_code)
    return path


def publish_artifact(
    root: Path,
    *,
    run_key: str,
    attempt_id: str,
    release_id: str,
    parquet_path: Path,
    manifest: Mapping[str, object],
) -> PublishedArtifact:
    """Stage, validate, and atomically publish an immutable Parquet artifact.

    The manifest must describe only release-level aggregate output and its
    lineage. Its Parquet checksum is recomputed after staging before publish.
    """
    root_path = _validate_location(root, run_key, attempt_id, release_id)
    stage_directory = _directory(root_path, "artifacts", "v04", "staging", run_key, attempt_id)
    attempt_path = stage_directory / "attempt.json"
    _write_attempt(attempt_path, run_key, attempt_id, release_id, "running", None)

    try:
        safe_manifest = _validate_manifest(manifest, run_key, release_id)
        source_path = _validate_parquet_source(parquet_path)
        source_bytes = source_path.read_bytes()
        computed_checksum = _sha256(source_bytes)
        if computed_checksum != safe_manifest["parquet_sha256"]:
            raise ArtifactValidationError("PARQUET_CHECKSUM_MISMATCH")
        _validate_parquet_magic(source_bytes)

        staged_parquet = stage_directory / "aggregate.parquet"
        _write_immutable(staged_parquet, source_bytes)
        _validate_parquet_content(staged_parquet, safe_manifest, run_key, release_id)
        staged_manifest = dict(safe_manifest)
        staged_manifest_path = stage_directory / "manifest.json"
        _write_immutable(staged_manifest_path, _json_bytes(staged_manifest))
        _validate_staged(stage_directory, staged_manifest)

        published, _ = _publish_version(
            root_path, run_key, release_id, staged_manifest, source_bytes,
        )
        _advance_latest_success(published.latest_success_path, published)
        _write_attempt(
            attempt_path, run_key, attempt_id, release_id, "succeeded", None,
            parquet_sha256=published.parquet_sha256,
            manifest_sha256=published.manifest_sha256,
        )
        return published
    except ArtifactValidationError:
        _write_attempt(attempt_path, run_key, attempt_id, release_id, "failed", "ARTIFACT_VALIDATION_FAILED")
        raise
    except ArtifactConflictError:
        _write_attempt(attempt_path, run_key, attempt_id, release_id, "failed", "ARTIFACT_CONFLICT")
        raise
    except ArtifactStorageError:
        _write_attempt(attempt_path, run_key, attempt_id, release_id, "failed", "STORAGE_OPERATION_FAILED")
        raise
    except OSError:
        _write_attempt(attempt_path, run_key, attempt_id, release_id, "failed", "STORAGE_OPERATION_FAILED")
        raise ArtifactStorageError() from None


def load_published_artifact(
    root: Path, *, release_id: str, run_key: str,
) -> PublishedArtifact:
    """Load and revalidate one published artifact without reading row content."""
    root_path = _existing_root(root)
    if not isinstance(release_id, str) or not _VERSION.fullmatch(release_id):
        raise ArtifactValidationError("RELEASE_ID_INVALID")
    if not isinstance(run_key, str) or not _SHA256.fullmatch(run_key):
        raise ArtifactValidationError("RUN_KEY_INVALID")
    published_root = root_path / "artifacts" / "v04" / "published"
    target = published_root / release_id / run_key
    _assert_contained_directory_chain(root_path, target, published_root)
    manifest, parquet = _read_version(target)
    safe_manifest = _validated_published_manifest(manifest, run_key, release_id)
    _validate_parquet_content(target / "aggregate.parquet", safe_manifest, run_key, release_id)
    manifest_bytes = _read_bytes(target / "manifest.json")
    return _published_artifact(
        release_id, run_key, target, published_root / release_id / "latest-success.json",
        safe_manifest, parquet, manifest_bytes,
    )


def list_published_artifacts(
    root: Path, *, release_id: str | None = None,
) -> tuple[PublishedArtifact, ...]:
    """Enumerate only published artifacts whose manifests and bytes validate."""
    root_path = _existing_root(root)
    published_root = _existing_directory_chain(root_path, "artifacts", "v04", "published")
    if published_root is None:
        return ()
    if release_id is not None:
        if not isinstance(release_id, str) or not _VERSION.fullmatch(release_id):
            raise ArtifactValidationError("RELEASE_ID_INVALID")
        release_ids = [release_id] if _exists(published_root / release_id) else []
    else:
        release_ids = sorted(path.name for path in published_root.iterdir() if not path.name.startswith("."))
    artifacts: list[PublishedArtifact] = []
    for current_release_id in release_ids:
        release_directory = published_root / current_release_id
        if not _VERSION.fullmatch(current_release_id) or release_directory.is_symlink() or not release_directory.is_dir():
            raise ArtifactConflictError("PUBLISHED_PATH_INVALID")
        for child in sorted(release_directory.iterdir(), key=lambda item: item.name):
            if child.name.startswith(".") or child.name == "latest-success.json":
                continue
            if not _SHA256.fullmatch(child.name):
                raise ArtifactConflictError("PUBLISHED_PATH_INVALID")
            artifacts.append(load_published_artifact(
                root_path, release_id=current_release_id, run_key=child.name,
            ))
    return tuple(artifacts)


def list_attempts(
    root: Path, *, release_id: str | None = None,
) -> tuple[Mapping[str, object], ...]:
    """List validated, content-free attempt records without reading data files."""
    root_path = _existing_root(root)
    staging_root = _existing_directory_chain(root_path, "artifacts", "v04", "staging")
    if staging_root is None:
        return ()
    if release_id is not None and (
        not isinstance(release_id, str) or not _VERSION.fullmatch(release_id)
    ):
        raise ArtifactValidationError("RELEASE_ID_INVALID")
    attempts: list[dict[str, object]] = []
    for run_directory in sorted(staging_root.iterdir(), key=lambda item: item.name):
        if run_directory.name.startswith("."):
            continue
        if not _SHA256.fullmatch(run_directory.name) or run_directory.is_symlink() or not run_directory.is_dir():
            raise ArtifactConflictError("STAGING_PATH_INVALID")
        for attempt_directory in sorted(run_directory.iterdir(), key=lambda item: item.name):
            if attempt_directory.name.startswith("."):
                continue
            if (
                not _COMPONENT.fullmatch(attempt_directory.name)
                or attempt_directory.is_symlink()
                or not attempt_directory.is_dir()
            ):
                raise ArtifactConflictError("STAGING_PATH_INVALID")
            attempt_path = attempt_directory / "attempt.json"
            if not _exists(attempt_path):
                continue
            if attempt_path.is_symlink():
                raise ArtifactConflictError("STAGING_PATH_INVALID")
            record = _validate_attempt_record(_read_json(attempt_path), run_directory.name, attempt_directory.name)
            if release_id is None or record["release_id"] == release_id:
                attempts.append(record)
    attempts.sort(key=lambda record: (str(record["updated_at"]), str(record["run_key"]), str(record["attempt_id"])))
    return tuple(MappingProxyType(record) for record in attempts)


def load_latest_attempt(
    root: Path, *, release_id: str | None = None,
) -> Mapping[str, object] | None:
    """Return the most recently updated validated attempt, if one exists."""
    attempts = list_attempts(root, release_id=release_id)
    return attempts[-1] if attempts else None


def reset_incomplete_staging(root: Path, *, release_id: str | None = None) -> int:
    """Remove terminal v0.4 staging attempts without touching publications.

    Refuse reset while any matching attempt is running or has an unreadable
    state. The return value is the number of removed attempt directories.
    """
    root_path = _existing_root(root)
    if release_id is not None and (
        not isinstance(release_id, str) or not _VERSION.fullmatch(release_id)
    ):
        raise ArtifactValidationError("RELEASE_ID_INVALID")
    staging_root = _existing_directory_chain(root_path, "artifacts", "v04", "staging")
    if staging_root is None:
        return 0
    reset_lock = staging_root / ".reset.lock"
    if reset_lock.is_symlink():
        raise ArtifactConflictError("STAGING_PATH_UNSAFE")
    reset_descriptor = os.open(reset_lock, os.O_CREAT | os.O_RDWR, 0o600)
    try:
        fcntl.flock(reset_descriptor, fcntl.LOCK_EX)
        removals: list[Path] = []
        for run_directory in sorted(staging_root.iterdir(), key=lambda item: item.name):
            if run_directory.name.startswith("."):
                if run_directory.is_symlink():
                    raise ArtifactConflictError("STAGING_PATH_UNSAFE")
                continue
            if (
                not _SHA256.fullmatch(run_directory.name)
                or run_directory.is_symlink()
                or not run_directory.is_dir()
            ):
                raise ArtifactConflictError("STAGING_PATH_UNSAFE")
            for attempt_directory in sorted(run_directory.iterdir(), key=lambda item: item.name):
                if attempt_directory.is_symlink():
                    raise ArtifactConflictError("STAGING_PATH_UNSAFE")
                if attempt_directory.name.startswith("."):
                    continue
                if not _COMPONENT.fullmatch(attempt_directory.name) or not attempt_directory.is_dir():
                    raise ArtifactConflictError("STAGING_PATH_UNSAFE")
                attempt_path = attempt_directory / "attempt.json"
                if not attempt_path.is_file() or attempt_path.is_symlink():
                    raise ArtifactConflictError("ATTEMPT_STATE_UNKNOWN")
                record = _validate_attempt_record(
                    _read_json(attempt_path), run_directory.name, attempt_directory.name,
                )
                if record["state"] == "running":
                    raise ArtifactConflictError("ATTEMPT_RUNNING")
                if release_id is not None and record["release_id"] != release_id:
                    continue
                if record["state"] == "succeeded":
                    continue
                _assert_no_symlinks_below(attempt_directory)
                removals.append(attempt_directory)
        for attempt_directory in removals:
            shutil.rmtree(attempt_directory)
        return len(removals)
    finally:
        fcntl.flock(reset_descriptor, fcntl.LOCK_UN)
        os.close(reset_descriptor)


def _validate_manifest(
    value: Mapping[str, object], run_key: str, release_id: str,
) -> dict[str, object]:
    if not isinstance(value, Mapping) or set(value) != _MANIFEST_FIELDS:
        raise ArtifactValidationError("MANIFEST_SCHEMA_INVALID")
    if (
        isinstance(value.get("manifest_version"), bool)
        or value.get("manifest_version") != 1
        or value.get("source_release_id") != release_id
        or value.get("run_key") != run_key
    ):
        raise ArtifactValidationError("MANIFEST_LINEAGE_MISMATCH")
    for key in (
        "source_sha256", "source_manifest_sha256", "parquet_sha256",
        "transform_config_sha256",
    ):
        item = value.get(key)
        if not isinstance(item, str) or not _SHA256.fullmatch(item):
            raise ArtifactValidationError("MANIFEST_CHECKSUM_INVALID")
    for key in ("transform_version", "schema_version", "duckdb_version"):
        item = value.get(key)
        if not isinstance(item, str) or not _VERSION.fullmatch(item):
            raise ArtifactValidationError("MANIFEST_VERSION_INVALID")
    code_revision = value.get("code_revision")
    if not isinstance(code_revision, str) or not re.fullmatch(r"[0-9a-f]{7,64}", code_revision):
        raise ArtifactValidationError("MANIFEST_CODE_REVISION_INVALID")
    row_count = value.get("row_count")
    dimensions = value.get("dimensions")
    if (
        not isinstance(row_count, int) or isinstance(row_count, bool) or row_count < 0
        or not isinstance(dimensions, list)
        or any(not isinstance(item, str) or item not in _ANALYTICS_DIMENSIONS for item in dimensions)
        or len(dimensions) != len(set(dimensions))
    ):
        raise ArtifactValidationError("MANIFEST_AGGREGATE_METADATA_INVALID")
    expected_run_key = _derive_run_key(value)
    if run_key != expected_run_key:
        raise ArtifactValidationError("RUN_KEY_MISMATCH")
    return {key: list(dimensions) if key == "dimensions" else value[key] for key in _MANIFEST_FIELDS}


def _derive_run_key(manifest: Mapping[str, object]) -> str:
    identity = [
        manifest["source_release_id"],
        manifest["source_sha256"],
        manifest["source_manifest_sha256"],
        manifest["code_revision"],
        manifest["transform_version"],
        manifest["schema_version"],
        manifest["duckdb_version"],
        manifest["transform_config_sha256"],
    ]
    return _sha256(_json_bytes(identity))


def _validate_parquet_source(path: Path) -> Path:
    if not isinstance(path, Path) or path.is_symlink() or not path.is_file():
        raise ArtifactValidationError("PARQUET_PATH_INVALID")
    try:
        return path.resolve(strict=True)
    except OSError:
        raise ArtifactValidationError("PARQUET_PATH_INVALID") from None


def _validate_parquet_magic(data: bytes) -> None:
    if len(data) < 8 or data[:4] != b"PAR1" or data[-4:] != b"PAR1":
        raise ArtifactValidationError("PARQUET_FORMAT_INVALID")


def _validate_parquet_content(
    path: Path, manifest: Mapping[str, object], run_key: str, release_id: str,
) -> None:
    try:
        import duckdb
    except ImportError:
        raise ArtifactValidationError("DUCKDB_VALIDATION_UNAVAILABLE") from None
    expected_types = {
        "source_release_id": "VARCHAR",
        "source_sha256": "VARCHAR",
        "run_key": "VARCHAR",
        "transform_version": "VARCHAR",
        "schema_version": "VARCHAR",
        "dimension": "VARCHAR",
        "bucket": "VARCHAR",
        "record_count": "UBIGINT",
        "denominator": "UBIGINT",
    }
    try:
        connection = duckdb.connect(database=":memory:")
        relation = connection.read_parquet(str(path))
        if dict(zip(relation.columns, (str(value).upper() for value in relation.types))) != expected_types:
            raise ArtifactValidationError("PARQUET_SCHEMA_MISMATCH")
        rows = relation.fetchall()
    except ArtifactValidationError:
        raise
    except Exception:
        raise ArtifactValidationError("PARQUET_CONTENT_INVALID") from None
    finally:
        if "connection" in locals():
            connection.close()

    _validate_parquet_rows(rows, manifest, run_key, release_id, expected_types)


def _validate_parquet_rows(
    rows: list[tuple[object, ...]],
    manifest: Mapping[str, object],
    run_key: str,
    release_id: str,
    expected_types: Mapping[str, str],
) -> None:
    """Validate decoded rows against the pinned aggregate contract."""
    if len(rows) != manifest["row_count"]:
        raise ArtifactValidationError("PARQUET_ROW_COUNT_MISMATCH")
    keys: set[tuple[str, str, str]] = set()
    counts_by_dimension: dict[str, int] = {}
    denominator_by_dimension: dict[str, int] = {}
    dimensions: set[str] = set()
    ordered_keys: list[tuple[str, str, str]] = []
    for row in rows:
        if len(row) != len(expected_types) or any(value is None for value in row):
            raise ArtifactValidationError("PARQUET_NULL_OR_SHAPE_INVALID")
        source_id, source_hash, stored_run, transform, schema, dimension, bucket, count, denominator = row
        if (
            source_id != release_id or source_hash != manifest["source_sha256"]
            or stored_run != run_key or transform != manifest["transform_version"]
            or schema != manifest["schema_version"]
            or not isinstance(dimension, str) or dimension not in _ANALYTICS_DIMENSIONS
            or not isinstance(bucket, str) or bucket not in _ANALYTICS_BUCKETS[dimension]
            or not isinstance(count, int) or count < 0
            or not isinstance(denominator, int) or denominator < 0
        ):
            raise ArtifactValidationError("PARQUET_LINEAGE_OR_COUNT_INVALID")
        key = (source_id, dimension, bucket)
        if key in keys:
            raise ArtifactValidationError("PARQUET_AGGREGATE_KEY_DUPLICATE")
        keys.add(key)
        ordered_keys.append(key)
        dimensions.add(dimension)
        counts_by_dimension[dimension] = counts_by_dimension.get(dimension, 0) + count
        if dimension in denominator_by_dimension and denominator_by_dimension[dimension] != denominator:
            raise ArtifactValidationError("PARQUET_DENOMINATOR_MISMATCH")
        denominator_by_dimension[dimension] = denominator
    if ordered_keys != sorted(ordered_keys):
        raise ArtifactValidationError("PARQUET_ORDER_INVALID")
    if any(counts_by_dimension[dimension] != denominator_by_dimension[dimension] for dimension in dimensions):
        raise ArtifactValidationError("PARQUET_DENOMINATOR_MISMATCH")
    if sorted(dimensions) != manifest["dimensions"]:
        raise ArtifactValidationError("PARQUET_DIMENSIONS_MISMATCH")


def _publish_version(
    root: Path,
    run_key: str,
    release_id: str,
    manifest: dict[str, object],
    parquet_bytes: bytes,
) -> tuple[PublishedArtifact, bool]:
    release_directory = _directory(root, "artifacts", "v04", "published", release_id)
    target = release_directory / run_key
    published_at = _utc_now()
    manifest = dict(manifest)
    manifest["published_at"] = published_at
    manifest_bytes = _json_bytes(manifest)
    manifest_sha256 = _sha256(manifest_bytes)
    parquet_sha256 = str(manifest["parquet_sha256"])

    if _exists(target):
        stored_manifest, stored_parquet = _read_version(target)
        if _identity(stored_manifest) != _identity(manifest) or stored_parquet != parquet_bytes:
            raise ArtifactConflictError("RUN_KEY_OUTPUT_CONFLICT")
        manifest = stored_manifest
        manifest_bytes = _json_bytes(manifest)
        manifest_sha256 = _sha256(manifest_bytes)
        published_at = str(manifest["published_at"])
        created = False
    else:
        temporary = Path(tempfile.mkdtemp(prefix=".publish-", dir=release_directory))
        try:
            _write_immutable(temporary / "aggregate.parquet", parquet_bytes)
            _write_immutable(temporary / "manifest.json", manifest_bytes)
            _fsync_directory(temporary)
            try:
                os.rename(temporary, target)
                _fsync_directory(release_directory)
            except OSError:
                if not _exists(target):
                    raise
                stored_manifest, stored_parquet = _read_version(target)
                if (
                    _identity(stored_manifest) != _identity(manifest)
                    or stored_parquet != parquet_bytes
                ):
                    raise ArtifactConflictError("RUN_KEY_OUTPUT_CONFLICT") from None
                manifest = stored_manifest
                manifest_bytes = _json_bytes(manifest)
                manifest_sha256 = _sha256(manifest_bytes)
                published_at = str(manifest["published_at"])
                created = False
            else:
                created = True
        finally:
            if _exists(temporary):
                shutil.rmtree(temporary, ignore_errors=True)

    return _published_artifact(
        release_id, run_key, target, release_directory / "latest-success.json",
        manifest, (target / "aggregate.parquet").read_bytes(), manifest_bytes,
    ), created


def _advance_latest_success(pointer_path: Path, artifact: PublishedArtifact) -> None:
    pointer = _latest_pointer_payload(artifact)
    lock_path = pointer_path.parent / ".latest-success.lock"
    if lock_path.is_symlink():
        raise ArtifactConflictError("ARTIFACT_PATH_UNSAFE")
    descriptor = os.open(lock_path, os.O_CREAT | os.O_RDWR, 0o600)
    try:
        fcntl.flock(descriptor, fcntl.LOCK_EX)
        if not _exists(pointer_path):
            _atomic_write(pointer_path, _json_bytes(pointer))
            return
        current = _read_json(pointer_path)
        current_artifact = _validate_latest_pointer(pointer_path, current)
        if artifact.published_at > current_artifact.published_at:
            _atomic_write(pointer_path, _json_bytes(pointer))
    finally:
        fcntl.flock(descriptor, fcntl.LOCK_UN)
        os.close(descriptor)


def _latest_pointer_payload(artifact: PublishedArtifact) -> dict[str, object]:
    manifest = artifact.manifest
    return {
        "pointer_version": 1,
        "source_release_id": artifact.release_id,
        "run_key": artifact.run_key,
        "schema_version": manifest["schema_version"],
        "transform_version": manifest["transform_version"],
        "duckdb_version": manifest["duckdb_version"],
        "parquet_sha256": artifact.parquet_sha256,
        "manifest_sha256": artifact.manifest_sha256,
        "row_count": artifact.row_count,
        "dimensions": list(artifact.dimensions),
        "published_at": artifact.published_at,
    }


def _validate_latest_pointer(pointer_path: Path, value: object) -> PublishedArtifact:
    fields = {
        "pointer_version", "source_release_id", "run_key", "schema_version",
        "transform_version", "duckdb_version", "parquet_sha256", "manifest_sha256",
        "row_count", "dimensions", "published_at",
    }
    if (
        not isinstance(value, dict)
        or set(value) != fields
        or isinstance(value.get("pointer_version"), bool)
        or value.get("pointer_version") != 1
    ):
        raise ArtifactConflictError("LATEST_POINTER_INVALID")
    release_id = value.get("source_release_id")
    run_key = value.get("run_key")
    if (
        not isinstance(release_id, str) or not _VERSION.fullmatch(release_id)
        or not isinstance(run_key, str) or not _SHA256.fullmatch(run_key)
    ):
        raise ArtifactConflictError("LATEST_POINTER_INVALID")
    try:
        root = pointer_path.parents[4]
        artifact = load_published_artifact(root, release_id=release_id, run_key=run_key)
    except (ArtifactValidationError, ArtifactConflictError):
        raise ArtifactConflictError("LATEST_POINTER_INVALID") from None
    if value != _latest_pointer_payload(artifact):
        raise ArtifactConflictError("LATEST_POINTER_INVALID")
    return artifact


def _read_version(directory: Path) -> tuple[dict[str, Any], bytes]:
    if directory.is_symlink() or not directory.is_dir():
        raise ArtifactConflictError("PUBLISHED_PATH_INVALID")
    manifest = _read_json(directory / "manifest.json")
    parquet = _read_bytes(directory / "aggregate.parquet")
    if (
        not isinstance(manifest, dict)
        or set(manifest) != _MANIFEST_FIELDS | {"published_at"}
        or not isinstance(manifest.get("published_at"), str)
        or not isinstance(manifest.get("parquet_sha256"), str)
        or _sha256(parquet) != manifest["parquet_sha256"]
    ):
        raise ArtifactConflictError("PUBLISHED_CHECKSUM_INVALID")
    _validate_parquet_magic(parquet)
    try:
        safe_manifest = _validated_published_manifest(
            manifest, str(manifest.get("run_key")), str(manifest.get("source_release_id")),
        )
    except ArtifactValidationError:
        raise ArtifactConflictError("PUBLISHED_MANIFEST_INVALID") from None
    if _read_bytes(directory / "manifest.json") != _json_bytes(safe_manifest):
        raise ArtifactConflictError("PUBLISHED_MANIFEST_INVALID")
    return safe_manifest, parquet


def _validated_published_manifest(
    manifest: Mapping[str, object], run_key: str, release_id: str,
) -> dict[str, object]:
    if set(manifest) != _MANIFEST_FIELDS | {"published_at"}:
        raise ArtifactValidationError("MANIFEST_SCHEMA_INVALID")
    published_at = manifest.get("published_at")
    if not isinstance(published_at, str):
        raise ArtifactValidationError("MANIFEST_PUBLICATION_TIME_INVALID")
    safe = _validate_manifest(
        {key: manifest[key] for key in _MANIFEST_FIELDS}, run_key, release_id,
    )
    safe["published_at"] = published_at
    return safe


def _published_artifact(
    release_id: str,
    run_key: str,
    target: Path,
    latest_success_path: Path,
    manifest: Mapping[str, object],
    parquet_bytes: bytes,
    manifest_bytes: bytes,
) -> PublishedArtifact:
    immutable_manifest = dict(manifest)
    immutable_manifest["dimensions"] = tuple(manifest["dimensions"])
    safe_manifest = MappingProxyType(immutable_manifest)
    return PublishedArtifact(
        release_id=release_id,
        run_key=run_key,
        artifact_path=target / "aggregate.parquet",
        manifest_path=target / "manifest.json",
        latest_success_path=latest_success_path,
        source_sha256=str(manifest["source_sha256"]),
        source_manifest_sha256=str(manifest["source_manifest_sha256"]),
        code_revision=str(manifest["code_revision"]),
        transform_version=str(manifest["transform_version"]),
        schema_version=str(manifest["schema_version"]),
        duckdb_version=str(manifest["duckdb_version"]),
        transform_config_sha256=str(manifest["transform_config_sha256"]),
        parquet_sha256=_sha256(parquet_bytes),
        manifest_sha256=_sha256(manifest_bytes),
        row_count=int(manifest["row_count"]),
        dimensions=tuple(manifest["dimensions"]),
        published_at=str(manifest["published_at"]),
        manifest=safe_manifest,
    )


def _existing_root(root: Path) -> Path:
    if not isinstance(root, Path) or not root.is_absolute():
        raise ArtifactValidationError("ARTIFACT_ROOT_INVALID")
    try:
        if root.absolute() != root.resolve(strict=False):
            raise ArtifactValidationError("ARTIFACT_ROOT_INVALID")
    except OSError:
        raise ArtifactValidationError("ARTIFACT_ROOT_INVALID") from None
    if root.is_symlink():
        raise ArtifactConflictError("ARTIFACT_PATH_UNSAFE")
    if root.exists() and not root.is_dir():
        raise ArtifactValidationError("ARTIFACT_ROOT_INVALID")
    try:
        return root.resolve(strict=False)
    except OSError:
        raise ArtifactValidationError("ARTIFACT_ROOT_INVALID") from None


def _assert_contained_directory_chain(root: Path, target: Path, published_root: Path) -> None:
    current = root
    for part in ("artifacts", "v04", "published", target.parent.name, target.name):
        current = current / part
        if current.is_symlink():
            raise ArtifactConflictError("PUBLISHED_PATH_UNSAFE")
        if not current.is_dir():
            raise ArtifactValidationError("PUBLISHED_ARTIFACT_NOT_FOUND")
    try:
        resolved_base = published_root.resolve(strict=True)
        resolved_target = target.resolve(strict=True)
        resolved_target.relative_to(resolved_base)
    except (OSError, ValueError):
        raise ArtifactConflictError("PUBLISHED_PATH_UNSAFE") from None


def _existing_directory_chain(root: Path, *parts: str) -> Path | None:
    current = root
    for part in parts:
        current = current / part
        if current.is_symlink():
            raise ArtifactConflictError("ARTIFACT_PATH_UNSAFE")
        if not current.exists():
            return None
        if not current.is_dir():
            raise ArtifactConflictError("ARTIFACT_PATH_UNSAFE")
    try:
        current.resolve(strict=True).relative_to(root.resolve(strict=True))
    except (OSError, ValueError):
        raise ArtifactConflictError("ARTIFACT_PATH_UNSAFE") from None
    return current


def _assert_no_symlinks_below(directory: Path) -> None:
    for current, child_directories, filenames in os.walk(directory, followlinks=False):
        parent = Path(current)
        for name in (*child_directories, *filenames):
            if (parent / name).is_symlink():
                raise ArtifactConflictError("STAGING_PATH_UNSAFE")


def _identity(manifest: Mapping[str, object]) -> dict[str, object]:
    return {key: manifest.get(key) for key in _MANIFEST_FIELDS}


def _validate_staged(directory: Path, manifest: dict[str, object]) -> None:
    parquet = _read_bytes(directory / "aggregate.parquet")
    if _sha256(parquet) != manifest["parquet_sha256"]:
        raise ArtifactConflictError("STAGED_CHECKSUM_INVALID")
    if _read_json(directory / "manifest.json") != manifest:
        raise ArtifactConflictError("STAGED_MANIFEST_INVALID")


def _write_attempt(
    path: Path, run_key: str, attempt_id: str, release_id: str,
    state: str, safe_error_code: str | None,
    *, parquet_sha256: str | None = None, manifest_sha256: str | None = None,
) -> None:
    reset_lock = path.parent.parent.parent / ".reset.lock"
    if reset_lock.is_symlink():
        raise ArtifactConflictError("ARTIFACT_PATH_UNSAFE")
    reset_descriptor = os.open(reset_lock, os.O_CREAT | os.O_RDWR, 0o600)
    try:
        fcntl.flock(reset_descriptor, fcntl.LOCK_EX)
        lock_path = path.parent / ".attempt.lock"
        if lock_path.is_symlink():
            raise ArtifactConflictError("ARTIFACT_PATH_UNSAFE")
        descriptor = os.open(lock_path, os.O_CREAT | os.O_RDWR, 0o600)
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX)
            now = _utc_now()
            existing: dict[str, object] | None = None
            if _exists(path):
                existing = _validate_attempt_record(_read_json(path), run_key, attempt_id)
                if existing["release_id"] != release_id:
                    raise ArtifactConflictError("ATTEMPT_ID_CONFLICT")
                old_state = existing["state"]
                if old_state in {"succeeded", "failed", "cancelled"}:
                    if state == "running" and old_state == "succeeded":
                        return
                    if (
                        state == old_state
                        and existing["safe_error_code"] == safe_error_code
                        and existing["parquet_sha256"] == parquet_sha256
                        and existing["manifest_sha256"] == manifest_sha256
                    ):
                        return
                    raise ArtifactConflictError("ATTEMPT_ALREADY_TERMINAL")
            started_at = str(existing["started_at"]) if existing is not None else now
            finished_at = now if state in {"succeeded", "failed", "cancelled"} else None
            _atomic_write(path, _json_bytes({
                "attempt_id": attempt_id,
                "release_id": release_id,
                "run_key": run_key,
                "state": state,
                "safe_error_code": safe_error_code,
                "parquet_sha256": parquet_sha256,
                "manifest_sha256": manifest_sha256,
                "started_at": started_at,
                "updated_at": now,
                "finished_at": finished_at,
            }))
        finally:
            fcntl.flock(descriptor, fcntl.LOCK_UN)
            os.close(descriptor)
    finally:
        fcntl.flock(reset_descriptor, fcntl.LOCK_UN)
        os.close(reset_descriptor)


def _validate_attempt_record(value: object, run_key: str, attempt_id: str) -> dict[str, object]:
    fields = {
        "attempt_id", "release_id", "run_key", "state", "safe_error_code",
        "parquet_sha256", "manifest_sha256", "started_at", "updated_at", "finished_at",
    }
    if not isinstance(value, dict) or set(value) != fields:
        raise ArtifactConflictError("ATTEMPT_RECORD_INVALID")
    release_id = value.get("release_id")
    if (
        value.get("attempt_id") != attempt_id
        or value.get("run_key") != run_key
        or not isinstance(release_id, str)
        or not _VERSION.fullmatch(release_id)
        or value.get("state") not in {"running", "succeeded", "failed", "cancelled"}
    ):
        raise ArtifactConflictError("ATTEMPT_RECORD_INVALID")
    error_code = value.get("safe_error_code")
    if error_code is not None and (not isinstance(error_code, str) or not _COMPONENT.fullmatch(error_code)):
        raise ArtifactConflictError("ATTEMPT_RECORD_INVALID")
    for key in ("parquet_sha256", "manifest_sha256"):
        checksum = value.get(key)
        if checksum is not None and (not isinstance(checksum, str) or not _SHA256.fullmatch(checksum)):
            raise ArtifactConflictError("ATTEMPT_RECORD_INVALID")
    for key in ("started_at", "updated_at", "finished_at"):
        timestamp_value = value.get(key)
        if key == "finished_at" and timestamp_value is None:
            continue
        if not isinstance(timestamp_value, str):
            raise ArtifactConflictError("ATTEMPT_RECORD_INVALID")
        try:
            timestamp = datetime.fromisoformat(timestamp_value.replace("Z", "+00:00"))
        except ValueError:
            raise ArtifactConflictError("ATTEMPT_RECORD_INVALID") from None
        if timestamp.tzinfo is None:
            raise ArtifactConflictError("ATTEMPT_RECORD_INVALID")
    is_terminal = value["state"] in {"succeeded", "failed", "cancelled"}
    if is_terminal != (value["finished_at"] is not None):
        raise ArtifactConflictError("ATTEMPT_RECORD_INVALID")
    return dict(value)


def _validate_location(root: Path, run_key: str, attempt_id: str, release_id: str) -> Path:
    if not isinstance(root, Path) or not root.is_absolute():
        raise ArtifactValidationError("ARTIFACT_ROOT_INVALID")
    if not isinstance(run_key, str) or not _SHA256.fullmatch(run_key):
        raise ArtifactValidationError("RUN_KEY_INVALID")
    if not isinstance(attempt_id, str) or not _COMPONENT.fullmatch(attempt_id):
        raise ArtifactValidationError("ATTEMPT_ID_INVALID")
    if not isinstance(release_id, str) or not _VERSION.fullmatch(release_id):
        raise ArtifactValidationError("RELEASE_ID_INVALID")
    try:
        if root.absolute() != root.resolve(strict=False):
            raise ArtifactValidationError("ARTIFACT_ROOT_INVALID")
    except OSError:
        raise ArtifactValidationError("ARTIFACT_ROOT_INVALID") from None
    if root.is_symlink():
        raise ArtifactValidationError("ARTIFACT_ROOT_INVALID")
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    if not root.is_dir():
        raise ArtifactValidationError("ARTIFACT_ROOT_INVALID")
    return root.resolve()


def _directory(root: Path, *parts: str) -> Path:
    current = root
    for part in parts:
        current = current / part
        if current.exists() or current.is_symlink():
            if current.is_symlink() or not current.is_dir():
                raise ArtifactConflictError("ARTIFACT_PATH_UNSAFE")
        else:
            current.mkdir(mode=0o700)
    return current


def _exists(path: Path) -> bool:
    return path.exists() or path.is_symlink()


def _write_immutable(path: Path, data: bytes) -> None:
    if path.is_symlink():
        raise ArtifactConflictError("ARTIFACT_PATH_UNSAFE")
    if path.exists():
        if not path.is_file() or _read_bytes(path) != data:
            raise ArtifactConflictError("IMMUTABLE_ARTIFACT_CONFLICT")
        return
    try:
        descriptor = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    except FileExistsError:
        if path.is_symlink() or not path.is_file() or _read_bytes(path) != data:
            raise ArtifactConflictError("IMMUTABLE_ARTIFACT_CONFLICT") from None
        return
    with os.fdopen(descriptor, "wb") as stream:
        stream.write(data)
        stream.flush()
        os.fsync(stream.fileno())
    _fsync_directory(path.parent)


def _atomic_write(path: Path, data: bytes) -> None:
    if path.is_symlink():
        raise ArtifactConflictError("ARTIFACT_PATH_UNSAFE")
    descriptor, name = tempfile.mkstemp(prefix=".tmp-", dir=path.parent)
    temporary = Path(name)
    try:
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
        _fsync_directory(path.parent)
    finally:
        if temporary.exists():
            temporary.unlink()


def _read_bytes(path: Path) -> bytes:
    if path.is_symlink() or not path.is_file():
        raise ArtifactConflictError("ARTIFACT_FILE_INVALID")
    try:
        return path.read_bytes()
    except OSError:
        raise ArtifactStorageError() from None


def _read_json(path: Path) -> Any:
    try:
        return json.loads(_read_bytes(path))
    except (json.JSONDecodeError, UnicodeDecodeError):
        raise ArtifactConflictError("ARTIFACT_JSON_INVALID") from None


def _json_bytes(value: object) -> bytes:
    try:
        return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False).encode("utf-8")
    except (TypeError, ValueError, UnicodeEncodeError):
        raise ArtifactValidationError("ARTIFACT_METADATA_INVALID") from None


def _sha256(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="microseconds").replace("+00:00", "Z")


def _fsync_directory(path: Path) -> None:
    descriptor = os.open(path, os.O_RDONLY)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)
