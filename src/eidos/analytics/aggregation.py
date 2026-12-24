"""Rights-gated synthetic analytics preparation and publication orchestration.

The source gate, pure calculation and quality decisions have separate modules;
the public aggregation entry points and frozen fixture contracts are unchanged.
"""
from __future__ import annotations

import json
import os
import re
import tempfile
from datetime import datetime
from hashlib import sha256
from pathlib import Path
from typing import Any

from .calculation import _aggregate_rows as _aggregate_rows
from .calculation import _category_status as _category_status
from .calculation import _duckdb_statistics as _duckdb_statistics
from .calculation import _metric_row as _metric_row
from .calculation import _normalize_units as _normalize_units
from .calculation import _statistics as _statistics
from .calculation import _suppress_small_children as _suppress_small_children
from .contracts import _OUTPUT_COLUMNS as _OUTPUT_COLUMNS
from .contracts import _PROFILE_BINDING_FIELDS as _PROFILE_BINDING_FIELDS
from .contracts import _PROFILE_FIELDS as _PROFILE_FIELDS
from .contracts import _SOURCE_ID as _SOURCE_ID
from .contracts import _STATUSES as _STATUSES
from .contracts import DUCKDB_REQUIRED_VERSION as DUCKDB_REQUIRED_VERSION
from .contracts import K_MIN as K_MIN
from .contracts import M2_CONTRACT_VERSION as M2_CONTRACT_VERSION
from .contracts import M2_PROFILE_ID as M2_PROFILE_ID
from .contracts import M2_PROFILE_SHA256 as M2_PROFILE_SHA256
from .contracts import M2_PROFILE_V2_ID as M2_PROFILE_V2_ID
from .contracts import M2_PROFILE_V2_SHA256 as M2_PROFILE_V2_SHA256
from .contracts import M2_PROFILE_V2_VERSION as M2_PROFILE_V2_VERSION
from .contracts import M2_PROFILE_VERSION as M2_PROFILE_VERSION
from .contracts import M6_FRESHNESS_SIDECAR_SHA256 as M6_FRESHNESS_SIDECAR_SHA256
from .contracts import QUALITY_CONTRACT_VERSION as QUALITY_CONTRACT_VERSION
from .contracts import AggregateResult as AggregateResult
from .contracts import AnalyticsGateError as AnalyticsGateError
from .contracts import AnalyticsInputError as AnalyticsInputError
from .contracts import AnalyticsParityError as AnalyticsParityError
from .contracts import AnalyticsQualityFailure as AnalyticsQualityFailure
from .contracts import _PreparedAggregate as _PreparedAggregate
from .contracts import _Unit as _Unit
from .quality import _input_quality_reason as _input_quality_reason
from .quality import _quality_report as _quality_report
from .quality import _resolve_freshness_reference as _resolve_freshness_reference
from .source_profile import _APPROVED_INPUTS as _APPROVED_INPUTS
from .source_profile import _FIXTURE_DIR as _FIXTURE_DIR
from .source_profile import _M6_FRESHNESS_SIDECAR as _M6_FRESHNESS_SIDECAR
from .source_profile import _PROJECT_ROOT as _PROJECT_ROOT
from .source_profile import _assert_binding as _assert_binding
from .source_profile import _assert_regular_fixture_file as _assert_regular_fixture_file
from .source_profile import _authorize as _authorize
from .source_profile import _lexical_absolute as _lexical_absolute
from .source_profile import _load_freshness_record as _load_freshness_record
from .source_profile import _load_profile as _load_profile
from .source_profile import _period as _period
from .source_profile import _source_from_binding as _source_from_binding
from .source_profile import _strict_json_object as _strict_json_object
from .source_profile import assert_approved_payload_path as assert_approved_payload_path
from .source_profile import assert_approved_source_paths as assert_approved_source_paths


def _quality_prepare(
    *, data_interval_end: datetime | None = None, logical_date: datetime | None = None,
    **kwargs: Any,
) -> tuple[_PreparedAggregate, dict[str, Any]]:
    """Prepare and verify an aggregate, mapping data failures to stable M6 codes."""
    reference, kind = _resolve_freshness_reference(
        data_interval_end=data_interval_end, logical_date=logical_date,
    )
    try:
        prepared = _prepare_aggregate(**kwargs)
    except AnalyticsInputError as exc:
        reason = _input_quality_reason(exc)
        raise AnalyticsQualityFailure(reason, {
            "quality_contract_version": QUALITY_CONTRACT_VERSION,
            "passed": False,
            "reason_code": reason,
        }) from exc
    except AnalyticsParityError as exc:
        raise AnalyticsQualityFailure("m2_regeneration_parity_mismatch", {
            "quality_contract_version": QUALITY_CONTRACT_VERSION,
            "passed": False,
            "reason_code": "m2_regeneration_parity_mismatch",
        }) from exc
    return prepared, _quality_report(
        prepared, freshness_reference=reference, freshness_reference_kind=kind
    )

