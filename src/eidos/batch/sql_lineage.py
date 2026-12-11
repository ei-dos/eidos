"""Idempotent SQL index over validated immutable batch publication sidecars."""

from __future__ import annotations

from hashlib import sha256
import json
from pathlib import Path
from typing import Any

from sqlalchemy import Engine, text


class BatchLineageConflict(ValueError):
    """An immutable sidecar conflicts with an existing SQL projection row."""


def project_publication(engine: Engine, *, output_root: Path, lineage: dict[str, Any], manifest: Any) -> dict[str, Any]:
    """Validate artifact/lineage files, then idempotently project their metadata to SQL."""
    required = ("release_id", "release_source_id", "release_revision", "release_sha256",
                "run_id", "attempt", "transform_version", "code_version", "schema_version",
                "config_sha256", "artifact_sha256", "artifact")
    if any(key not in lineage for key in required):
        raise ValueError("publication lineage is incomplete")
    if isinstance(lineage["attempt"], bool) or not isinstance(lineage["attempt"], int) or lineage["attempt"] < 1:
        raise ValueError("publication attempt is invalid")
    if any(not isinstance(lineage[key], str) or not lineage[key].strip() for key in required if key != "attempt"):
        raise ValueError("publication lineage contains invalid text fields")
    if (lineage["release_id"], lineage["release_source_id"], lineage["release_revision"],
            lineage["release_sha256"]) != (manifest.release_id, manifest.source_id, manifest.revision,
                                             manifest.payload_sha256):
        raise ValueError("publication lineage does not match frozen release manifest")
    root = output_root.resolve()
    sidecar = root / "lineage" / f"{sha256(lineage['run_id'].encode()).hexdigest()}-{lineage['attempt']}.json"
    artifact_path = (root / lineage["artifact"]).resolve()
    artifact_path.relative_to((root / "batches").resolve())
    if not sidecar.is_file() or json.loads(sidecar.read_text()) != lineage:
        raise ValueError("publication lineage sidecar does not match validated metadata")
    artifact_bytes = artifact_path.read_bytes()
    if sha256(artifact_bytes).hexdigest() != lineage["artifact_sha256"]:
        raise ValueError("published artifact digest mismatch")
    sidecar_digest = sha256(sidecar.read_bytes()).hexdigest()
    values = {
        "release_id": lineage["release_id"], "release_source_id": lineage["release_source_id"],
        "release_revision": lineage["release_revision"], "run_id": lineage["run_id"],
        "attempt": lineage["attempt"], "transform_version": lineage["transform_version"],
        "schema_version": lineage["schema_version"], "config_sha256": lineage["config_sha256"],
        "code_version": lineage["code_version"], "release_sha256": lineage["release_sha256"],
        "artifact_sha256": lineage["artifact_sha256"], "artifact_path": lineage["artifact"],
        "lineage_sha256": sidecar_digest,
    }
    columns = ",".join(values)
    binds = ",".join(f":{key}" for key in values)
    with engine.begin() as conn:
        conn.execute(text(f"INSERT INTO eidos_batch_artifact_lineage ({columns}) VALUES ({binds}) ON CONFLICT DO NOTHING"), values)
        row = conn.execute(text(
            "SELECT * FROM eidos_batch_artifact_lineage WHERE release_id=:release_id AND run_id=:run_id AND attempt=:attempt"
        ), values).mappings().one_or_none()
        if row is None or any(row[key] != value for key, value in values.items()):
            raise BatchLineageConflict("SQL lineage row conflicts with immutable publication sidecars")
    return values


def find_publications(engine: Engine, artifact_sha256: str) -> tuple[dict[str, Any], ...]:
    """Return deterministic release/run/attempt lineage matches for an artifact digest."""
    with engine.connect() as conn:
        rows = conn.execute(text(
            "SELECT * FROM eidos_batch_artifact_lineage WHERE artifact_sha256=:digest "
            "ORDER BY release_id,run_id,attempt"
        ), {"digest": artifact_sha256}).mappings().all()
    return tuple(dict(row) for row in rows)
