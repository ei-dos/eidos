"""Content-free, atomic publication for local synthetic batch artifacts."""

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
from typing import Any


_ARTIFACT_FIELDS = frozenset({
    "artifact_schema_version", "release_id", "source_sha256", "record_count",
    "messages_by_role", "messages_by_locale", "messages_by_time_status",
})
_PROVENANCE_REQUIRED = frozenset({
    "artifact_schema_version", "code_revision", "config_sha256",
    "source_sha256", "transform_version",
})
_PROVENANCE_ALLOWED = _PROVENANCE_REQUIRED | frozenset({
    "airflow_version", "manifest_version", "python_version", "record_schema", "release_kind",
})
_ROLE_BUCKETS = frozenset({"assistant", "developer", "system", "tool", "unknown", "user"})
_SAFE_ERROR_CATEGORIES = frozenset({
    "artifact_conflict", "artifact_validation", "attempt_cancelled", "storage_error",
})
_SHA256_PATTERN = re.compile(r"[0-9a-f]{64}\Z")
_VERSION_PATTERN = re.compile(r"[A-Za-z0-9][A-Za-z0-9._+-]{0,127}\Z")
_REVISION_PATTERN = re.compile(r"[0-9a-f]{7,64}\Z")
_COMPONENT_PATTERN = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:+@-]{0,127}\Z")
_LOCALE_PATTERN = re.compile(r"[A-Za-z]{2,3}(?:-[A-Za-z0-9]{2,8})*\Z")


class ArtifactValidationError(ValueError):
    """An invalid artifact or unsafe content-free metadata value."""

    def __init__(self, code: str = "ARTIFACT_INVALID") -> None:
        self.code = code
        super().__init__(code)


class ArtifactConflictError(RuntimeError):
    """An attempt, run key, or pointer conflicts with immutable stored data."""

    def __init__(self, code: str = "ARTIFACT_CONFLICT") -> None:
        self.code = code
        super().__init__(code)


class ArtifactStorageError(RuntimeError):
    """A local filesystem operation failed without exposing source content."""

    def __init__(self, code: str = "ARTIFACT_STORAGE_FAILED") -> None:
        self.code = code
        super().__init__(code)


@dataclass(frozen=True)
class PublishedArtifact:
    """Published paths, schema versions, and checksums only."""

    release_id: str
    run_key: str
    artifact_version: str
    artifact_schema_version: str
    published_at: str
    artifact_path: Path
    manifest_path: Path
    latest_success_path: Path
    artifact_sha256: str
    artifact_checksum: str
    manifest_sha256: str


def stage_attempt(
    root: Path,
    *,
    run_key: str,
    attempt_id: str,
    release_id: str,
    state: str = "running",
    safe_error_category: str | None = None,
) -> Path:
    """Record a running, failed, or cancelled attempt without publishing it."""
    root_path, run_key, attempt_id, release_id = _validated_location(
        root, run_key, attempt_id, release_id,
    )
    if state not in {"running", "failed", "cancelled"}:
        raise ArtifactValidationError("ATTEMPT_STATE_INVALID")
    if state == "running":
        if safe_error_category is not None:
            raise ArtifactValidationError("ATTEMPT_ERROR_CATEGORY_INVALID")
    elif safe_error_category not in _SAFE_ERROR_CATEGORIES:
        raise ArtifactValidationError("ATTEMPT_ERROR_CATEGORY_INVALID")
    stage_directory = _directory(root_path, "artifacts", "v03", "staging", run_key, attempt_id)
    attempt_path = stage_directory / "attempt.json"
    _record_attempt_state(
        attempt_path,
        run_key=run_key,
        attempt_id=attempt_id,
        release_id=release_id,
        state=state,
        safe_error_category=safe_error_category,
    )
    return attempt_path


