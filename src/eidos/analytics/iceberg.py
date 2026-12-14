"""Rights-gated local Iceberg snapshots for the frozen synthetic M2 profile."""

from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
import fcntl
from hashlib import sha256
import json
import os
from pathlib import Path
import tempfile
from typing import Any

from .aggregation import (
    AnalyticsGateError,
    AnalyticsQualityFailure,
    _PreparedAggregate,
    _authorize_current_publication,
    _quality_prepare,
    _write_quarantine,
)

ICEBERG_REQUIRED_VERSION = "0.12.0"
ICEBERG_NAMESPACE = "eidos_analytics"
ICEBERG_TABLE = "synthetic_observation_metrics"
ICEBERG_IDENTIFIER = f"{ICEBERG_NAMESPACE}.{ICEBERG_TABLE}"
_LOCK_SUFFIX = ".publication.lock"
_INTENT_PROPERTY = "eidos.intent_sha256"
_ARTIFACT_PROPERTY = "eidos.aggregate_sha256"
_SOURCE_PROPERTY = "eidos.source_sha256"
_PROFILE_PROPERTY = "eidos.m2_profile_sha256"
_CONFIG_PROPERTY = "eidos.config_sha256"
_CODE_PROPERTY = "eidos.code_version"
_QUALITY_PROPERTY = "eidos.quality_report_sha256"
_FRESHNESS_PROPERTY = "eidos.freshness_reference"


@dataclass(frozen=True)
class IcebergResult:
    catalog_path: Path
    warehouse_path: Path
    current_path: Path
    lineage_path: Path
    snapshot_id: int
    intent_sha256: str
    aggregate_sha256: str
    lineage_sha256: str
    snapshot_created: bool


def _canonical_json(value: Any) -> bytes:
    return (json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False) + "\n").encode()


def _aggregate_sha256(rows: list[dict[str, Any]]) -> str:
    return sha256(_canonical_json(rows)).hexdigest()


def _intent(
    prepared: _PreparedAggregate,
    *,
    code_version: str,
    config_sha256: str,
    aggregate_sha256: str,
    quality_report: dict[str, Any] | None = None,
) -> tuple[str, dict[str, Any]]:
    binding = prepared.profile["rights_binding"]
    values = {
        "source_id": binding["source_id"],
        "source_revision": binding["source_revision"],
        "source_sha256": binding["source_sha256"],
        "rights_manifest_version": binding["rights_manifest_version"],
        "rights_manifest_sha256": binding["rights_manifest_sha256"],
        "terms_id": binding["terms_id"],
        "terms_version": binding["terms_version"],
        "m2_contract_version": prepared.profile["contract_version"],
        "m2_profile_id": prepared.profile["profile_id"],
        "m2_profile_version": prepared.profile["profile_version"],
        "m2_profile_sha256": sha256(prepared.profile_bytes).hexdigest(),
        "code_version": code_version,
        "config_sha256": config_sha256,
        "duckdb_version": prepared.duckdb_version,
        "aggregate_sha256": aggregate_sha256,
        "quality_report_sha256": sha256(_canonical_json(quality_report or {})).hexdigest(),
    }
    return sha256(_canonical_json(values)).hexdigest(), values


def _catalog(catalog_path: Path, warehouse_path: Path):
    try:
        import pyiceberg
        from pyiceberg.catalog.sql import SqlCatalog
    except ImportError as exc:  # pragma: no cover - exercised by setup failures
        raise AnalyticsGateError("install the pinned local Iceberg test profile") from exc
    if pyiceberg.__version__ != ICEBERG_REQUIRED_VERSION:
        raise AnalyticsGateError(f"PyIceberg {ICEBERG_REQUIRED_VERSION} is required for this profile")
    catalog_path.parent.mkdir(parents=True, exist_ok=True)
    warehouse_path.mkdir(parents=True, exist_ok=True)
    catalog = SqlCatalog(
        "eidos_local",
        uri=f"sqlite:///{catalog_path}",
        warehouse=warehouse_path.as_uri(),
    )
    catalog.create_namespace_if_not_exists(ICEBERG_NAMESPACE)
    return catalog


@contextmanager
def _catalog_lock(catalog_path: Path):
    """Serialize the local intent check, Iceberg commit, lineage, and pointer."""
    catalog_path.parent.mkdir(parents=True, exist_ok=True)
    lock_path = catalog_path.with_name(catalog_path.name + _LOCK_SUFFIX)
    with lock_path.open("a+b") as lock_file:
        fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(lock_file.fileno(), fcntl.LOCK_UN)


def _find_intent_snapshot(table, intent_sha256: str, expected: dict[str, Any]):
    matches = []
    for snapshot in table.snapshots():
        summary = snapshot.summary or {}
        if summary.get(_INTENT_PROPERTY) == intent_sha256:
            for key, expected_value in (
                (_ARTIFACT_PROPERTY, expected["aggregate_sha256"]),
                (_SOURCE_PROPERTY, expected["source_sha256"]),
                (_PROFILE_PROPERTY, expected["m2_profile_sha256"]),
                (_CONFIG_PROPERTY, expected["config_sha256"]),
                (_CODE_PROPERTY, expected["code_version"]),
                (_QUALITY_PROPERTY, expected["quality_report_sha256"]),
            ):
                if summary.get(key) != expected_value:
                    raise AnalyticsGateError("Iceberg snapshot intent metadata conflicts")
            matches.append(snapshot)
    if len(matches) > 1:
        raise AnalyticsGateError("duplicate Iceberg publications exist for one intent")
    return matches[0] if matches else None


