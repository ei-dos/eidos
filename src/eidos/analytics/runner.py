"""Run the pinned local, synthetic-only v0.4 aggregate pipeline."""

from __future__ import annotations

from collections.abc import Mapping
import hashlib
import json
from pathlib import Path
import re
import subprocess
import tempfile
import uuid

import duckdb

from eidos.analytics.aggregate import TRANSFORM_VERSION, aggregate_release
from eidos.analytics.artifacts import PublishedArtifact, publish_artifact, stage_attempt
from eidos.analytics.quality import SCHEMA_VERSION, validate_aggregate_rows
from eidos.analytics.release import AnalyticsRelease, load_analytics_release


PINNED_DUCKDB_VERSION = "2.0.1"
CONFIG_RELATIVE_PATH = Path("configs/v04/aggregate-v1.json")
MANIFEST_RELATIVE_PATH = Path("evals/fixtures/v04-analytics-release-v1.json")
_SHA256 = re.compile(r"[0-9a-f]{64}\Z")
_CONFIG_FIELDS = frozenset({
    "config_version", "dimensions", "missing_locale_bucket", "schema_version", "transform_version",
})
_ROW_FIELDS = (
    "source_release_id", "source_sha256", "run_key", "transform_version", "schema_version",
    "dimension", "bucket", "record_count", "denominator",
)


class AnalyticsRunError(RuntimeError):
    """A content-free local analytics failure."""

    def __init__(self, code: str) -> None:
        self.code = code
        super().__init__(code)


def derive_run_key(identity: Mapping[str, str]) -> str:
    """Hash the ordered v0.4 run identity using canonical JSON bytes."""
    fields = (
        "release_id", "source_sha256", "source_manifest_sha256", "code_revision",
        "transform_version", "schema_version", "duckdb_version", "transform_config_sha256",
    )
    if not isinstance(identity, Mapping) or set(identity) != set(fields):
        raise AnalyticsRunError("RUN_IDENTITY_INVALID")
    values = [identity[field] for field in fields]
    if any(not isinstance(value, str) or not value for value in values):
        raise AnalyticsRunError("RUN_IDENTITY_INVALID")
    if not _SHA256.fullmatch(identity["source_sha256"]):
        raise AnalyticsRunError("SOURCE_CHECKSUM_INVALID")
    if not _SHA256.fullmatch(identity["source_manifest_sha256"]):
        raise AnalyticsRunError("SOURCE_MANIFEST_CHECKSUM_INVALID")
    if not _SHA256.fullmatch(identity["transform_config_sha256"]):
        raise AnalyticsRunError("CONFIG_CHECKSUM_INVALID")
    encoded = json.dumps(values, ensure_ascii=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def run_local_analytics(
    repository_root: Path,
    *,
    artifact_root: Path | None = None,
    attempt_id: str | None = None,
    code_revision: str | None = None,
) -> PublishedArtifact:
    """Load the approved fixture, aggregate in DuckDB, and publish one artifact."""
    if not isinstance(repository_root, Path):
        raise AnalyticsRunError("REPOSITORY_PATH_INVALID")
    try:
        root = repository_root.resolve(strict=True)
    except (OSError, RuntimeError):
        raise AnalyticsRunError("REPOSITORY_PATH_INVALID") from None
    if not root.is_dir():
        raise AnalyticsRunError("REPOSITORY_PATH_INVALID")
    output_root = root if artifact_root is None else _validate_artifact_root(root, artifact_root)
    if duckdb.__version__ != PINNED_DUCKDB_VERSION:
        raise AnalyticsRunError("DUCKDB_VERSION_MISMATCH")

    release = load_analytics_release(MANIFEST_RELATIVE_PATH, root)
    config_bytes, config = _load_config(root)
    resolved_revision = code_revision or _git_revision(root)
    if not re.fullmatch(r"[0-9a-f]{40,64}", resolved_revision):
        raise AnalyticsRunError("CODE_REVISION_INVALID")
    identity = {
        "release_id": release.release_id,
        "source_sha256": release.source_sha256,
        "source_manifest_sha256": release.manifest_sha256,
        "code_revision": resolved_revision,
        "transform_version": config["transform_version"],
        "schema_version": config["schema_version"],
        "duckdb_version": duckdb.__version__,
        "transform_config_sha256": hashlib.sha256(config_bytes).hexdigest(),
    }
    run_key = derive_run_key(identity)
    current_attempt = attempt_id or uuid.uuid4().hex
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}", current_attempt):
        raise AnalyticsRunError("ATTEMPT_ID_INVALID")
    stage_attempt(
        output_root,
        run_key=run_key,
        attempt_id=current_attempt,
        release_id=release.release_id,
        state="running",
    )

    try:
        rows = aggregate_release(release, run_key=run_key)
        validate_aggregate_rows(rows, release.record_count)
        with tempfile.TemporaryDirectory(prefix="eidos-v04-aggregate-") as temporary_directory:
            parquet_path = Path(temporary_directory) / "aggregate.parquet"
            _write_parquet(parquet_path, rows)
            parquet_sha256 = _file_sha256(parquet_path)
            artifact_manifest: dict[str, object] = {
                "manifest_version": 1,
                "source_release_id": release.release_id,
                "source_sha256": release.source_sha256,
                "source_manifest_sha256": release.manifest_sha256,
                "run_key": run_key,
                "code_revision": resolved_revision,
                "transform_version": config["transform_version"],
                "schema_version": config["schema_version"],
                "duckdb_version": duckdb.__version__,
                "transform_config_sha256": identity["transform_config_sha256"],
                "parquet_sha256": parquet_sha256,
                "row_count": len(rows),
                "dimensions": sorted({str(row["dimension"]) for row in rows}),
            }
            return publish_artifact(
                output_root,
                run_key=run_key,
                attempt_id=current_attempt,
                release_id=release.release_id,
                parquet_path=parquet_path,
                manifest=artifact_manifest,
            )
    except Exception as error:
        code = _safe_error_code(error)
        try:
            stage_attempt(
                output_root,
                run_key=run_key,
                attempt_id=current_attempt,
                release_id=release.release_id,
                state="failed",
                safe_error_code=code,
            )
        except Exception:
            raise AnalyticsRunError("ATTEMPT_STATUS_WRITE_FAILED") from None
        if isinstance(error, (AnalyticsRunError, ValueError)):
            raise AnalyticsRunError(code) from None
        raise AnalyticsRunError(code) from None