def publish_artifact(
    root: Path,
    *,
    run_key: str,
    attempt_id: str,
    release_id: str,
    artifact: Mapping[str, object],
    provenance: Mapping[str, str],
) -> PublishedArtifact:
    """Validate, stage, publish, and atomically advance a release pointer.

    The run key names immutable output. Reusing it with identical content is
    idempotent; reusing it with different content fails without changing the
    latest-success pointer.
    """
    root_path, run_key, attempt_id, release_id = _validated_location(
        root, run_key, attempt_id, release_id,
    )
    stage_directory = _directory(root_path, "artifacts", "v03", "staging", run_key, attempt_id)
    attempt_path = stage_directory / "attempt.json"
    _record_attempt_state(
        attempt_path, run_key=run_key, attempt_id=attempt_id,
        release_id=release_id, state="running", safe_error_category=None,
    )
    try:
        safe_artifact = _validate_artifact(artifact, release_id)
        safe_provenance = _validate_provenance(provenance, safe_artifact)
        if run_key != _derive_run_key(release_id, safe_artifact, safe_provenance):
            raise ArtifactValidationError("RUN_KEY_MISMATCH")
    except ArtifactValidationError:
        _record_attempt_state(
            attempt_path, run_key=run_key, attempt_id=attempt_id,
            release_id=release_id, state="failed", safe_error_category="artifact_validation",
        )
        raise

    artifact_bytes = _canonical_json(safe_artifact)
    artifact_sha256 = _sha256(artifact_bytes)
    staged_manifest = {
        "manifest_schema_version": 1,
        "release_id": release_id,
        "run_key": run_key,
        "attempt_id": attempt_id,
        "artifact_schema_version": safe_artifact["artifact_schema_version"],
        "source_sha256": safe_artifact["source_sha256"],
        "artifact_sha256": artifact_sha256,
        "provenance": safe_provenance,
    }
    staged_manifest_bytes = _canonical_json(staged_manifest)
    try:
        _write_immutable(stage_directory / "artifact.json", artifact_bytes)
        _write_immutable(stage_directory / "manifest.json", staged_manifest_bytes)
        _validate_staged_attempt(stage_directory, staged_manifest, artifact_bytes)
        published = _publish_version(
            root_path, release_id, run_key, attempt_id, safe_artifact,
            safe_provenance, artifact_bytes, artifact_sha256,
        )
        _record_attempt_state(
            attempt_path, run_key=run_key, attempt_id=attempt_id,
            release_id=release_id, state="succeeded", safe_error_category=None,
            artifact_sha256=published.artifact_sha256,
            manifest_sha256=published.manifest_sha256,
        )
        return published
    except ArtifactConflictError:
        _record_attempt_state(
            attempt_path, run_key=run_key, attempt_id=attempt_id,
            release_id=release_id, state="failed", safe_error_category="artifact_conflict",
        )
        raise
    except OSError:
        _record_attempt_state(
            attempt_path, run_key=run_key, attempt_id=attempt_id,
            release_id=release_id, state="failed", safe_error_category="storage_error",
        )
        raise ArtifactStorageError() from None


