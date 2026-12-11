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

TRANSFORM_VERSION = "eidos-batch-transform-v1"


class BatchError(ValueError):
    """A batch attempt failed closed before publishing."""


class BatchCancelled(BatchError):
    """A cooperative cancellation was accepted before publication."""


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
        doc = json.loads(payload.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise BatchError("input must be UTF-8 JSON") from exc
    if not isinstance(doc, dict) or doc.get("batch_contract") != "eidos-batch-v1":
        raise BatchError("unsupported batch contract")
    if not all(isinstance(doc.get(key), str) and doc[key].strip()
               for key in ("batch_id", "schema_version")):
        raise BatchError("batch identity is incomplete")
    records = doc.get("records")
    if not isinstance(records, list) or not records:
        raise BatchError("records must be a non-empty array")
    identities = [item.get("record_id") for item in records if isinstance(item, dict)]
    if len(identities) != len(records) or any(not isinstance(item, str) or not item for item in identities):
        raise BatchError("record identity is incomplete")
    if len(set(identities)) != len(identities):
        raise BatchError("record IDs must be unique")
    return doc


def transform(doc: dict[str, Any]) -> bytes:
    """Produce deterministic normalized bytes without mutating source material."""
    return (json.dumps(doc, ensure_ascii=False, sort_keys=True, separators=(",", ":")) + "\n").encode()


def quality(payload: bytes) -> None:
    doc = validate_input(payload)
    if any(not isinstance(item.get("category"), str) or not item["category"].strip()
           or not isinstance(item.get("value"), str) for item in doc["records"]):
        raise BatchError("record fields are malformed")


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


def publish_batch(*, transformed: bytes, output_root: Path, manifest: Any,
                  run_id: str, attempt: int, logical_date: str,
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
    safe_run_id = _safe_run_id(run_id)
    intent_path = output_root / "intents" / f"{safe_run_id}.json"
    intent = {"run_id": run_id, "logical_date": incoming_dt.isoformat(),
              "release_id": manifest.release_id,
              "release_source_id": manifest.source_id, "release_revision": manifest.revision,
              "release_sha256": manifest.payload_sha256, "transform_version": transform_version,
              "code_version": code_version,
              "schema_version": schema_version, "config_sha256": config_sha256,
              "artifact_sha256": digest}
    intent_bytes = (json.dumps(intent, sort_keys=True, separators=(",", ":")) + "\n").encode()
    artifact = output_root / "batches" / f"{safe_run_id}-{digest}.json"
    lineage = {"release_id": manifest.release_id, "release_source_id": manifest.source_id,
               "release_revision": manifest.revision, "transform_version": transform_version,
               "release_sha256": manifest.payload_sha256,
               "run_id": run_id, "attempt": attempt, "logical_date": logical_date,
               "code_version": code_version, "schema_version": schema_version,
               "config_sha256": config_sha256, "artifact_sha256": digest,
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
              run_id: str, attempt: int, code_version: str, schema_version: str,
              config_sha256: str, transform_fn: Callable[[dict[str, Any]], bytes] = transform,
              transform_version: str = TRANSFORM_VERSION) -> dict[str, Any]:
    """Execute one idempotent intent. A rerun must reproduce the same artifact."""
    if not run_id or attempt < 1 or not code_version or not schema_version:
        raise BatchError("run lineage is incomplete")
    manifest, source_bytes = validate_release(payload_path, manifest_path)
    validate_input(source_bytes)
    transformed = transform_fn(json.loads(source_bytes.decode("utf-8")))
    quality(transformed)
    return publish_batch(transformed=transformed, output_root=output_root, manifest=manifest,
                         run_id=run_id, attempt=attempt, logical_date="2026-01-01T00:00:00Z",
                         code_version=code_version, schema_version=schema_version,
                         config_sha256=config_sha256, transform_version=transform_version)