def _load_config(root: Path) -> tuple[bytes, dict[str, object]]:
    path = root / CONFIG_RELATIVE_PATH
    try:
        resolved = path.resolve(strict=True)
        if resolved != path.absolute() or not resolved.is_file():
            raise AnalyticsRunError("CONFIG_PATH_INVALID")
        raw = resolved.read_bytes()
        value = json.loads(raw.decode("utf-8"))
    except AnalyticsRunError:
        raise
    except (OSError, UnicodeError, json.JSONDecodeError):
        raise AnalyticsRunError("CONFIG_INVALID") from None
    if not isinstance(value, dict) or set(value) != _CONFIG_FIELDS:
        raise AnalyticsRunError("CONFIG_INVALID")
    if (
        value["config_version"] != "v04-aggregate-config-1"
        or value["dimensions"] != ["role", "locale", "time_status"]
        or value["missing_locale_bucket"] != "unknown"
        or value["schema_version"] != SCHEMA_VERSION
        or value["transform_version"] != TRANSFORM_VERSION
    ):
        raise AnalyticsRunError("CONFIG_NOT_APPROVED")
    return raw, value


def _write_parquet(path: Path, rows: list[dict[str, object]]) -> None:
    connection = None
    try:
        connection = duckdb.connect(database=":memory:")
        connection.execute(
            "CREATE TABLE aggregate ("
            "source_release_id VARCHAR, source_sha256 VARCHAR, run_key VARCHAR, "
            "transform_version VARCHAR, schema_version VARCHAR, dimension VARCHAR, bucket VARCHAR, "
            "record_count UBIGINT, denominator UBIGINT)"
        )
        connection.executemany(
            "INSERT INTO aggregate VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            [tuple(row[field] for field in _ROW_FIELDS) for row in rows],
        )
        escaped_path = str(path).replace("'", "''")
        connection.execute(f"COPY aggregate TO '{escaped_path}' (FORMAT PARQUET)")
    except Exception:
        raise AnalyticsRunError("PARQUET_WRITE_FAILED") from None
    finally:
        if connection is not None:
            connection.close()


def _git_revision(root: Path) -> str:
    try:
        result = subprocess.run(
            ["git", "rev-parse", "HEAD"], cwd=root, check=True,
            capture_output=True, text=True,
        )
        state = subprocess.run(
            ["git", "status", "--porcelain", "--untracked-files=all"], cwd=root,
            check=True, capture_output=True, text=True,
        )
    except (OSError, subprocess.CalledProcessError):
        raise AnalyticsRunError("CODE_REVISION_UNAVAILABLE") from None
    if state.stdout.strip():
        raise AnalyticsRunError("WORKTREE_NOT_CLEAN")
    return result.stdout.strip()


def _validate_artifact_root(repository_root: Path, artifact_root: Path) -> Path:
    if not isinstance(artifact_root, Path):
        raise AnalyticsRunError("ARTIFACT_ROOT_INVALID")
    try:
        path = artifact_root.resolve(strict=False)
        expected = (repository_root / "artifacts" / "v04").resolve(strict=False)
    except (OSError, RuntimeError):
        raise AnalyticsRunError("ARTIFACT_ROOT_INVALID") from None
    if path != expected:
        raise AnalyticsRunError("ARTIFACT_ROOT_NOT_ALLOWED")
    return repository_root


def _file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    try:
        with path.open("rb") as source:
            while block := source.read(64 * 1024):
                digest.update(block)
    except OSError:
        raise AnalyticsRunError("PARQUET_READ_FAILED") from None
    return digest.hexdigest()


def _safe_error_code(error: Exception) -> str:
    code = getattr(error, "code", None)
    if isinstance(code, str) and re.fullmatch(r"[A-Z0-9_]{1,80}", code):
        return code
    if isinstance(error, OSError):
        return "LOCAL_IO_FAILED"
    if isinstance(error, ValueError):
        return "ANALYTICS_VALIDATION_FAILED"
    return "ANALYTICS_RUN_FAILED"