def _publish_version(
    root: Path,
    release_id: str,
    run_key: str,
    attempt_id: str,
    artifact: dict[str, object],
    provenance: dict[str, str],
    artifact_bytes: bytes,
    artifact_sha256: str,
) -> PublishedArtifact:
    release_directory = _directory(root, "artifacts", "v03", "published", release_id)
    target_directory = release_directory / run_key
    published_at = _utc_now()
    manifest = {
        "manifest_schema_version": 1,
        "release_id": release_id,
        "run_key": run_key,
        "attempt_id": attempt_id,
        "artifact_schema_version": artifact["artifact_schema_version"],
        "source_sha256": artifact["source_sha256"],
        "artifact_sha256": artifact_sha256,
        "provenance": provenance,
        "published_at": published_at,
    }
    manifest_bytes = _canonical_json(manifest)
    manifest_sha256 = _sha256(manifest_bytes)

    if _path_exists(target_directory):
        if target_directory.is_symlink() or not target_directory.is_dir():
            raise ArtifactConflictError()
        stored_artifact, stored_manifest = _read_published(target_directory)
        if stored_artifact != artifact_bytes or not _same_run_identity(
            stored_manifest, release_id, run_key, artifact, provenance, artifact_sha256,
        ):
            raise ArtifactConflictError("RUN_KEY_OUTPUT_CONFLICT")
        manifest_bytes = _canonical_json(stored_manifest)
        manifest_sha256 = _sha256(manifest_bytes)
        published_at = stored_manifest["published_at"]
    else:
        temporary_directory = Path(tempfile.mkdtemp(prefix=".publish-", dir=release_directory))
        try:
            _write_immutable(temporary_directory / "artifact.json", artifact_bytes)
            _write_immutable(temporary_directory / "manifest.json", manifest_bytes)
            _fsync_directory(temporary_directory)
            try:
                os.rename(temporary_directory, target_directory)
                _fsync_directory(release_directory)
            except OSError:
                if not _path_exists(target_directory):
                    raise
                if target_directory.is_symlink() or not target_directory.is_dir():
                    raise ArtifactConflictError() from None
                stored_artifact, stored_manifest = _read_published(target_directory)
                if stored_artifact != artifact_bytes or not _same_run_identity(
                    stored_manifest, release_id, run_key, artifact, provenance, artifact_sha256,
                ):
                    raise ArtifactConflictError("RUN_KEY_OUTPUT_CONFLICT") from None
                manifest_bytes = _canonical_json(stored_manifest)
                manifest_sha256 = _sha256(manifest_bytes)
                published_at = stored_manifest["published_at"]
        finally:
            if _path_exists(temporary_directory):
                shutil.rmtree(temporary_directory, ignore_errors=True)

    latest_success_path = release_directory / "latest-success.json"
    pointer = {
        "pointer_schema_version": 1,
        "release_id": release_id,
        "run_key": run_key,
        "artifact_schema_version": artifact["artifact_schema_version"],
        "artifact_sha256": artifact_sha256,
        "manifest_sha256": manifest_sha256,
        "published_at": published_at,
    }
    _update_latest_pointer(release_directory, latest_success_path, pointer)
    return PublishedArtifact(
        release_id=release_id,
        run_key=run_key,
        artifact_version=run_key,
        artifact_schema_version=str(artifact["artifact_schema_version"]),
        published_at=published_at,
        artifact_path=target_directory / "artifact.json",
        manifest_path=target_directory / "manifest.json",
        latest_success_path=latest_success_path,
        artifact_sha256=artifact_sha256,
        artifact_checksum=artifact_sha256,
        manifest_sha256=manifest_sha256,
    )


def _validate_artifact(artifact: Mapping[str, object], release_id: str) -> dict[str, object]:
    if not isinstance(artifact, Mapping) or set(artifact) != _ARTIFACT_FIELDS:
        raise ArtifactValidationError("ARTIFACT_SCHEMA_INVALID")
    schema_version = artifact.get("artifact_schema_version")
    source_sha256 = artifact.get("source_sha256")
    record_count = artifact.get("record_count")
    if (
        not isinstance(schema_version, str) or not _VERSION_PATTERN.fullmatch(schema_version)
        or artifact.get("release_id") != release_id
        or not isinstance(source_sha256, str) or not _SHA256_PATTERN.fullmatch(source_sha256)
        or not isinstance(record_count, int) or isinstance(record_count, bool) or record_count < 0
    ):
        raise ArtifactValidationError("ARTIFACT_METADATA_INVALID")
    roles = _validate_count_map(artifact.get("messages_by_role"), _ROLE_BUCKETS)
    locales = _validate_count_map(artifact.get("messages_by_locale"), None, locale_keys=True)
    times = _validate_count_map(artifact.get("messages_by_time_status"), frozenset({"known", "unknown"}))
    if any(sum(counts.values()) != record_count for counts in (roles, locales, times)):
        raise ArtifactValidationError("ARTIFACT_COUNTS_INVALID")
    return {
        "artifact_schema_version": schema_version,
        "release_id": release_id,
        "source_sha256": source_sha256,
        "record_count": record_count,
        "messages_by_role": roles,
        "messages_by_locale": locales,
        "messages_by_time_status": times,
    }


