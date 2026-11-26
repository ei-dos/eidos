"""Load the pinned M4 fixture into aggregate-safe analytics records."""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
from pathlib import Path
import re
from typing import Any


MANIFEST_RELATIVE_PATH = Path("evals/fixtures/v04-analytics-release-v1.json")
SOURCE_RELATIVE_PATH = Path("evals/fixtures/m4-synthetic-journey-v1.json")
PINNED_SOURCE_SHA256 = "df9223791648063c6e946d471474dc3f36148b29d0653adab65ff0615c7a0f94"
PINNED_MANIFEST_SHA256 = "d5f7d6a4a895a900160fe72223f29122a5f9ecc7426ec10867cd980733cc9382"
_RELEASE_ID_PATTERN = re.compile(r"[A-Za-z0-9][A-Za-z0-9._+-]{0,127}\Z")
_ROLE_ALLOWLIST = frozenset({"assistant", "developer", "system", "tool", "user"})
_DIMENSIONS = ("role", "locale", "time_status")


class AnalyticsReleaseError(ValueError):
    """Content-free release validation failure, safe for status reporting."""

    def __init__(self, code: str) -> None:
        self.code = code
        super().__init__(code)


@dataclass(frozen=True, slots=True)
class AnalyticsRecord:
    """Allowlisted dimensions only; no source identifiers or content."""

    role: str
    locale: str | None
    time_status: str


@dataclass(frozen=True, slots=True)
class AnalyticsRelease:
    """Release provenance and allowlisted aggregate inputs."""

    release_id: str
    source_sha256: str
    manifest_sha256: str
    record_count: int
    records: tuple[AnalyticsRecord, ...]


def _read_json(data: bytes, error_code: str) -> Any:
    try:
        return json.loads(data.decode("utf-8"))
    except (UnicodeError, json.JSONDecodeError):
        raise AnalyticsReleaseError(error_code) from None


def _validate_manifest(manifest: Any) -> dict[str, Any]:
    fields = {
        "manifest_version", "release_id", "release_kind", "source_path",
        "source_sha256", "record_schema", "transform_version", "rights_declaration",
        "permitted_purpose", "output_scope", "aggregate_dimensions",
    }
    if not isinstance(manifest, dict) or set(manifest) != fields:
        raise AnalyticsReleaseError("MANIFEST_SCHEMA_INVALID")
    if manifest["manifest_version"] != 1 or isinstance(manifest["manifest_version"], bool):
        raise AnalyticsReleaseError("MANIFEST_SCHEMA_INVALID")
    release_id = manifest["release_id"]
    if not isinstance(release_id, str) or not _RELEASE_ID_PATTERN.fullmatch(release_id):
        raise AnalyticsReleaseError("MANIFEST_SCHEMA_INVALID")
    if manifest["release_kind"] != "synthetic":
        raise AnalyticsReleaseError("RELEASE_KIND_NOT_ALLOWED")
    if manifest["rights_declaration"] != "project_owned_synthetic_fixture":
        raise AnalyticsReleaseError("RIGHTS_DECLARATION_NOT_APPROVED")
    if manifest["permitted_purpose"] != "local_pipeline_demonstration_and_quality_checks":
        raise AnalyticsReleaseError("PERMITTED_PURPOSE_NOT_APPROVED")
    if manifest["output_scope"] != "aggregate_only":
        raise AnalyticsReleaseError("OUTPUT_SCOPE_NOT_ALLOWED")
    if manifest["aggregate_dimensions"] != list(_DIMENSIONS):
        raise AnalyticsReleaseError("AGGREGATE_DIMENSIONS_NOT_ALLOWED")
    if manifest["source_path"] != SOURCE_RELATIVE_PATH.as_posix():
        raise AnalyticsReleaseError("SOURCE_PATH_NOT_ALLOWED")
    if manifest["source_sha256"] != PINNED_SOURCE_SHA256:
        raise AnalyticsReleaseError("SOURCE_CHECKSUM_NOT_APPROVED")
    if manifest["record_schema"] != "m4-synthetic-journey-v1":
        raise AnalyticsReleaseError("RECORD_SCHEMA_NOT_SUPPORTED")
    if manifest["transform_version"] != "v04-release-metadata-v1":
        raise AnalyticsReleaseError("TRANSFORM_VERSION_NOT_APPROVED")
    return manifest


