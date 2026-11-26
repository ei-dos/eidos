"""Fail-closed source rights checks for the v0.5 synthetic-only release path."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
import re


SYNTHETIC_SOURCE_ID = "m1-source-record-v1"
SYNTHETIC_SOURCE_PATH = "evals/fixtures/v05/sources/m1-source-record-v1.json"
SYNTHETIC_ATTRIBUTION = "project_owned_synthetic_fixture"
SYNTHETIC_PURPOSE = "local_synthetic_dataset_preparation_and_evaluation"
SYNTHETIC_RETENTION = "retain_in_project_repository"
SYNTHETIC_OUTPUT_SCOPE = "evidence_preserving_evaluation_data"
_SHA256_PATTERN = re.compile(r"[0-9a-f]{64}\Z")
_RELEASE_ID_PATTERN = re.compile(r"[A-Za-z0-9][A-Za-z0-9._+-]{0,127}\Z")


class SourceRightsError(ValueError):
    """A content-free rights failure scoped to one declared source."""

    def __init__(self, source_id: str, code: str) -> None:
        self.source_id = source_id
        self.code = code
        super().__init__(code)


@dataclass(frozen=True, slots=True)
class SourceRights:
    """Validated, explicit rights metadata for one immutable source release."""

    source_id: str
    release_id: str
    source_sha256: str
    attribution: str
    permitted_purpose: str
    retention: str
    release_kind: str


def validate_source_rights(
    source: Mapping[str, object],
    *,
    requested_purpose: str = SYNTHETIC_PURPOSE,
) -> SourceRights:
    """Validate explicit release, checksum, attribution, purpose, and retention.

    No licensed or otherwise external source is enabled by this release. Its
    rights failure is returned as a source-scoped exception, so independent
    synthetic work need not be globally disabled.
    """
    source_id_value = source.get("source_id") if isinstance(source, Mapping) else None
    source_id = source_id_value if isinstance(source_id_value, str) and source_id_value else "unknown"
    if not isinstance(source, Mapping):
        raise SourceRightsError(source_id, "RIGHTS_METADATA_INVALID")

    required = {
        "source_id", "release_id", "release_kind", "source_path", "source_sha256",
        "rights_declaration", "attribution", "permitted_purpose", "retention", "output_scope",
    }
    if not required.issubset(source):
        raise SourceRightsError(source_id, "RIGHTS_METADATA_INCOMPLETE")
    release_id = source.get("release_id")
    release_kind = source.get("release_kind")
    source_sha256 = source.get("source_sha256")
    attribution = source.get("attribution")
    rights_declaration = source.get("rights_declaration")
    permitted_purpose = source.get("permitted_purpose")
    retention = source.get("retention")
    output_scope = source.get("output_scope")
    if (
        not isinstance(release_id, str) or not _RELEASE_ID_PATTERN.fullmatch(release_id)
        or not isinstance(source_sha256, str) or not _SHA256_PATTERN.fullmatch(source_sha256)
        or not isinstance(attribution, str) or not attribution.strip()
        or not isinstance(rights_declaration, str) or not rights_declaration.strip()
        or not isinstance(permitted_purpose, str) or not permitted_purpose.strip()
        or not isinstance(retention, str) or not retention.strip()
        or not isinstance(output_scope, str) or not output_scope.strip()
    ):
        raise SourceRightsError(source_id, "RIGHTS_METADATA_INVALID")
    if not isinstance(requested_purpose, str) or not requested_purpose.strip():
        raise SourceRightsError(source_id, "REQUESTED_PURPOSE_REQUIRED")
    if permitted_purpose != requested_purpose:
        raise SourceRightsError(source_id, "PERMITTED_PURPOSE_MISMATCH")
    if release_kind != "synthetic":
        raise SourceRightsError(source_id, "SOURCE_KIND_NOT_ENABLED")
    if source_id != SYNTHETIC_SOURCE_ID:
        raise SourceRightsError(source_id, "SOURCE_NOT_ALLOWLISTED")
    if source.get("source_path") != SYNTHETIC_SOURCE_PATH:
        raise SourceRightsError(source_id, "SOURCE_PATH_NOT_ALLOWLISTED")
    if rights_declaration != SYNTHETIC_ATTRIBUTION or attribution != SYNTHETIC_ATTRIBUTION:
        raise SourceRightsError(source_id, "ATTRIBUTION_NOT_APPROVED")
    if permitted_purpose != SYNTHETIC_PURPOSE:
        raise SourceRightsError(source_id, "PERMITTED_PURPOSE_NOT_APPROVED")
    if retention != SYNTHETIC_RETENTION:
        raise SourceRightsError(source_id, "RETENTION_NOT_APPROVED")
    if output_scope != SYNTHETIC_OUTPUT_SCOPE:
        raise SourceRightsError(source_id, "OUTPUT_SCOPE_NOT_APPROVED")
    return SourceRights(
        source_id=source_id,
        release_id=release_id,
        source_sha256=source_sha256,
        attribution=attribution,
        permitted_purpose=permitted_purpose,
        retention=retention,
        release_kind="synthetic",
    )
