"""Airflow orchestration for the local, synthetic-only v0.3 batch."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import hashlib
import json
import os
from pathlib import Path
import sys
import re
import tempfile
from typing import Any

import airflow
from airflow.sdk import dag, get_current_context, task
from airflow.sdk.exceptions import AirflowFailException

from eidos.batch.aggregate import ARTIFACT_SCHEMA_VERSION, aggregate_release
from eidos.batch.artifacts import publish_artifact
from eidos.batch.release import MANIFEST_RELATIVE_PATH, RECORD_SCHEMA, load_synthetic_release


PROJECT_ROOT = Path(os.environ.get("EIDOS_PROJECT_ROOT", "/opt/airflow/project"))
ARTIFACT_ROOT = Path(os.environ.get("EIDOS_ARTIFACT_ROOT", "/opt/airflow"))
V03_ARTIFACT_ROOT = ARTIFACT_ROOT / "artifacts" / "v03"
CONFIG_PATH = PROJECT_ROOT / "airflow" / "config" / "aggregate-v1.json"
RELEASE_MANIFEST = PROJECT_ROOT / MANIFEST_RELATIVE_PATH
STAGING_STATES = ("validate_release", "aggregate", "validate_artifact", "publish")
SAFE_RUN_ID = re.compile(r"[^A-Za-z0-9_.:-]")


def _canonical_hash(value: Any) -> str:
    encoded = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def _safe_identifier(value: object) -> str:
    return SAFE_RUN_ID.sub("_", str(value))[:160] or "unknown"


def _status_path() -> Path:
    return V03_ARTIFACT_ROOT / "operator-status" / "latest-attempt.json"


def _read_status() -> dict[str, Any]:
    try:
        value = json.loads(_status_path().read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError):
        return {}
    return value if isinstance(value, dict) else {}


def _write_status(value: dict[str, Any]) -> None:
    path = _status_path()
    root = ARTIFACT_ROOT.absolute()
    if not root.is_absolute() or root != root.resolve(strict=False):
        raise RuntimeError("OPERATOR_STATUS_PATH_INVALID")
    directories = (root / "artifacts", root / "artifacts" / "v03", path.parent)
    if root.is_symlink() or any(directory.is_symlink() for directory in directories):
        raise RuntimeError("OPERATOR_STATUS_PATH_INVALID")
    for directory in directories:
        directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        if directory.is_symlink() or not directory.is_dir():
            raise RuntimeError("OPERATOR_STATUS_PATH_INVALID")
    if path.is_symlink():
        raise RuntimeError("OPERATOR_STATUS_PATH_INVALID")
    descriptor, temporary_name = tempfile.mkstemp(prefix=".latest-attempt-", suffix=".tmp", dir=path.parent)
    temporary = Path(temporary_name)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
            stream.write(json.dumps(value, sort_keys=True, separators=(",", ":")) + "\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def _set_attempt(
    context: dict[str, Any],
    *,
    state: str | None = None,
    error: str | None = None,
    stage_state: str | None = None,
    aggregate_counts: dict[str, object] | None = None,
) -> None:
    dag_run = context.get("dag_run")
    ti = context.get("task_instance")
    run_id = _safe_identifier(getattr(dag_run, "run_id", "unknown"))
    now = _utc_now()
    payload = _read_status()
    attempt = payload.get("latest_attempt")
    if not isinstance(attempt, dict) or attempt.get("attempt_id") != run_id:
        attempt = {
            "attempt_id": run_id,
            "run_key": None,
            "release_id": None,
            "state": "running",
            "attempt_number": 1,
            "started_at": now,
            "finished_at": None,
            "stage_states": {name: "not_run" for name in STAGING_STATES},
            "safe_error_category": None,
        }
    if ti is not None and getattr(ti, "task_id", None) in STAGING_STATES:
        stage_states = dict(attempt.get("stage_states", {}))
        stage_states[ti.task_id] = stage_state or ("failed" if error else "succeeded")
        attempt["stage_states"] = stage_states
    if state is not None:
        attempt["state"] = state
    if error is not None:
        attempt["safe_error_category"] = error
    if aggregate_counts is not None:
        attempt["aggregate_counts"] = aggregate_counts
    if state in {"succeeded", "failed", "cancelled"}:
        attempt["finished_at"] = now
    ti_xcom = None
    if ti is not None:
        try:
            ti_xcom = ti.xcom_pull(task_ids="validate_release", key="return_value")
        except Exception:
            ti_xcom = None
    if isinstance(ti_xcom, dict):
        for key in ("run_key", "release_id"):
            if isinstance(ti_xcom.get(key), str):
                attempt[key] = ti_xcom[key]
    if state == "succeeded" and ti is not None:
        try:
            published = ti.xcom_pull(task_ids="publish", key="return_value")
        except Exception:
            published = None
        if isinstance(published, dict):
            payload["last_successful_artifact"] = {
                key: published[key]
                for key in (
                    "release_id", "run_key", "artifact_schema_version",
                    "artifact_version", "artifact_checksum", "published_at",
                )
                if isinstance(published.get(key), str)
            }
    payload["schema_version"] = 1
    payload["latest_attempt"] = attempt
    _write_status(payload)


def _on_failure(context: dict[str, Any]) -> None:
    ti = context.get("task_instance")
    task_id = getattr(ti, "task_id", "")
    dag_run = context.get("dag_run")
    run_id = _safe_identifier(getattr(dag_run, "run_id", "unknown"))
    existing = _read_status().get("latest_attempt")
    if (
        task_id == "validate_artifact"
        and isinstance(existing, dict)
        and existing.get("attempt_id") == run_id
        and existing.get("state") == "cancelled"
        and isinstance(existing.get("stage_states"), dict)
        and existing["stage_states"].get("validate_artifact") == "cancelled"
    ):
        return
    exception = context.get("exception")
    if ti is not None and getattr(ti, "try_number", 1) <= getattr(ti, "max_tries", 0):
        _set_attempt(context, stage_state="up_for_retry")
        return
    if task_id == "validate_release":
        category = "input_validation"
    elif task_id == "validate_artifact":
        category = "schema_validation"
    elif exception is not None and type(exception).__name__ == "ArtifactValidationError":
        category = "schema_validation"
    else:
        category = "permanent_processing"
    _set_attempt(context, state="failed", error=category)


def _on_success(context: dict[str, Any]) -> None:
    _set_attempt(context, state="succeeded")


def _validate_run_config(context: dict[str, Any]) -> dict[str, bool]:
    dag_run = context.get("dag_run")
    run_conf = getattr(dag_run, "conf", None) or {}
    allowed = {"demo_fail_validation", "demo_cancel_after_aggregate"}
    if not isinstance(run_conf, dict) or set(run_conf) - allowed:
        raise ValueError("RUN_CONFIG_INVALID")
    if any(type(value) is not bool for value in run_conf.values()):
        raise ValueError("RUN_CONFIG_INVALID")
    return run_conf


@dag(
    dag_id="eidos_v03_synthetic_release_batch",
    description="Validate and aggregate the pinned project-owned synthetic fixture.",
    schedule="@daily",
    start_date=datetime(2026, 11, 25, tzinfo=timezone.utc),
    catchup=False,
    is_paused_upon_creation=True,
    max_active_runs=1,
    default_args={"owner": "eidos-local", "retries": 1, "retry_delay": timedelta(seconds=15)},
    on_failure_callback=_on_failure,
    on_success_callback=_on_success,
    tags=["eidos", "synthetic", "local-only"],
)
def eidos_synthetic_release_batch():
    """Run bounded validation, safe aggregation, artifact validation, and publish."""

    @task(task_id="validate_release", on_failure_callback=_on_failure)
    def validate_release() -> dict[str, str]:
        context = get_current_context()
        _set_attempt(context, stage_state="running")
        _validate_run_config(context)
        release = load_synthetic_release(RELEASE_MANIFEST, PROJECT_ROOT)
        if airflow.__version__ != "3.4.0" or sys.version_info[:2] != (3, 11):
            raise ValueError("RUNTIME_VERSION_NOT_PINNED")
        code_revision = os.environ.get("EIDOS_CODE_REVISION", "").strip()
        if not re.fullmatch(r"[0-9a-f]{7,64}", code_revision):
            raise ValueError("CODE_REVISION_NOT_PINNED")
        try:
            config = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
        except (OSError, UnicodeError, json.JSONDecodeError) as error:
            raise ValueError("BATCH_CONFIG_INVALID") from error
        if config != {"artifact_schema_version": ARTIFACT_SCHEMA_VERSION, "transform_version": release.transform_version}:
            raise ValueError("BATCH_CONFIG_INVALID")
        config_sha256 = hashlib.sha256(CONFIG_PATH.read_bytes()).hexdigest()
        run_key = _canonical_hash([
            release.release_id,
            release.source_sha256,
            code_revision,
            release.transform_version,
            ARTIFACT_SCHEMA_VERSION,
            config_sha256,
        ])
        _set_attempt(context, stage_state="succeeded")
        return {
            "release_id": release.release_id,
            "source_sha256": release.source_sha256,
            "transform_version": release.transform_version,
            "code_revision": code_revision,
            "config_sha256": config_sha256,
            "run_key": run_key,
        }

    @task(task_id="aggregate", on_failure_callback=_on_failure)
    def aggregate(validated: dict[str, str]) -> dict[str, object]:
        context = get_current_context()
        _set_attempt(context, stage_state="running")
        release = load_synthetic_release(RELEASE_MANIFEST, PROJECT_ROOT)
        result = aggregate_release(release)
        if result["release_id"] != validated["release_id"] or result["source_sha256"] != validated["source_sha256"]:
            raise ValueError("RELEASE_CHANGED_DURING_RUN")
        counts: dict[str, object] = {"record_count": result["record_count"]}
        for field in ("messages_by_role", "messages_by_locale", "messages_by_time_status"):
            buckets = result[field]
            if isinstance(buckets, dict):
                for key, count in buckets.items():
                    counts[f"{field}_{key}"] = count
        _set_attempt(context, stage_state="succeeded", aggregate_counts={
            key: value for key, value in counts.items() if isinstance(value, int)
        })
        return result

    @task(task_id="validate_artifact", on_failure_callback=_on_failure)
    def validate_artifact(artifact: dict[str, object]) -> dict[str, object]:
        context = get_current_context()
        _set_attempt(context, stage_state="running")
        run_conf = _validate_run_config(context)
        required = {
            "artifact_schema_version", "release_id", "source_sha256", "record_count",
            "messages_by_role", "messages_by_locale", "messages_by_time_status",
        }
        if set(artifact) != required or artifact.get("artifact_schema_version") != ARTIFACT_SCHEMA_VERSION:
            raise ValueError("ARTIFACT_SCHEMA_INVALID")
        if not isinstance(artifact.get("record_count"), int) or artifact["record_count"] < 0:
            raise ValueError("ARTIFACT_SCHEMA_INVALID")
        for field in ("messages_by_role", "messages_by_locale", "messages_by_time_status"):
            counts = artifact.get(field)
            if not isinstance(counts, dict) or any(not isinstance(k, str) or not isinstance(v, int) or v < 0 for k, v in counts.items()):
                raise ValueError("ARTIFACT_SCHEMA_INVALID")
        if run_conf.get("demo_fail_validation") is True:
            raise ValueError("DEMO_FORCED_VALIDATION_FAILURE")
        if run_conf.get("demo_cancel_after_aggregate") is True:
            _set_attempt(context, state="cancelled", error="cancelled", stage_state="cancelled")
            raise AirflowFailException("DEMO_CANCELLED_AFTER_AGGREGATE")
        _set_attempt(context, stage_state="succeeded")
        return artifact

    @task(task_id="publish", on_failure_callback=_on_failure)
    def publish(validated: dict[str, str], artifact: dict[str, object]) -> dict[str, str]:
        context = get_current_context()
        _set_attempt(context, stage_state="running")
        attempt_id = _safe_identifier(context["dag_run"].run_id)
        published = publish_artifact(
            ARTIFACT_ROOT,
            run_key=validated["run_key"],
            attempt_id=attempt_id,
            release_id=validated["release_id"],
            artifact=artifact,
            provenance={
                "code_revision": validated["code_revision"],
                "transform_version": validated["transform_version"],
                "artifact_schema_version": ARTIFACT_SCHEMA_VERSION,
                "config_sha256": validated["config_sha256"],
                "source_sha256": validated["source_sha256"],
                "airflow_version": airflow.__version__,
                "python_version": f"{sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}",
                "manifest_version": "1",
                "record_schema": RECORD_SCHEMA,
                "release_kind": "synthetic",
            },
        )
        _set_attempt(context, stage_state="succeeded")
        return {
            "release_id": published.release_id,
            "run_key": published.run_key,
            "artifact_schema_version": published.artifact_schema_version,
            "artifact_version": published.artifact_version,
            "artifact_checksum": published.artifact_checksum,
            "published_at": published.published_at,
        }

    validated = validate_release()
    summary = aggregate(validated)
    checked = validate_artifact(summary)
    publish(validated, checked)


eidos_synthetic_release_batch()