def _lineage_document(
    intent_sha256: str,
    values: dict[str, Any],
    snapshot_id: int,
    quality_report: dict[str, Any],
) -> dict[str, Any]:
    return {
        "lineage_version": "eidos-iceberg-lineage-v1",
        "intent_sha256": intent_sha256,
        **values,
        "iceberg_catalog": "sqlite-local",
        "iceberg_identifier": ICEBERG_IDENTIFIER,
        "iceberg_snapshot_id": snapshot_id,
        "quality_report": quality_report,
    }


def _install_immutable(path: Path, content: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(prefix=".eidos-stage-", dir=path.parent, delete=False) as stream:
        staged = Path(stream.name)
        stream.write(content)
        stream.flush()
        os.fsync(stream.fileno())
    try:
        try:
            os.link(staged, path)
        except FileExistsError:
            if path.read_bytes() != content:
                raise AnalyticsGateError("immutable Iceberg lineage conflicts with existing bytes")
        directory_fd = os.open(path.parent, os.O_RDONLY)
        try:
            os.fsync(directory_fd)
        finally:
            os.close(directory_fd)
    finally:
        staged.unlink(missing_ok=True)


def _replace_current(path: Path, content: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, raw_path = tempfile.mkstemp(prefix=".eidos-current-", dir=path.parent)
    staged = Path(raw_path)
    try:
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(staged, path)
        directory_fd = os.open(path.parent, os.O_RDONLY)
        try:
            os.fsync(directory_fd)
        finally:
            os.close(directory_fd)
    finally:
        staged.unlink(missing_ok=True)


def _current_snapshot_id(current_path: Path, table) -> int | None:
    if not current_path.exists():
        return None
    try:
        current = json.loads(current_path.read_bytes())
        snapshot_id = current["snapshot_id"]
        if type(snapshot_id) is not int:
            raise ValueError
    except (json.JSONDecodeError, KeyError, TypeError, ValueError) as exc:
        raise AnalyticsGateError("current Iceberg pointer is corrupt") from exc
    if table.snapshot_by_id(snapshot_id) is None:
        raise AnalyticsGateError("current Iceberg pointer names an absent snapshot")
    return snapshot_id


def _should_promote(
    table, current_path: Path, target_snapshot_id: int, target_reference: str
) -> bool:
    current_id = _current_snapshot_id(current_path, table)
    if current_id is None or current_id == target_snapshot_id:
        return True
    try:
        current_snapshot = table.snapshot_by_id(current_id)
        current_reference = (current_snapshot.summary or {}).get(_FRESHNESS_PROPERTY)
        if current_reference is None:
            # A pre-M6 snapshot has no comparable immutable timestamp. Keep it
            # current until a separate explicitly authorized promotion occurs.
            return False
        if current_reference is not None:
            current_time = datetime.fromisoformat(current_reference.replace("Z", "+00:00"))
            target_time = datetime.fromisoformat(target_reference.replace("Z", "+00:00"))
            if (current_time.tzinfo is None or current_time.utcoffset() is None
                    or target_time.tzinfo is None or target_time.utcoffset() is None):
                raise ValueError("timezone required")
            target_utc = target_time.astimezone(timezone.utc)
            current_utc = current_time.astimezone(timezone.utc)
            if target_utc != current_utc:
                return target_utc > current_utc
    except (AttributeError, TypeError, ValueError) as exc:
        raise AnalyticsGateError("current Iceberg freshness metadata is corrupt") from exc
    snapshot_ids = [snapshot.snapshot_id for snapshot in table.snapshots()]
    if current_id not in snapshot_ids or target_snapshot_id not in snapshot_ids:
        raise AnalyticsGateError("current or target Iceberg snapshot is absent")
    return snapshot_ids.index(target_snapshot_id) >= snapshot_ids.index(current_id)


def _publish_prepared(
    *,
    prepared: _PreparedAggregate,
    intent_sha256: str,
    values: dict[str, Any],
    aggregate_sha256: str,
    quality_report: dict[str, Any],
    rights_manifest_path: Path,
    evaluated_at: datetime,
    code_version: str,
    config_sha256: str,
    catalog_path: Path,
    warehouse_path: Path,
    current_path: Path,
    lineage_dir: Path,
    arrow_module,
) -> IcebergResult:
    """Commit or reuse an intent while caller holds the catalog lock."""
    catalog = _catalog(catalog_path, warehouse_path)
    if catalog.table_exists(ICEBERG_IDENTIFIER):
        table = catalog.load_table(ICEBERG_IDENTIFIER)
    else:
        publication_rows = [dict(row, intent_sha256=intent_sha256) for row in prepared.rows]
        arrow_table = arrow_module.Table.from_pylist(publication_rows)
        table = catalog.create_table_if_not_exists(ICEBERG_IDENTIFIER, schema=arrow_table.schema)

    snapshot = _find_intent_snapshot(table, intent_sha256, values)
    snapshot_created = snapshot is None
    if snapshot is None:
        publication_rows = [dict(row, intent_sha256=intent_sha256) for row in prepared.rows]
        arrow_table = arrow_module.Table.from_pylist(publication_rows)
        snapshot_properties = {
            _INTENT_PROPERTY: intent_sha256,
            _ARTIFACT_PROPERTY: aggregate_sha256,
            _SOURCE_PROPERTY: values["source_sha256"],
            _PROFILE_PROPERTY: values["m2_profile_sha256"],
            _CONFIG_PROPERTY: config_sha256,
            _CODE_PROPERTY: code_version,
            _QUALITY_PROPERTY: values["quality_report_sha256"],
            _FRESHNESS_PROPERTY: quality_report["freshness_reference"],
        }
        # Each new intent is one append-only Iceberg snapshot. current.json
        # selects its aggregate rows by intent_sha256 without rewriting history.
        _authorize_current_publication(
            rights_manifest_path=rights_manifest_path,
            accepted_rights_bytes=prepared.rights_bytes,
            profile=prepared.profile,
            evaluated_at=evaluated_at,
        )
        table.append(arrow_table, snapshot_properties=snapshot_properties)
        table = catalog.load_table(ICEBERG_IDENTIFIER)
        snapshot = _find_intent_snapshot(table, intent_sha256, values)
        if snapshot is None:
            raise AnalyticsGateError("Iceberg append returned without the expected snapshot")

    lineage_path = lineage_dir / f"{intent_sha256}.json"
    lineage_bytes = _canonical_json(_lineage_document(
        intent_sha256, values, snapshot.snapshot_id, quality_report
    ))
    _authorize_current_publication(
        rights_manifest_path=rights_manifest_path,
        accepted_rights_bytes=prepared.rights_bytes,
        profile=prepared.profile,
        evaluated_at=evaluated_at,
    )
    if _should_promote(
        table, current_path, snapshot.snapshot_id, quality_report["freshness_reference"]
    ):
        _install_immutable(lineage_path, lineage_bytes)
        current_bytes = _canonical_json({
            "pointer_version": "eidos-iceberg-current-v1",
            "table_identifier": ICEBERG_IDENTIFIER,
            "snapshot_id": snapshot.snapshot_id,
            "intent_sha256": intent_sha256,
            "aggregate_sha256": aggregate_sha256,
            "source_sha256": values["source_sha256"],
            "config_sha256": config_sha256,
        })
        _replace_current(current_path, current_bytes)
    else:
        _install_immutable(lineage_path, lineage_bytes)

    return IcebergResult(
        catalog_path=catalog_path,
        warehouse_path=warehouse_path,
        current_path=current_path,
        lineage_path=lineage_path,
        snapshot_id=snapshot.snapshot_id,
        intent_sha256=intent_sha256,
        aggregate_sha256=aggregate_sha256,
        lineage_sha256=sha256(lineage_bytes).hexdigest(),
        snapshot_created=snapshot_created,
    )


def run_iceberg_aggregation(
    *,
    payload_path: Path,
    rights_manifest_path: Path,
    profile_path: Path,
    catalog_path: Path,
    warehouse_path: Path,
    current_path: Path,
    lineage_dir: Path,
    evaluated_at: datetime,
    code_version: str,
    config_sha256: str,
    run_id: str = "local-manual",
    data_interval_end: datetime | None = None,
    logical_date: datetime | None = None,
) -> IcebergResult:
    """Create or reuse one rights-authorized local snapshot for this intent."""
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
        _write_quarantine(current_path.parent, run_id=run_id, report=exc.report)
        raise
    aggregate_sha256 = _aggregate_sha256(prepared.rows)
    intent_sha256, values = _intent(
        prepared,
        code_version=code_version,
        config_sha256=config_sha256,
        aggregate_sha256=aggregate_sha256,
        quality_report=quality_report,
    )
    try:
        import pyarrow as pa
    except ImportError as exc:  # pragma: no cover - exercised by setup failures
        raise AnalyticsGateError("install the pinned PyIceberg pyarrow/sql-sqlite profile") from exc

    catalog_path = catalog_path.resolve()
    warehouse_path = warehouse_path.resolve()
    current_path = current_path.resolve()
    lineage_dir = lineage_dir.resolve()
    with _catalog_lock(catalog_path):
        return _publish_prepared(
            prepared=prepared,
            intent_sha256=intent_sha256,
            values=values,
            aggregate_sha256=aggregate_sha256,
            quality_report=quality_report,
            rights_manifest_path=rights_manifest_path,
            evaluated_at=evaluated_at,
            code_version=code_version,
            config_sha256=config_sha256,
            catalog_path=catalog_path,
            warehouse_path=warehouse_path,
            current_path=current_path,
            lineage_dir=lineage_dir,
            arrow_module=pa,
        )