def _validate_count_map(
    value: object,
    allowed_keys: frozenset[str] | None,
    *,
    locale_keys: bool = False,
) -> dict[str, int]:
    if not isinstance(value, Mapping):
        raise ArtifactValidationError("ARTIFACT_COUNTS_INVALID")
    result: dict[str, int] = {}
    for key, count in value.items():
        valid_key = (
            key == "unknown" or bool(_LOCALE_PATTERN.fullmatch(key))
            if locale_keys and isinstance(key, str)
            else isinstance(key, str) and allowed_keys is not None and key in allowed_keys
        )
        if (
            not valid_key
            or not isinstance(count, int)
            or isinstance(count, bool)
            or count < 0
        ):
            raise ArtifactValidationError("ARTIFACT_COUNTS_INVALID")
        result[key] = count
    return dict(sorted(result.items()))


def _validate_provenance(
    provenance: Mapping[str, str], artifact: Mapping[str, object]
) -> dict[str, str]:
    if not isinstance(provenance, Mapping) or not _PROVENANCE_REQUIRED.issubset(provenance):
        raise ArtifactValidationError("PROVENANCE_INVALID")
    if any(not isinstance(key, str) or key not in _PROVENANCE_ALLOWED for key in provenance):
        raise ArtifactValidationError("PROVENANCE_INVALID")
    safe: dict[str, str] = {}
    for key, value in provenance.items():
        if not isinstance(value, str) or not _VERSION_PATTERN.fullmatch(value):
            raise ArtifactValidationError("PROVENANCE_INVALID")
        if key in {"config_sha256", "source_sha256"} and not _SHA256_PATTERN.fullmatch(value):
            raise ArtifactValidationError("PROVENANCE_INVALID")
        if key == "code_revision" and not _REVISION_PATTERN.fullmatch(value):
            raise ArtifactValidationError("PROVENANCE_INVALID")
        if key == "release_kind" and value != "synthetic":
            raise ArtifactValidationError("PROVENANCE_INVALID")
        safe[key] = value
    if (
        safe["artifact_schema_version"] != artifact["artifact_schema_version"]
        or safe["source_sha256"] != artifact["source_sha256"]
    ):
        raise ArtifactValidationError("PROVENANCE_MISMATCH")
    return dict(sorted(safe.items()))


def _derive_run_key(
    release_id: str,
    artifact: Mapping[str, object],
    provenance: Mapping[str, str],
) -> str:
    """Derive the deterministic key from the six frozen run identity fields."""
    identity = [
        release_id,
        artifact["source_sha256"],
        provenance["code_revision"],
        provenance["transform_version"],
        artifact["artifact_schema_version"],
        provenance["config_sha256"],
    ]
    return _sha256(_canonical_json(identity))


def _validated_location(
    root: Path, run_key: str, attempt_id: str, release_id: str
) -> tuple[Path, str, str, str]:
    if not isinstance(root, Path):
        raise ArtifactValidationError("ARTIFACT_ROOT_INVALID")
    if not isinstance(run_key, str) or not _SHA256_PATTERN.fullmatch(run_key):
        raise ArtifactValidationError("RUN_KEY_INVALID")
    if not isinstance(attempt_id, str) or not _COMPONENT_PATTERN.fullmatch(attempt_id):
        raise ArtifactValidationError("ATTEMPT_ID_INVALID")
    if attempt_id in {".", ".."}:
        raise ArtifactValidationError("ATTEMPT_ID_INVALID")
    if not isinstance(release_id, str) or not _VERSION_PATTERN.fullmatch(release_id):
        raise ArtifactValidationError("RELEASE_ID_INVALID")
    try:
        root_path = root.expanduser().resolve()
    except OSError:
        raise ArtifactValidationError("ARTIFACT_ROOT_INVALID") from None
    _directory(root_path)
    return root_path, run_key, attempt_id, release_id


