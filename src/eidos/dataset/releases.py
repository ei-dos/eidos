"""Immutable, checksum-verified release identities for v0.5 synthetic data."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
import hashlib
import json
from pathlib import Path
import re
import stat
from types import MappingProxyType
from typing import Any

from eidos.dataset.contracts import ANNOTATION_SCHEMA_VERSION
from eidos.dataset.rights import (
    SYNTHETIC_SOURCE_PATH,
    SourceRights,
    SourceRightsError,
    validate_source_rights,
)


LEGACY_MANIFEST_RELATIVE_PATH = Path("evals/fixtures/v05-dataset-release-v1.json")
MANIFEST_RELATIVE_PATH = Path("evals/fixtures/v05-dataset-release-v2.json")
LEGACY_CONFIG_RELATIVE_PATH = Path("configs/v05/dataset-config-v1.json")
CONFIG_RELATIVE_PATH = Path("configs/v05/dataset-config-v2.json")
_SUPPORTED_RELEASE_CONFIGS = {
    LEGACY_MANIFEST_RELATIVE_PATH: LEGACY_CONFIG_RELATIVE_PATH,
    MANIFEST_RELATIVE_PATH: CONFIG_RELATIVE_PATH,
}
REGISTRY_RELATIVE_PATH = Path("evals/fixtures/ulm-synthetic-v1.json")
GUIDELINE_RELATIVE_PATH = Path("evals/fixtures/v05/guidelines/mapping-guideline-v1.json")
_SOURCE_RELATIVE_PATH = Path(SYNTHETIC_SOURCE_PATH)
_MANIFEST_FIELDS = frozenset({
    "manifest_version", "source_id", "release_id", "release_kind", "source_path",
    "source_sha256", "record_schema", "rights_declaration", "attribution",
    "permitted_purpose", "retention", "output_scope", "code_revision",
    "parser_version", "transform_version", "schema_version", "annotation_schema_version",
    "config_path", "config_sha256", "registry_path", "registry_sha256",
    "guideline_path", "guideline_sha256",
    "guideline_version", "split_version", "evaluator_version",
})
_CORE_FIELDS = frozenset({
    "manifest_version", "source_id", "release_id", "release_kind", "source_path",
    "source_sha256", "record_schema", "code_revision", "parser_version",
    "transform_version", "schema_version", "config_path", "config_sha256",
    "registry_path", "registry_sha256", "guideline_path", "guideline_sha256",
    "guideline_version", "split_version", "evaluator_version", "annotation_schema_version",
})
_SHA256_PATTERN = re.compile(r"[0-9a-f]{64}\Z")
_ID_PATTERN = re.compile(r"[A-Za-z0-9][A-Za-z0-9._+-]{0,127}\Z")
_CODE_REVISION_PATTERN = re.compile(r"[0-9a-f]{7,64}\Z")
REVOCATION_DIRECTORY = Path("evals/fixtures/v05/revocations")


class DatasetReleaseError(ValueError):
    """Content-free failure while validating a dataset release manifest."""

    def __init__(self, code: str) -> None:
        self.code = code
        super().__init__(code)


def browser_release_descriptor(release: DatasetRelease) -> dict[str, str]:
    """Return the content-free descriptor required by the local review UI."""
    if not isinstance(release, DatasetRelease):
        raise ValueError("DATASET_RELEASE_REQUIRED")
    return {
        "release_id": release.release_id,
        "manifest_sha256": release.manifest_sha256,
        "release_key": release.release_key,
        "source_id": release.source_id,
        "source_sha256": release.source_sha256,
        "registry_path": REGISTRY_RELATIVE_PATH.as_posix(),
        "registry_sha256": release.registry_sha256,
        "guideline_version": release.guideline_version,
        "guideline_path": GUIDELINE_RELATIVE_PATH.as_posix(),
        "guideline_sha256": release.guideline_sha256,
        "config_path": release.config_relative_path.as_posix(),
        "config_sha256": release.config_sha256,
        "annotation_schema_version": release.annotation_schema_version,
    }


@dataclass(frozen=True, slots=True)
class DatasetRelease:
    """Immutable release identity with no decoded source records or text."""

    source_id: str
    release_id: str
    source_path: Path
    source_sha256: str
    manifest_sha256: str
    release_key: str
    record_schema: str
    code_revision: str
    parser_version: str
    transform_version: str
    schema_version: str
    annotation_schema_version: str
    config_path: Path
    config_relative_path: Path
    config_sha256: str
    registry_path: Path
    registry_sha256: str
    guideline_path: Path
    guideline_sha256: str
    guideline_version: str
    split_version: str
    evaluator_version: str
    rights: SourceRights
    manifest: Mapping[str, object]


def load_dataset_release(
    manifest_path: Path,
    repository_root: Path,
    *,
    requested_purpose: str,
) -> DatasetRelease:
    """Validate the manifest and approved synthetic source before use.

    Rights checks run before resolving or reading source bytes. External or
    licensed sources remain disabled even when a caller supplies metadata.
    """
    root, manifest_file, manifest_relative_path = _resolve_manifest_path(manifest_path, repository_root)
    try:
        manifest_bytes = manifest_file.read_bytes()
    except OSError:
        raise DatasetReleaseError("MANIFEST_READ_FAILED") from None
    manifest = _decode_manifest(manifest_bytes)
    if not isinstance(manifest, dict):
        raise DatasetReleaseError("MANIFEST_SCHEMA_INVALID")

    rights = validate_source_rights(manifest, requested_purpose=requested_purpose)
    manifest_sha256 = hashlib.sha256(manifest_bytes).hexdigest()
    _reject_revoked_release(root, rights.release_id, manifest_sha256)
    if not _CORE_FIELDS.issubset(manifest) or set(manifest) != _MANIFEST_FIELDS:
        raise DatasetReleaseError("MANIFEST_SCHEMA_INVALID")
    if manifest["manifest_version"] != 1 or isinstance(manifest["manifest_version"], bool):
        raise DatasetReleaseError("MANIFEST_VERSION_UNSUPPORTED")
    if manifest["source_path"] != _SOURCE_RELATIVE_PATH.as_posix():
        raise DatasetReleaseError("SOURCE_PATH_NOT_ALLOWLISTED")
    if manifest["record_schema"] != "eidos.v05.source-record.v1":
        raise DatasetReleaseError("RECORD_SCHEMA_NOT_SUPPORTED")
    for key in (
        "release_id", "record_schema", "parser_version", "transform_version",
        "schema_version", "annotation_schema_version", "guideline_version",
        "split_version", "evaluator_version",
    ):
        if not isinstance(manifest[key], str) or not _ID_PATTERN.fullmatch(manifest[key]):
            raise DatasetReleaseError("MANIFEST_VALUE_INVALID")
    code_revision = manifest["code_revision"]
    if not isinstance(code_revision, str) or not _CODE_REVISION_PATTERN.fullmatch(code_revision):
        raise DatasetReleaseError("CODE_REVISION_INVALID")
    config_sha256 = manifest["config_sha256"]
    if not isinstance(config_sha256, str) or not _SHA256_PATTERN.fullmatch(config_sha256):
        raise DatasetReleaseError("CONFIG_CHECKSUM_INVALID")
    if manifest["annotation_schema_version"] != ANNOTATION_SCHEMA_VERSION:
        raise DatasetReleaseError("ANNOTATION_SCHEMA_VERSION_NOT_SUPPORTED")

    config_relative_path = _SUPPORTED_RELEASE_CONFIGS[manifest_relative_path]
    config_path = _resolve_config_path(root, manifest["config_path"], config_relative_path)
    try:
        config_bytes = config_path.read_bytes()
    except OSError:
        raise DatasetReleaseError("CONFIG_READ_FAILED") from None
    actual_config_sha256 = hashlib.sha256(config_bytes).hexdigest()
    if actual_config_sha256 != config_sha256:
        raise DatasetReleaseError("CONFIG_CHECKSUM_MISMATCH")

    registry_path, registry_sha256 = _read_allowlisted_checksummed_file(
        root, manifest["registry_path"], manifest["registry_sha256"],
        REGISTRY_RELATIVE_PATH, "REGISTRY",
    )
    guideline_path, guideline_sha256 = _read_allowlisted_checksummed_file(
        root, manifest["guideline_path"], manifest["guideline_sha256"],
        GUIDELINE_RELATIVE_PATH, "GUIDELINE",
    )

    source_path = _resolve_synthetic_source(root)
    try:
        source_bytes = source_path.read_bytes()
    except OSError:
        raise DatasetReleaseError("SOURCE_READ_FAILED") from None
    actual_source_sha256 = hashlib.sha256(source_bytes).hexdigest()
    if actual_source_sha256 != rights.source_sha256:
        raise DatasetReleaseError("SOURCE_CHECKSUM_MISMATCH")

    release_key = hashlib.sha256(_canonical_json({
        "release_id": rights.release_id,
        "source_id": rights.source_id,
        "source_sha256": actual_source_sha256,
        "manifest_sha256": manifest_sha256,
    })).hexdigest()
    return DatasetRelease(
        source_id=rights.source_id,
        release_id=rights.release_id,
        source_path=source_path,
        source_sha256=actual_source_sha256,
        manifest_sha256=manifest_sha256,
        release_key=release_key,
        record_schema=manifest["record_schema"],
        code_revision=code_revision,
        parser_version=manifest["parser_version"],
        transform_version=manifest["transform_version"],
        schema_version=manifest["schema_version"],
        annotation_schema_version=manifest["annotation_schema_version"],
        config_path=config_path,
        config_relative_path=config_relative_path,
        config_sha256=actual_config_sha256,
        registry_path=registry_path,
        registry_sha256=registry_sha256,
        guideline_path=guideline_path,
        guideline_sha256=guideline_sha256,
        guideline_version=manifest["guideline_version"],
        split_version=manifest["split_version"],
        evaluator_version=manifest["evaluator_version"],
        rights=rights,
        manifest=MappingProxyType(dict(manifest)),
    )


def _reject_revoked_release(root: Path, release_id: str, manifest_sha256: str) -> None:
    """Fail closed on the immutable tombstone for this exact manifest."""
    filename = f"{release_id}-{manifest_sha256}.json"
    relative_path = REVOCATION_DIRECTORY / filename
    candidate = root / relative_path
    try:
        parent = root
        for component in REVOCATION_DIRECTORY.parts:
            parent = parent / component
            parent_mode = _lstat_mode_or_missing(parent)
            if parent_mode is None:
                return
            if stat.S_ISLNK(parent_mode) or not stat.S_ISDIR(parent_mode):
                raise DatasetReleaseError("REVOCATION_PATH_UNSAFE")
        candidate_mode = _lstat_mode_or_missing(candidate)
        if candidate_mode is None:
            return
        if stat.S_ISLNK(candidate_mode) or not stat.S_ISREG(candidate_mode):
            raise DatasetReleaseError("REVOCATION_PATH_UNSAFE")
        if candidate.resolve(strict=True) != candidate.absolute():
            raise DatasetReleaseError("REVOCATION_PATH_UNSAFE")
        if candidate.resolve(strict=True).relative_to(root) != relative_path:
            raise DatasetReleaseError("REVOCATION_PATH_UNSAFE")
        tombstone_bytes = candidate.read_bytes()
    except DatasetReleaseError:
        raise
    except (OSError, RuntimeError, ValueError):
        raise DatasetReleaseError("REVOCATION_TOMBSTONE_INVALID") from None
    try:
        tombstone = _decode_manifest(tombstone_bytes)
    except DatasetReleaseError:
        raise DatasetReleaseError("REVOCATION_TOMBSTONE_INVALID") from None
    expected_fields = {
        "tombstone_version", "release_id", "manifest_sha256", "revoked_at", "reason_code",
    }
    if (
        not isinstance(tombstone, dict)
        or set(tombstone) != expected_fields
        or not isinstance(tombstone.get("tombstone_version"), int)
        or tombstone.get("tombstone_version") != 1
        or isinstance(tombstone.get("tombstone_version"), bool)
        or tombstone.get("release_id") != release_id
        or tombstone.get("manifest_sha256") != manifest_sha256
        or not isinstance(tombstone.get("revoked_at"), str)
        or not re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z", tombstone["revoked_at"])
        or not isinstance(tombstone.get("reason_code"), str)
        or not re.fullmatch(r"[a-z][a-z0-9_]{1,63}", tombstone["reason_code"])
    ):
        raise DatasetReleaseError("REVOCATION_TOMBSTONE_INVALID")
    try:
        datetime.strptime(tombstone["revoked_at"], "%Y-%m-%dT%H:%M:%SZ")
    except ValueError:
        raise DatasetReleaseError("REVOCATION_TOMBSTONE_INVALID") from None
    raise DatasetReleaseError("RELEASE_REVOKED")


def _lstat_mode_or_missing(path: Path) -> int | None:
    try:
        return path.lstat().st_mode
    except FileNotFoundError:
        return None


def _resolve_manifest_path(manifest_path: Path, repository_root: Path) -> tuple[Path, Path, Path]:
    if not isinstance(manifest_path, Path) or not isinstance(repository_root, Path):
        raise DatasetReleaseError("RELEASE_PATH_INVALID")
    try:
        root = repository_root.resolve(strict=True)
        if repository_root.absolute() != root or not root.is_dir():
            raise DatasetReleaseError("REPOSITORY_ROOT_UNSAFE")
        candidate = manifest_path if manifest_path.is_absolute() else root / manifest_path
        resolved = candidate.resolve(strict=True)
        if candidate.absolute() != resolved or not resolved.is_file():
            raise DatasetReleaseError("MANIFEST_PATH_UNSAFE")
        relative_path = resolved.relative_to(root)
        if relative_path not in _SUPPORTED_RELEASE_CONFIGS:
            raise DatasetReleaseError("MANIFEST_PATH_NOT_ALLOWLISTED")
    except DatasetReleaseError:
        raise
    except (OSError, RuntimeError, ValueError):
        raise DatasetReleaseError("RELEASE_PATH_INVALID") from None
    return root, resolved, relative_path


def _resolve_synthetic_source(root: Path) -> Path:
    candidate = root / _SOURCE_RELATIVE_PATH
    try:
        resolved = candidate.resolve(strict=True)
        if candidate.absolute() != resolved or resolved.relative_to(root) != _SOURCE_RELATIVE_PATH:
            raise DatasetReleaseError("SOURCE_PATH_UNSAFE")
        if not resolved.is_file():
            raise DatasetReleaseError("SOURCE_PATH_UNSAFE")
    except DatasetReleaseError:
        raise
    except (OSError, RuntimeError, ValueError):
        raise DatasetReleaseError("SOURCE_PATH_UNSAFE") from None
    return resolved


def _resolve_config_path(root: Path, declared_path: object, expected_path: Path) -> Path:
    if declared_path != expected_path.as_posix():
        raise DatasetReleaseError("CONFIG_PATH_NOT_ALLOWLISTED")
    candidate = root / expected_path
    try:
        resolved = candidate.resolve(strict=True)
        if (
            candidate.absolute() != resolved
            or resolved.relative_to(root) != expected_path
            or not resolved.is_file()
        ):
            raise DatasetReleaseError("CONFIG_PATH_UNSAFE")
    except DatasetReleaseError:
        raise
    except (OSError, RuntimeError, ValueError):
        raise DatasetReleaseError("CONFIG_PATH_UNSAFE") from None
    return resolved


def _read_allowlisted_checksummed_file(
    root: Path,
    declared_path: object,
    declared_sha256: object,
    relative_path: Path,
    artifact_name: str,
) -> tuple[Path, str]:
    code_prefix = artifact_name.upper()
    if declared_path != relative_path.as_posix():
        raise DatasetReleaseError(f"{code_prefix}_PATH_NOT_ALLOWLISTED")
    if not isinstance(declared_sha256, str) or not _SHA256_PATTERN.fullmatch(declared_sha256):
        raise DatasetReleaseError(f"{code_prefix}_CHECKSUM_INVALID")
    candidate = root / relative_path
    try:
        resolved = candidate.resolve(strict=True)
        if (
            candidate.absolute() != resolved
            or resolved.relative_to(root) != relative_path
            or not resolved.is_file()
        ):
            raise DatasetReleaseError(f"{code_prefix}_PATH_UNSAFE")
    except DatasetReleaseError:
        raise
    except (OSError, RuntimeError, ValueError):
        raise DatasetReleaseError(f"{code_prefix}_PATH_UNSAFE") from None
    try:
        payload = resolved.read_bytes()
    except OSError:
        raise DatasetReleaseError(f"{code_prefix}_READ_FAILED") from None
    actual_sha256 = hashlib.sha256(payload).hexdigest()
    if actual_sha256 != declared_sha256:
        raise DatasetReleaseError(f"{code_prefix}_CHECKSUM_MISMATCH")
    return resolved, actual_sha256


def _decode_manifest(data: bytes) -> Any:
    try:
        return json.loads(data.decode("utf-8"))
    except (UnicodeError, json.JSONDecodeError):
        raise DatasetReleaseError("MANIFEST_JSON_INVALID") from None


def _canonical_json(value: object) -> bytes:
    try:
        return json.dumps(
            value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False,
        ).encode("utf-8")
    except (TypeError, ValueError, UnicodeEncodeError):
        raise DatasetReleaseError("MANIFEST_VALUE_INVALID") from None
