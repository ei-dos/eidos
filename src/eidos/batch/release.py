"""Load the pinned, synthetic-only v0.3 batch release."""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
from pathlib import Path
import re
from typing import Any


MANIFEST_RELATIVE_PATH = Path("evals/fixtures/v03-batch-release-v1.json")
SOURCE_RELATIVE_PATH = Path("evals/fixtures/m4-synthetic-journey-v1.json")
PINNED_SOURCE_SHA256 = "df9223791648063c6e946d471474dc3f36148b29d0653adab65ff0615c7a0f94"
RECORD_SCHEMA = "eidos.batch.message-record.v1"
_ALLOWED_ROLES = frozenset({"user", "assistant", "system", "developer", "tool"})
_SHA256_PATTERN = re.compile(r"[0-9a-f]{64}\Z")


class ReleaseValidationError(ValueError):
    """A content-free validation failure for a synthetic release."""

    def __init__(self, code: str) -> None:
        self.code = code
        super().__init__(code)


@dataclass(frozen=True, slots=True)
class ReleaseRecord:
    """One source-only message record; text and message ID must not enter artifacts."""

    message_id: str
    role: str
    text: str
    locale: str | None = None
    event_time: str | None = None


@dataclass(frozen=True, slots=True)
class ValidatedRelease:
    """Immutable descriptor for a validated synthetic batch release."""

    release_id: str
    source_sha256: str
    transform_version: str
    records: tuple[ReleaseRecord, ...]


def _read_json(path: Path, code: str) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as error:
        raise ReleaseValidationError(code) from error


def _is_within(path: Path, root: Path) -> bool:
    try:
        path.relative_to(root)
    except ValueError:
        return False
    return True


def _require_string(value: Any, code: str, *, maximum: int = 256) -> str:
    if not isinstance(value, str) or not value or len(value) > maximum:
        raise ReleaseValidationError(code)
    return value


def _parse_source_record(source: Any) -> ReleaseRecord:
    if not isinstance(source, dict) or set(source) != {
        "fixture_status", "fixture_id", "user_id", "message",
    }:
        raise ReleaseValidationError("SOURCE_SCHEMA_INVALID")
    if source["fixture_status"] != "synthetic_only":
        raise ReleaseValidationError("SOURCE_NOT_SYNTHETIC")
    _require_string(source["fixture_id"], "SOURCE_SCHEMA_INVALID")
    _require_string(source["user_id"], "SOURCE_SCHEMA_INVALID")
    message = source["message"]
    if not isinstance(message, dict) or set(message) != {
        "id", "content_part_id", "role", "text",
    }:
        raise ReleaseValidationError("SOURCE_SCHEMA_INVALID")
    message_id = _require_string(message["id"], "SOURCE_SCHEMA_INVALID")
    role = _require_string(message["role"], "SOURCE_SCHEMA_INVALID", maximum=32)
    text = _require_string(message["text"], "SOURCE_SCHEMA_INVALID", maximum=100_000)
    if role not in _ALLOWED_ROLES:
        raise ReleaseValidationError("SOURCE_ROLE_INVALID")
    return ReleaseRecord(message_id=message_id, role=role, text=text)


def load_synthetic_release(manifest_path: Path, repository_root: Path) -> ValidatedRelease:
    """Validate and load the one approved synthetic M4 release from the repository."""
    if not isinstance(manifest_path, Path) or not isinstance(repository_root, Path):
        raise ReleaseValidationError("RELEASE_PATH_INVALID")
    try:
        root = repository_root.resolve(strict=True)
        if manifest_path.is_absolute():
            manifest_candidate = manifest_path
        else:
            if manifest_path != MANIFEST_RELATIVE_PATH:
                raise ReleaseValidationError("MANIFEST_PATH_NOT_ALLOWED")
            manifest_candidate = root / manifest_path
        manifest = manifest_candidate.resolve(strict=True)
    except (OSError, RuntimeError) as error:
        raise ReleaseValidationError("RELEASE_PATH_INVALID") from error

    if not root.is_dir() or not _is_within(manifest, root):
        raise ReleaseValidationError("RELEASE_PATH_INVALID")
    try:
        manifest_relative = manifest.relative_to(root)
    except ValueError as error:
        raise ReleaseValidationError("RELEASE_PATH_INVALID") from error
    if manifest_relative != MANIFEST_RELATIVE_PATH or not manifest.is_file():
        raise ReleaseValidationError("MANIFEST_PATH_NOT_ALLOWED")

    manifest_data = _read_json(manifest, "MANIFEST_JSON_INVALID")
    expected_fields = {
        "manifest_version", "release_id", "release_kind", "source_path",
        "source_sha256", "record_schema", "transform_version",
    }
    if not isinstance(manifest_data, dict) or set(manifest_data) != expected_fields:
        raise ReleaseValidationError("MANIFEST_SCHEMA_INVALID")
    if manifest_data["manifest_version"] != 1 or isinstance(manifest_data["manifest_version"], bool):
        raise ReleaseValidationError("MANIFEST_SCHEMA_INVALID")
    if manifest_data["release_kind"] != "synthetic":
        raise ReleaseValidationError("RELEASE_KIND_NOT_ALLOWED")
    if manifest_data["source_path"] != SOURCE_RELATIVE_PATH.as_posix():
        raise ReleaseValidationError("SOURCE_PATH_NOT_ALLOWED")
    if manifest_data["record_schema"] != RECORD_SCHEMA:
        raise ReleaseValidationError("RECORD_SCHEMA_NOT_SUPPORTED")
    release_id = _require_string(manifest_data["release_id"], "MANIFEST_SCHEMA_INVALID")
    transform_version = _require_string(
        manifest_data["transform_version"], "MANIFEST_SCHEMA_INVALID",
    )
    declared_sha256 = manifest_data["source_sha256"]
    if not isinstance(declared_sha256, str) or not _SHA256_PATTERN.fullmatch(declared_sha256):
        raise ReleaseValidationError("SOURCE_CHECKSUM_INVALID")
    if declared_sha256 != PINNED_SOURCE_SHA256:
        raise ReleaseValidationError("SOURCE_CHECKSUM_NOT_APPROVED")

    source_path = (root / SOURCE_RELATIVE_PATH).resolve(strict=True)
    if not _is_within(source_path, root) or not source_path.is_file():
        raise ReleaseValidationError("SOURCE_PATH_NOT_ALLOWED")
    try:
        source_bytes = source_path.read_bytes()
    except OSError as error:
        raise ReleaseValidationError("SOURCE_READ_FAILED") from error
    actual_sha256 = hashlib.sha256(source_bytes).hexdigest()
    if actual_sha256 != declared_sha256:
        raise ReleaseValidationError("SOURCE_CHECKSUM_MISMATCH")
    try:
        source_data = json.loads(source_bytes.decode("utf-8"))
    except (UnicodeError, json.JSONDecodeError) as error:
        raise ReleaseValidationError("SOURCE_JSON_INVALID") from error

    record = _parse_source_record(source_data)
    return ValidatedRelease(
        release_id=release_id,
        source_sha256=actual_sha256,
        transform_version=transform_version,
        records=(record,),
    )
