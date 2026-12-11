"""Immutable synthetic batch release manifests, frozen before orchestration."""

from __future__ import annotations

from dataclasses import asdict, dataclass
from hashlib import sha256
import json
from pathlib import Path
from typing import Any


class ReleaseError(ValueError):
    """A release is malformed, unauthorized, or changed after freezing."""


@dataclass(frozen=True)
class ReleaseManifest:
    release_id: str
    source_id: str
    revision: str
    kind: str
    rights_basis: str
    rights_reference: str
    payload_sha256: str
    payload_size: int
    frozen_at: str
    schema_version: str = "eidos-batch-release-v1"


def freeze_release(payload_path: Path, manifest_path: Path, *, release_id: str,
                   source_id: str, revision: str, kind: str,
                   rights_basis: str, rights_reference: str, frozen_at: str) -> ReleaseManifest:
    """Hash the exact input bytes and create a create-only manifest."""
    if kind != "synthetic_fixture":
        raise ReleaseError("batch release accepts only approved synthetic fixtures")
    for name, value in (("release_id", release_id), ("source_id", source_id),
                        ("revision", revision), ("rights_reference", rights_reference),
                        ("frozen_at", frozen_at)):
        if not isinstance(value, str) or not value.strip():
            raise ReleaseError(f"{name} must be a non-empty string")
    if rights_basis != "local_synthetic":
        raise ReleaseError("rights_basis must be local_synthetic")
    payload = payload_path.read_bytes()
    manifest = ReleaseManifest(release_id, source_id, revision, kind, rights_basis,
                               rights_reference, sha256(payload).hexdigest(), len(payload), frozen_at)
    encoded = (json.dumps(asdict(manifest), sort_keys=True, separators=(",", ":")) + "\n").encode()
    manifest_path.parent.mkdir(parents=True, exist_ok=True)
    # Exclusive creation prevents a retry from silently changing frozen rights or bytes.
    with manifest_path.open("xb") as stream:
        stream.write(encoded)
        stream.flush()
    return manifest


def validate_release(payload_path: Path, manifest_path: Path) -> tuple[ReleaseManifest, bytes]:
    """Fail closed unless manifest and exact input bytes match."""
    try:
        raw: Any = json.loads(manifest_path.read_bytes())
        manifest = ReleaseManifest(**raw)
    except (OSError, ValueError, TypeError) as exc:
        raise ReleaseError("release manifest is missing or invalid") from exc
    payload = payload_path.read_bytes()
    if manifest.schema_version != "eidos-batch-release-v1":
        raise ReleaseError("unsupported release manifest schema")
    if manifest.kind != "synthetic_fixture" or manifest.rights_basis != "local_synthetic":
        raise ReleaseError("release rights are not authorized for local batch processing")
    if sha256(payload).hexdigest() != manifest.payload_sha256 or len(payload) != manifest.payload_size:
        raise ReleaseError("payload differs from frozen release bytes")
    return manifest, payload
