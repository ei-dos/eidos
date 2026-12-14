"""Retry-safe batch stages and atomic publication with immutable lineage."""

from __future__ import annotations

from hashlib import sha256
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import tempfile
from contextlib import contextmanager
from typing import Any, Callable

import fcntl

from .release import validate_release
from .quality import (
    FRESHNESS_MAX_AGE,
    FRESHNESS_POLICY_VERSION,
    QUALITY_POLICY_VERSION,
    QualityReport,
    QualityValidationError,
    evaluate_batch_quality,
    normalize_utc,
    quality_decision_id,
    resolve_freshness_reference,
    validate_batch_document,
)

TRANSFORM_VERSION = "eidos-batch-transform-v1"


class BatchError(ValueError):
    """A batch attempt failed closed before publishing."""


class BatchCancelled(BatchError):
    """A cooperative cancellation was accepted before publication."""


class BatchQualityFailure(BatchError):
    """A deterministic quality decision failed before publication."""

    def __init__(self, report: dict[str, Any]):
        self.report = report
        reasons = ",".join(report["reason_codes"])
        super().__init__(f"batch quality failed: {reasons}")


def _safe_run_id(run_id: str) -> str:
    return sha256(run_id.encode("utf-8")).hexdigest()


@contextmanager
def _publication_lock(output_root: Path, safe_run_id: str):
    lock_path = output_root / "locks" / f"{safe_run_id}.lock"
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    with lock_path.open("a+b") as stream:
        fcntl.flock(stream.fileno(), fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(stream.fileno(), fcntl.LOCK_UN)


def request_cancellation(*, output_root: Path, run_id: str) -> dict[str, Any]:
    """Accept cancellation only before publication, synchronized with commit."""
    if not isinstance(run_id, str) or not run_id.strip():
        raise BatchError("run_id must be a non-empty string")
    safe_id = _safe_run_id(run_id)
    with _publication_lock(output_root, safe_id):
        current_path = output_root / "current.json"
        if current_path.exists():
            current = json.loads(current_path.read_bytes())
            if current.get("run_id") == run_id:
                return {"accepted": False, "reason": "already_published"}
        if list((output_root / "lineage").glob(f"{safe_id}-*.json")):
            return {"accepted": False, "reason": "already_published"}
        cancel_path = output_root / "cancellations" / f"{safe_id}.json"
        cancel_path.parent.mkdir(parents=True, exist_ok=True)
        marker = {"run_id": run_id, "accepted": True}
        marker_bytes = (json.dumps(marker, sort_keys=True, separators=(",", ":")) + "\n").encode()
        if cancel_path.exists():
            if cancel_path.read_bytes() != marker_bytes:
                raise BatchError("existing cancellation marker is corrupt or conflicts with this run")
            return {"accepted": True, "reason": "cancelled_before_publish"}
        _atomic_write(cancel_path, marker_bytes)
        return {"accepted": True, "reason": "cancelled_before_publish"}


def validate_input(payload: bytes) -> dict[str, Any]:
    try:
        return validate_batch_document(payload)
    except QualityValidationError as exc:
        raise BatchError(str(exc)) from exc


def transform(doc: dict[str, Any]) -> bytes:
    """Produce deterministic normalized bytes without mutating source material."""
    return (json.dumps(doc, ensure_ascii=False, sort_keys=True, separators=(",", ":")) + "\n").encode()


def quality(payload: bytes) -> None:
    try:
        validate_batch_document(payload)
    except QualityValidationError as exc:
        raise BatchError(str(exc)) from exc


def _atomic_write(path: Path, content: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def _install_immutable(path: Path, content: bytes) -> None:
    """Stage complete bytes then atomically install without replacing a peer."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as stream:
            remaining = memoryview(content)
            while remaining:
                written = os.write(stream.fileno(), remaining)
                if written <= 0:
                    raise OSError("short write while staging immutable batch file")
                remaining = remaining[written:]
            stream.flush()
            os.fsync(stream.fileno())
        try:
            os.link(temporary, path)
        except FileExistsError:
            if path.read_bytes() != content:
                raise BatchError("immutable batch file exists with conflicting bytes")
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def transform_source(payload: bytes) -> bytes:
    """Produce deterministic bytes; schema defects are left for the quarantine gate."""
    try:
        document = json.loads(payload.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return payload
    return transform(document)


def quality_gate(*, source_payload: bytes, artifact_payload: bytes, manifest: Any,
                 freshness_reference: datetime, freshness_reference_kind: str,
                 output_root: Path) -> dict[str, Any]:
    """Record deterministic failures in quarantine before raising to Airflow."""
    decision = evaluate_batch_quality(
        source_payload=source_payload,
        artifact_payload=artifact_payload,
        manifest=manifest,
        freshness_reference=freshness_reference,
        freshness_reference_kind=freshness_reference_kind,
    ).as_dict()
    if decision["quality_decision"] == "fail":
        encoded = (json.dumps(decision, sort_keys=True, separators=(",", ":")) + "\n").encode()
        quarantine = output_root / "quarantine" / f"{decision['quality_decision_id']}.json"
        _install_immutable(quarantine, encoded)
        raise BatchQualityFailure(decision)
    return decision


def _validate_quality_report(*, quality_report: dict[str, Any], transformed: bytes,
                             manifest: Any) -> None:
    digest = sha256(transformed).hexdigest()
    if quality_report.get("quality_decision") != "pass" or quality_report.get("reason_codes") != []:
        raise BatchError("only a passing quality report can authorize publication")
    if quality_report.get("quality_decision_id") != quality_decision_id(quality_report):
        raise BatchError("quality report decision ID is invalid")
    if quality_report.get("quality_policy_version") != QUALITY_POLICY_VERSION:
        raise BatchError("quality report policy version is unsupported")
    if quality_report.get("freshness_policy_version") != FRESHNESS_POLICY_VERSION:
        raise BatchError("freshness policy version is unsupported")
    if quality_report.get("freshness_max_age_seconds") != int(FRESHNESS_MAX_AGE.total_seconds()):
        raise BatchError("freshness report age limit does not match its version")
    if quality_report.get("release_id") != manifest.release_id:
        raise BatchError("quality report release ID does not match manifest")
    if quality_report.get("release_sha256") != manifest.payload_sha256:
        raise BatchError("quality report release checksum does not match manifest")
    if quality_report.get("artifact_sha256") != digest:
        raise BatchError("quality report artifact checksum does not match transformed bytes")
    artifact_schema = validate_input(transformed)["schema_version"]
    if quality_report.get("artifact_schema_version") != artifact_schema:
        raise BatchError("quality report artifact schema does not match transformed bytes")
    if quality_report.get("manifest_frozen_at") is None or quality_report.get("freshness_reference") is None:
        raise BatchError("quality report freshness timestamps are incomplete")
    if quality_report.get("freshness_reference_kind") not in ("data_interval_end", "logical_date"):
        raise BatchError("quality report freshness reference kind is unsupported")
    if quality_report.get("source_row_count") != quality_report.get("artifact_row_count"):
        raise BatchError("quality report row counts do not match")
    try:
        frozen_at = normalize_utc(datetime.fromisoformat(manifest.frozen_at.replace("Z", "+00:00")))
        reported_frozen = normalize_utc(datetime.fromisoformat(quality_report["manifest_frozen_at"].replace("Z", "+00:00")))
        reference = normalize_utc(datetime.fromisoformat(quality_report["freshness_reference"].replace("Z", "+00:00")))
    except (AttributeError, TypeError, ValueError) as exc:
        raise BatchError("quality report freshness timestamps are invalid") from exc
    if reported_frozen != frozen_at or reference < frozen_at or reference - frozen_at > FRESHNESS_MAX_AGE:
        raise BatchError("quality report freshness decision does not match the frozen manifest")


def publish_batch(*, transformed: bytes, output_root: Path, manifest: Any,
                  run_id: str, attempt: int, logical_date: str,
                  quality_report: dict[str, Any],
                  code_version: str, schema_version: str,
                  config_sha256: str, transform_version: str = TRANSFORM_VERSION) -> dict[str, Any]:
    """Validate and atomically publish one Airflow or local batch attempt."""
    if attempt < 1 or not all((run_id, logical_date, code_version, schema_version, config_sha256,
                               transform_version, manifest.source_id, manifest.revision)):
        raise BatchError("run lineage is incomplete")
    try:
        incoming_dt = datetime.fromisoformat(logical_date.replace("Z", "+00:00")).astimezone(timezone.utc)
    except ValueError as exc:
        raise BatchError("logical_date must be ISO-8601") from exc
    quality(transformed)
    digest = sha256(transformed).hexdigest()
    _validate_quality_report(quality_report=quality_report, transformed=transformed, manifest=manifest)
    safe_run_id = _safe_run_id(run_id)
    intent_path = output_root / "intents" / f"{safe_run_id}.json"
    intent = {"run_id": run_id, "logical_date": incoming_dt.isoformat(),
              "release_id": manifest.release_id,
              "release_source_id": manifest.source_id, "release_revision": manifest.revision,
              "release_sha256": manifest.payload_sha256, "transform_version": transform_version,
              "code_version": code_version,
              "schema_version": schema_version, "config_sha256": config_sha256,
              "quality_decision_id": quality_report["quality_decision_id"],
              "quality_policy_version": quality_report["quality_policy_version"],
              "freshness_policy_version": quality_report["freshness_policy_version"],
              "freshness_reference": quality_report["freshness_reference"],
              "artifact_sha256": digest}
    intent_bytes = (json.dumps(intent, sort_keys=True, separators=(",", ":")) + "\n").encode()
    artifact = output_root / "batches" / f"{safe_run_id}-{digest}.json"
    lineage = {"release_id": manifest.release_id, "release_source_id": manifest.source_id,
               "release_revision": manifest.revision, "transform_version": transform_version,
               "release_sha256": manifest.payload_sha256,
               "source_schema_version": quality_report["source_schema_version"],
               "artifact_schema_version": quality_report["artifact_schema_version"],
               "run_id": run_id, "attempt": attempt, "logical_date": logical_date,
               "code_version": code_version, "schema_version": schema_version,
               "config_sha256": config_sha256,
               "quality_decision": quality_report["quality_decision"],
               "quality_decision_id": quality_report["quality_decision_id"],
               "quality_policy_version": quality_report["quality_policy_version"],
               "freshness_policy_version": quality_report["freshness_policy_version"],
               "freshness_max_age_seconds": quality_report["freshness_max_age_seconds"],
               "manifest_frozen_at": quality_report["manifest_frozen_at"],
               "freshness_reference": quality_report["freshness_reference"],
               "freshness_reference_kind": quality_report["freshness_reference_kind"],
               "freshness_age_seconds": quality_report["freshness_age_seconds"],
               "source_row_count": quality_report["source_row_count"],
               "artifact_row_count": quality_report["artifact_row_count"],
               "artifact_sha256": digest,
               "artifact": str(artifact.relative_to(output_root))}
    encoded = (json.dumps(lineage, sort_keys=True, separators=(",", ":")) + "\n").encode()
    with _publication_lock(output_root, safe_run_id):
        cancel_path = output_root / "cancellations" / f"{safe_run_id}.json"
        if cancel_path.exists():
            raise BatchCancelled("batch run was cancelled before publication")
        if not intent_path.exists():
            _install_immutable(intent_path, intent_bytes)
        elif intent_path.read_bytes() != intent_bytes:
            raise BatchError("run_id is already bound to a different immutable intent")
        artifact.parent.mkdir(parents=True, exist_ok=True)
        if artifact.exists():
            if artifact.read_bytes() != transformed:
                raise BatchError("same run intent resolved to inconsistent artifact bytes")
        else:
            _install_immutable(artifact, transformed)
        lineage_path = output_root / "lineage" / f"{safe_run_id}-{attempt}.json"
        _atomic_write(lineage_path, encoded)
        with _publication_lock(output_root, "current-pointer"):
            current_path = output_root / "current.json"
            if not current_path.exists():
                _atomic_write(current_path, encoded)
            else:
                current = json.loads(current_path.read_bytes())
                try:
                    current_dt = datetime.fromisoformat(current["logical_date"].replace("Z", "+00:00")).astimezone(timezone.utc)
                except (KeyError, ValueError) as exc:
                    raise BatchError("current publication lineage has invalid logical_date") from exc
                if incoming_dt >= current_dt:
                    _atomic_write(current_path, encoded)
    return lineage


def run_batch(*, payload_path: Path, manifest_path: Path, output_root: Path,
              run_id: str, attempt: int, logical_date: str,
              code_version: str, schema_version: str,
              config_sha256: str, transform_fn: Callable[[dict[str, Any]], bytes] = transform,
              transform_version: str = TRANSFORM_VERSION) -> dict[str, Any]:
    """Execute one idempotent intent. A rerun must reproduce the same artifact."""
    if not run_id or attempt < 1 or not code_version or not schema_version:
        raise BatchError("run lineage is incomplete")
    manifest, source_bytes = validate_release(payload_path, manifest_path)
    try:
        source_document = json.loads(source_bytes.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        transformed = source_bytes
    else:
        transformed = transform_fn(source_document)
    try:
        recorded_logical_date = datetime.fromisoformat(logical_date.replace("Z", "+00:00"))
    except (AttributeError, ValueError) as exc:
        raise BatchError("logical_date must be ISO-8601") from exc
    reference, reference_kind = resolve_freshness_reference(
        data_interval_end=None, logical_date=recorded_logical_date
    )
    report = quality_gate(
        source_payload=source_bytes,
        artifact_payload=transformed,
        manifest=manifest,
        freshness_reference=reference,
        freshness_reference_kind=reference_kind,
        output_root=output_root,
    )
    return publish_batch(transformed=transformed, output_root=output_root, manifest=manifest,
                         run_id=run_id, attempt=attempt, logical_date=logical_date,
                         quality_report=report,
                         code_version=code_version, schema_version=schema_version,
                         config_sha256=config_sha256, transform_version=transform_version)