def _directory(root: Path, *parts: str) -> Path:
    current = root
    if _path_exists(current):
        if current.is_symlink() or not current.is_dir():
            raise ArtifactConflictError("ARTIFACT_PATH_UNSAFE")
    else:
        current.mkdir(parents=True, mode=0o700)
    for part in parts:
        current = current / part
        if _path_exists(current):
            if current.is_symlink() or not current.is_dir():
                raise ArtifactConflictError("ARTIFACT_PATH_UNSAFE")
        else:
            try:
                current.mkdir(mode=0o700)
            except FileExistsError:
                if current.is_symlink() or not current.is_dir():
                    raise ArtifactConflictError("ARTIFACT_PATH_UNSAFE") from None
    return current


def _record_attempt_state(
    path: Path,
    *,
    run_key: str,
    attempt_id: str,
    release_id: str,
    state: str,
    safe_error_category: str | None,
    artifact_sha256: str | None = None,
    manifest_sha256: str | None = None,
) -> None:
    lock_path = path.parent / ".attempt.lock"
    _reject_symlink(lock_path)
    descriptor = os.open(lock_path, os.O_CREAT | os.O_RDWR, 0o600)
    try:
        fcntl.flock(descriptor, fcntl.LOCK_EX)
        record = {
            "schema_version": 1,
            "attempt_id": attempt_id,
            "run_key": run_key,
            "release_id": release_id,
            "state": state,
            "safe_error_category": safe_error_category,
            "artifact_sha256": artifact_sha256,
            "manifest_sha256": manifest_sha256,
        }
        if _path_exists(path):
            existing = _read_json(path)
            if not isinstance(existing, dict) or any(
                existing.get(key) != record[key]
                for key in ("schema_version", "attempt_id", "run_key", "release_id")
            ):
                raise ArtifactConflictError("ATTEMPT_ID_CONFLICT")
            old_state = existing.get("state")
            if old_state in {"failed", "cancelled"}:
                if old_state == state and existing == record:
                    return
                raise ArtifactConflictError("ATTEMPT_ALREADY_TERMINAL")
            if old_state == "succeeded":
                if state == "succeeded" and existing == record:
                    return
                if state == "running":
                    return
                raise ArtifactConflictError("ATTEMPT_ALREADY_TERMINAL")
            if old_state != "running":
                raise ArtifactConflictError("ATTEMPT_STATE_INVALID")
            if state == "running" and existing == record:
                return
        elif state != "running":
            raise ArtifactConflictError("ATTEMPT_NOT_RUNNING")
        _atomic_write(path, _canonical_json(record))
    finally:
        fcntl.flock(descriptor, fcntl.LOCK_UN)
        os.close(descriptor)


def _validate_staged_attempt(stage_directory: Path, expected_manifest: dict[str, object], expected_artifact: bytes) -> None:
    artifact_path = stage_directory / "artifact.json"
    manifest_path = stage_directory / "manifest.json"
    artifact_bytes = _read_bytes(artifact_path)
    manifest_bytes = _read_bytes(manifest_path)
    if artifact_bytes != expected_artifact or _sha256(artifact_bytes) != expected_manifest["artifact_sha256"]:
        raise ArtifactConflictError("STAGED_ARTIFACT_CHECKSUM_MISMATCH")
    if _read_json(manifest_path) != expected_manifest or _sha256(manifest_bytes) != _sha256(
        _canonical_json(expected_manifest)
    ):
        raise ArtifactConflictError("STAGED_MANIFEST_INVALID")


def _read_published(directory: Path) -> tuple[bytes, dict[str, Any]]:
    artifact_path = directory / "artifact.json"
    manifest_path = directory / "manifest.json"
    artifact_bytes = _read_bytes(artifact_path)
    manifest = _read_json(manifest_path)
    required = {
        "manifest_schema_version", "release_id", "run_key", "attempt_id",
        "artifact_schema_version", "source_sha256", "artifact_sha256", "provenance", "published_at",
    }
    if (
        not isinstance(manifest, dict)
        or set(manifest) != required
        or manifest.get("manifest_schema_version") != 1
        or not isinstance(manifest.get("published_at"), str)
        or not isinstance(manifest.get("provenance"), dict)
        or _sha256(artifact_bytes) != manifest.get("artifact_sha256")
    ):
        raise ArtifactConflictError("PUBLISHED_MANIFEST_INVALID")
    try:
        _validate_artifact(json.loads(artifact_bytes), manifest["release_id"])
        _validate_provenance(manifest["provenance"], json.loads(artifact_bytes))
    except (ArtifactValidationError, json.JSONDecodeError, TypeError):
        raise ArtifactConflictError("PUBLISHED_ARTIFACT_INVALID") from None
    return artifact_bytes, manifest