def _write_quarantine(root: Path, *, run_id: str, report: dict[str, Any]) -> Path:
    """Atomically record a sanitized deterministic prepublication failure."""
    if not isinstance(run_id, str) or not run_id.strip():
        raise AnalyticsGateError("quarantine requires a nonempty immutable run ID")
    run_id_sha256 = sha256(run_id.encode("utf-8")).hexdigest()
    document = {
        "quarantine_version": "eidos-analytics-quarantine-v1",
        "run_id": run_id,
        "run_id_sha256": run_id_sha256,
        **report,
    }
    content = (json.dumps(document, sort_keys=True, separators=(",", ":"), allow_nan=False) + "\n").encode()
    destination = root / "quarantine" / f"{run_id_sha256}.json"
    destination.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(prefix=".eidos-quarantine-", dir=destination.parent, delete=False) as stream:
        staged = Path(stream.name)
        stream.write(content)
        stream.flush()
        os.fsync(stream.fileno())
    try:
        try:
            os.link(staged, destination)
        except FileExistsError:
            if destination.read_bytes() != content:
                raise AnalyticsGateError("quarantine record conflicts with existing run bytes")
        directory_fd = os.open(destination.parent, os.O_RDONLY)
        try:
            os.fsync(directory_fd)
        finally:
            os.close(directory_fd)
    finally:
        staged.unlink(missing_ok=True)
    return destination

def _write_parquet(path: Path, rows: list[dict[str, Any]]) -> str:
    import duckdb

    if duckdb.__version__ != DUCKDB_REQUIRED_VERSION:
        raise AnalyticsGateError(f"DuckDB {DUCKDB_REQUIRED_VERSION} is required for this profile")
    with duckdb.connect(":memory:") as connection:
        connection.execute(
            "CREATE TABLE aggregates (metric_id VARCHAR, period_start_utc VARCHAR, "
            "period_end_utc VARCHAR, dimension_id VARCHAR, value DOUBLE, "
            "value_state VARCHAR, numerator DOUBLE, denominator DOUBLE)"
        )
        connection.executemany(
            "INSERT INTO aggregates VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            [tuple(row[column] for column in _OUTPUT_COLUMNS) for row in rows],
        )
        destination = str(path).replace("'", "''")
        connection.execute(f"COPY aggregates TO '{destination}' (FORMAT PARQUET, COMPRESSION ZSTD)")
    return duckdb.__version__

def _prepare_aggregate(
    *,
    payload_path: Path,
    rights_manifest_path: Path,
    profile_path: Path,
    evaluated_at: datetime,
    code_version: str,
    config_sha256: str,
) -> _PreparedAggregate:
    """Read and calculate M2 only after the bound M4 read decision passes."""
    if not code_version.strip() or not re.fullmatch(r"[0-9a-f]{64}", config_sha256):
        raise AnalyticsGateError("code/config lineage is incomplete")
    expected_profile_id = assert_approved_source_paths(
        payload_path, rights_manifest_path, profile_path
    )
    rights_bytes = rights_manifest_path.read_bytes()
    profile_bytes = profile_path.read_bytes()
    profile = _load_profile(profile_bytes, expected_profile_id=expected_profile_id)
    first_decision = _authorize(rights_bytes, profile, evaluated_at)
    if not first_decision.read_transform.allowed:
        raise AnalyticsGateError("M4 denied source read/transform")
    freshness_record = _load_freshness_record(
        source=_source_from_binding(profile["rights_binding"]),
        rights_bytes=rights_bytes,
        profile_bytes=profile_bytes,
    )

    # No source payload access occurs above this line.
    payload_bytes = payload_path.read_bytes()
    binding = profile["rights_binding"]
    if sha256(payload_bytes).hexdigest() != binding["source_sha256"]:
        raise AnalyticsGateError("source payload checksum differs from the M2/M4 binding")
    document = _strict_json_object(payload_bytes, "synthetic source release")
    if set(document) != {"profile_id", "records"} or document.get("profile_id") != profile["profile_id"]:
        raise AnalyticsInputError("source release does not match the synthetic M2 profile")
    units = _normalize_units(document.get("records"), profile)
    python_stats = _statistics(units, profile)
    duckdb_stats, duckdb_version = _duckdb_statistics(units, profile)
    if python_stats != duckdb_stats:
        raise AnalyticsParityError("DuckDB reference statistics differ from M2 calculation")
    return _PreparedAggregate(
        rows=_aggregate_rows(python_stats, profile),
        profile=profile,
        profile_bytes=profile_bytes,
        rights_bytes=rights_bytes,
        duckdb_version=duckdb_version,
        source_row_count=len(document["records"]),
        statistics=python_stats,
        freshness_record=freshness_record,
    )

