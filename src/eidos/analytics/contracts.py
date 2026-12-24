"""Versioned analytics value contracts, profile constants and errors."""
from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

M2_CONTRACT_VERSION = "eidos-v0.4-m2-metrics-v1"

M2_PROFILE_ID = "synthetic-observation-profile-v1"

M2_PROFILE_VERSION = "v1"

M2_PROFILE_SHA256 = "ff5f8b03d184fb9cc770e84b8b3f35e9184028dd1e2520103b33ca7f8ce3bf8b"

M2_PROFILE_V2_ID = "synthetic-observation-profile-v2"

M2_PROFILE_V2_VERSION = "v2"

M2_PROFILE_V2_SHA256 = "1d815221969864c5f315e8778711c7c7be7dc734072111cea3c8b9df3de9fb97"

M6_FRESHNESS_SIDECAR_SHA256 = "05b63b70aa8b874ede3bd8ee9e4be5a9a3a3b637ecc0431d36ad93673ca1b8c5"

DUCKDB_REQUIRED_VERSION = "2.0.0"

K_MIN = 5

QUALITY_CONTRACT_VERSION = "eidos-v0.4-m6-quality-v1"

_SOURCE_ID = re.compile(r"^invented-unit-[0-9]{3}$")

_PROFILE_FIELDS = frozenset({
    "contract_version", "profile_id", "profile_version", "analysis_unit_kind",
    "analysis_unit_id_field", "eligibility_field", "event_time_field", "period",
    "dimension", "contract_rules", "rights_binding",
})

_PROFILE_BINDING_FIELDS = frozenset({
    "rights_manifest_version", "rights_manifest_sha256", "source_id",
    "source_revision", "source_sha256", "terms_id", "terms_version",
})

_OUTPUT_COLUMNS = (
    "metric_id", "period_start_utc", "period_end_utc", "dimension_id",
    "value", "value_state", "numerator", "denominator",
)

_STATUSES = ("known", "unknown", "not_applicable", "missing_field", "empty_value")

class AnalyticsGateError(ValueError):
    """Metadata, rights, or profile checks denied an analytics operation."""

class AnalyticsInputError(ValueError):
    """The authorized invented-ID fixture violated its declared M2 profile."""

class AnalyticsParityError(RuntimeError):
    """Independent DuckDB reference statistics disagreed with M2 calculations."""

class AnalyticsQualityFailure(AnalyticsInputError):
    """Deterministic M6 prepublication check failed for one synthetic run."""

    def __init__(self, reason_code: str, report: dict[str, Any]):
        super().__init__(reason_code)
        self.reason_code = reason_code
        self.report = report

@dataclass(frozen=True)
class AggregateResult:
    artifact_path: Path
    lineage_path: Path
    artifact_sha256: str
    lineage_sha256: str
    profile_sha256: str
    duckdb_version: str

@dataclass(frozen=True)
class _PreparedAggregate:
    rows: list[dict[str, Any]]
    profile: dict[str, Any]
    profile_bytes: bytes
    rights_bytes: bytes
    duckdb_version: str
    source_row_count: int
    statistics: dict[str, Any]
    freshness_record: dict[str, Any]

@dataclass(frozen=True)
class _Unit:
    unit_id: str
    category_status: str
    dimension_id: str | None
    disposition: str