def _same_run_identity(
    manifest: Mapping[str, Any],
    release_id: str,
    run_key: str,
    artifact: Mapping[str, object],
    provenance: Mapping[str, str],
    artifact_sha256: str,
) -> bool:
    return (
        manifest.get("release_id") == release_id
        and manifest.get("run_key") == run_key
        and manifest.get("artifact_schema_version") == artifact["artifact_schema_version"]
        and manifest.get("source_sha256") == artifact["source_sha256"]
        and manifest.get("artifact_sha256") == artifact_sha256
        and manifest.get("provenance") == dict(provenance)
    )


def _update_latest_pointer(
    release_directory: Path, pointer_path: Path, pointer: dict[str, object]
) -> None:
    lock_path = release_directory / ".latest-success.lock"
    _reject_symlink(lock_path)
    descriptor = os.open(lock_path, os.O_CREAT | os.O_RDWR, 0o600)
    try:
        fcntl.flock(descriptor, fcntl.LOCK_EX)
        current = None
        if _path_exists(pointer_path):
            current = _read_json(pointer_path)
            if not isinstance(current, dict) or current.get("release_id") != pointer["release_id"]:
                raise ArtifactConflictError("LATEST_POINTER_INVALID")
        if current is None or _pointer_is_newer(pointer, current):
            _atomic_write(pointer_path, _canonical_json(pointer))
    finally:
        fcntl.flock(descriptor, fcntl.LOCK_UN)
        os.close(descriptor)


def _pointer_is_newer(candidate: Mapping[str, object], current: Mapping[str, object]) -> bool:
    candidate_time = candidate.get("published_at")
    current_time = current.get("published_at")
    if not isinstance(candidate_time, str) or not isinstance(current_time, str):
        raise ArtifactConflictError("LATEST_POINTER_INVALID")
    if candidate_time == current_time:
        return candidate.get("run_key") == current.get("run_key")
    return candidate_time > current_time


def _write_immutable(path: Path, data: bytes) -> None:
    _reject_symlink(path)
    if _path_exists(path):
        if not path.is_file() or _read_bytes(path) != data:
            raise ArtifactConflictError("IMMUTABLE_FILE_CONFLICT")
        return
    descriptor: int | None = None
    try:
        descriptor = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        with os.fdopen(descriptor, "wb") as stream:
            descriptor = None
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        _fsync_directory(path.parent)
    except FileExistsError:
        if not path.is_file() or path.is_symlink() or _read_bytes(path) != data:
            raise ArtifactConflictError("IMMUTABLE_FILE_CONFLICT") from None
    finally:
        if descriptor is not None:
            os.close(descriptor)


def _atomic_write(path: Path, data: bytes) -> None:
    _reject_symlink(path)
    descriptor, temporary_name = tempfile.mkstemp(prefix=".tmp-", dir=path.parent)
    temporary_path = Path(temporary_name)
    try:
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary_path, path)
        _fsync_directory(path.parent)
    finally:
        if _path_exists(temporary_path):
            temporary_path.unlink()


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


def _reject_symlink(path: Path) -> None:
    if path.is_symlink():
        raise ArtifactConflictError("ARTIFACT_PATH_UNSAFE")


def _path_exists(path: Path) -> bool:
    return path.exists() or path.is_symlink()


def _canonical_json(value: object) -> bytes:
    try:
        return json.dumps(
            value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False,
        ).encode("utf-8")
    except (TypeError, ValueError, UnicodeEncodeError):
        raise ArtifactValidationError("ARTIFACT_JSON_INVALID") from None


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="microseconds").replace("+00:00", "Z")


def _fsync_directory(path: Path) -> None:
    descriptor = os.open(path, os.O_RDONLY)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)