def _authorize_current_publication(
    *,
    rights_manifest_path: Path,
    accepted_rights_bytes: bytes,
    profile: dict[str, Any],
    evaluated_at: datetime,
) -> None:
    """Re-read exact M4 bytes at the publication boundary and fail closed."""
    current_rights_bytes = rights_manifest_path.read_bytes()
    if current_rights_bytes != accepted_rights_bytes:
        raise AnalyticsGateError("M4 manifest changed before local publication")
    decision = _authorize(current_rights_bytes, profile, evaluated_at)
    if not decision.local_publication.allowed:
        raise AnalyticsGateError("M4 denied local aggregate publication")

def run_aggregation(
    *,
    payload_path: Path,
    rights_manifest_path: Path,
    profile_path: Path,
    artifact_path: Path,
    evaluated_at: datetime,
    code_version: str,
    config_sha256: str,
    run_id: str = "local-manual",
    data_interval_end: datetime | None = None,
    logical_date: datetime | None = None,
) -> AggregateResult:
    """Run the frozen synthetic profile with read and publication gates.

    Rights and M2 metadata are opened first. The source payload is opened only
    after the exact M4 read/transform decision and M2 binding are accepted. A
    second M4 decision is required before any Parquet or lineage output is
    written. Existing outputs are never overwritten.
    """
    assert_approved_source_paths(payload_path, rights_manifest_path, profile_path)
    forbidden = {payload_path.resolve(), rights_manifest_path.resolve(), profile_path.resolve()}
    artifact_path = artifact_path.resolve()
    lineage_path = artifact_path.with_suffix(".lineage.json")
    if artifact_path in forbidden or lineage_path in forbidden:
        raise AnalyticsGateError("output paths must be separate from source and rights metadata")

    try:
        prepared, quality_report = _quality_prepare(
            payload_path=payload_path,
            rights_manifest_path=rights_manifest_path,
            profile_path=profile_path,
            evaluated_at=evaluated_at,
            code_version=code_version,
            config_sha256=config_sha256,
            data_interval_end=data_interval_end,
            logical_date=logical_date,
        )
    except AnalyticsQualityFailure as exc:
        _write_quarantine(artifact_path.parent, run_id=run_id, report=exc.report)
        raise
    rows = prepared.rows
    profile = prepared.profile
    profile_bytes = prepared.profile_bytes
    rights_bytes = prepared.rights_bytes
    duckdb_version = prepared.duckdb_version
    binding = profile["rights_binding"]

    artifact_path.parent.mkdir(parents=True, exist_ok=True)
    if artifact_path.exists() or lineage_path.exists():
        raise FileExistsError("aggregate output or lineage already exists")
    with tempfile.TemporaryDirectory(prefix="eidos-analytics-stage-", dir=artifact_path.parent) as staging:
        staged_artifact = Path(staging) / "aggregate.parquet"
        _write_parquet(staged_artifact, rows)
        artifact_sha = sha256(staged_artifact.read_bytes()).hexdigest()
        lineage = {
            "lineage_version": "eidos-analytics-lineage-v1",
            "source_id": binding["source_id"],
            "source_revision": binding["source_revision"],
            "source_sha256": binding["source_sha256"],
            "rights_manifest_version": binding["rights_manifest_version"],
            "rights_manifest_sha256": binding["rights_manifest_sha256"],
            "terms_id": binding["terms_id"],
            "terms_version": binding["terms_version"],
            "m2_contract_version": profile["contract_version"],
            "m2_profile_id": profile["profile_id"],
            "m2_profile_version": profile["profile_version"],
            "m2_profile_sha256": sha256(profile_bytes).hexdigest(),
            "code_version": code_version,
            "config_sha256": config_sha256,
            "duckdb_version": duckdb_version,
            "artifact_sha256": artifact_sha,
            "quality_report": quality_report,
        }
        lineage_bytes = (json.dumps(lineage, sort_keys=True, separators=(",", ":")) + "\n").encode()
        staged_lineage = Path(staging) / "aggregate.lineage.json"
        with staged_lineage.open("xb") as stream:
            stream.write(lineage_bytes)
            stream.flush()
            os.fsync(stream.fileno())

        # Re-read the canonical manifest immediately before publication. The
        # read-time bytes cannot establish that rights remain current after
        # payload processing and aggregate calculation.
        _authorize_current_publication(
            rights_manifest_path=rights_manifest_path,
            accepted_rights_bytes=rights_bytes,
            profile=profile,
            evaluated_at=evaluated_at,
        )

        artifact_installed = False
        try:
            os.link(staged_artifact, artifact_path)
            artifact_installed = True
            os.link(staged_lineage, lineage_path)
        except BaseException:
            if artifact_installed:
                artifact_path.unlink(missing_ok=True)
            raise
        directory_fd = os.open(artifact_path.parent, os.O_RDONLY)
        try:
            os.fsync(directory_fd)
        finally:
            os.close(directory_fd)

    return AggregateResult(
        artifact_path=artifact_path,
        lineage_path=lineage_path,
        artifact_sha256=artifact_sha,
        lineage_sha256=sha256(lineage_bytes).hexdigest(),
        profile_sha256=sha256(profile_bytes).hexdigest(),
        duckdb_version=duckdb_version,
    )