def _source_record(source: Any) -> AnalyticsRecord:
    if not isinstance(source, dict) or set(source) != {
        "fixture_status", "fixture_id", "user_id", "message",
    }:
        raise AnalyticsReleaseError("SOURCE_SCHEMA_INVALID")
    if source["fixture_status"] != "synthetic_only":
        raise AnalyticsReleaseError("SOURCE_NOT_SYNTHETIC")
    message = source["message"]
    if not isinstance(message, dict) or set(message) != {
        "id", "content_part_id", "role", "text",
    }:
        raise AnalyticsReleaseError("SOURCE_SCHEMA_INVALID")
    if not isinstance(message["id"], str) or not isinstance(message["content_part_id"], str):
        raise AnalyticsReleaseError("SOURCE_SCHEMA_INVALID")
    if not isinstance(message["text"], str):
        raise AnalyticsReleaseError("SOURCE_SCHEMA_INVALID")
    role = message["role"]
    if not isinstance(role, str) or role not in _ROLE_ALLOWLIST:
        raise AnalyticsReleaseError("SOURCE_ROLE_NOT_ALLOWED")

    # Locale and event time are absent in the pinned fixture. Leave locale
    # missing and label only the manifest-approved time-status dimension unknown.
    return AnalyticsRecord(role=role, locale=None, time_status="unknown")


def load_analytics_release(
    manifest_path: Path,
    repository_root: Path,
) -> AnalyticsRelease:
    """Validate and return aggregate-safe metadata for the one approved M4 fixture."""
    if not isinstance(manifest_path, Path) or not isinstance(repository_root, Path):
        raise AnalyticsReleaseError("RELEASE_PATH_INVALID")
    try:
        root = repository_root.resolve(strict=True)
        if manifest_path.is_absolute():
            manifest_candidate = manifest_path
        else:
            if manifest_path != MANIFEST_RELATIVE_PATH:
                raise AnalyticsReleaseError("MANIFEST_PATH_NOT_ALLOWED")
            manifest_candidate = root / manifest_path
        manifest_resolved = manifest_candidate.resolve(strict=True)
    except (OSError, RuntimeError):
        raise AnalyticsReleaseError("RELEASE_PATH_INVALID") from None
    if not root.is_dir() or not manifest_resolved.is_file():
        raise AnalyticsReleaseError("RELEASE_PATH_INVALID")
    try:
        if manifest_resolved.relative_to(root) != MANIFEST_RELATIVE_PATH:
            raise AnalyticsReleaseError("MANIFEST_PATH_NOT_ALLOWED")
    except ValueError:
        raise AnalyticsReleaseError("MANIFEST_PATH_NOT_ALLOWED") from None

    try:
        manifest_bytes = manifest_resolved.read_bytes()
    except OSError:
        raise AnalyticsReleaseError("MANIFEST_READ_FAILED") from None
    manifest = _validate_manifest(_read_json(manifest_bytes, "MANIFEST_JSON_INVALID"))
    manifest_sha256 = hashlib.sha256(manifest_bytes).hexdigest()
    if manifest_sha256 != PINNED_MANIFEST_SHA256:
        raise AnalyticsReleaseError("MANIFEST_CHECKSUM_MISMATCH")

    try:
        source_path = (root / SOURCE_RELATIVE_PATH).resolve(strict=True)
    except (OSError, RuntimeError):
        raise AnalyticsReleaseError("SOURCE_PATH_NOT_ALLOWED") from None
    try:
        if source_path.relative_to(root) != SOURCE_RELATIVE_PATH:
            raise AnalyticsReleaseError("SOURCE_PATH_NOT_ALLOWED")
    except ValueError:
        raise AnalyticsReleaseError("SOURCE_PATH_NOT_ALLOWED") from None
    if not source_path.is_file():
        raise AnalyticsReleaseError("SOURCE_PATH_NOT_ALLOWED")
    try:
        source_bytes = source_path.read_bytes()
    except OSError:
        raise AnalyticsReleaseError("SOURCE_READ_FAILED") from None
    source_sha256 = hashlib.sha256(source_bytes).hexdigest()
    if source_sha256 != manifest["source_sha256"]:
        raise AnalyticsReleaseError("SOURCE_CHECKSUM_MISMATCH")

    record = _source_record(_read_json(source_bytes, "SOURCE_JSON_INVALID"))
    return AnalyticsRelease(
        release_id=manifest["release_id"],
        source_sha256=source_sha256,
        manifest_sha256=manifest_sha256,
        record_count=1,
        records=(record,),
    )
