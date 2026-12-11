"""Retry-safe batch stages and atomic publication with immutable lineage."""

from __future__ import annotations

from hashlib import sha256
import json
import os
from pathlib import Path
import tempfile
from typing import Any, Callable

from .release import validate_release


class BatchError(ValueError):
    """A batch attempt failed closed before publishing."""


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


def run_batch(*, payload_path: Path, manifest_path: Path, output_root: Path,
              run_id: str, attempt: int, code_version: str, schema_version: str,
              config_sha256: str, transform_fn: Callable[[dict[str, Any]], bytes] = transform) -> dict[str, Any]:
    """Execute one idempotent intent. A rerun must reproduce the same artifact."""
    if not run_id or attempt < 1 or not code_version or not schema_version:
        raise BatchError("run lineage is incomplete")
    manifest, source_bytes = validate_release(payload_path, manifest_path)
    validate_input(source_bytes)
    transformed = transform_fn(json.loads(source_bytes.decode("utf-8")))
    quality(transformed)
    digest = sha256(transformed).hexdigest()
    batch_dir = output_root / "batches"
    artifact = batch_dir / f"{run_id}-{digest}.json"
    if artifact.exists() and artifact.read_bytes() != transformed:
        raise BatchError("same run intent resolved to inconsistent artifact bytes")
    if not artifact.exists():
        # Artifact names include content digest, so an existing artifact is immutable.
        fd = os.open(artifact.parent, os.O_RDONLY) if artifact.parent.exists() else None
        if fd is not None:
            os.close(fd)
        artifact.parent.mkdir(parents=True, exist_ok=True)
        try:
            with artifact.open("xb") as stream:
                stream.write(transformed)
                stream.flush()
                os.fsync(stream.fileno())
        except FileExistsError:
            if artifact.read_bytes() != transformed:
                raise BatchError("published artifact digest collision")
    lineage = {
        "release_id": manifest.release_id, "release_sha256": manifest.payload_sha256,
        "run_id": run_id, "attempt": attempt, "code_version": code_version,
        "schema_version": schema_version, "config_sha256": config_sha256,
        "artifact_sha256": digest, "artifact": str(artifact.relative_to(output_root)),
    }
    lineage_path = output_root / "lineage" / f"{run_id}-{attempt}.json"
    _atomic_write(lineage_path, (json.dumps(lineage, sort_keys=True, separators=(",", ":")) + "\n").encode())
    # This is the sole mutable publication pointer; it changes only after all checks and writes succeed.
    _atomic_write(output_root / "current.json", (json.dumps(lineage, sort_keys=True, separators=(",", ":")) + "\n").encode())
    return lineage
