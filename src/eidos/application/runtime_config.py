"""Load one local-only projection runtime configuration for API and CLI."""
from __future__ import annotations

import hashlib
import os
from pathlib import Path

from eidos.application.owner_local_rights import OwnerLocalRightsConfig
from eidos.application.source_policy import (
    E92_RIGHTS_MANIFEST_SHA256,
    E101_RIGHTS_MANIFEST_SHA256,
)
from eidos.hlm.embedding import LocalQwenEmbedding


def load_owner_local_rights_config() -> OwnerLocalRightsConfig | None:
    """Load server configuration only; grant metadata is reread per operation."""
    values = (
        os.environ.get("EIDOS_OWNER_LOCAL_RIGHTS_PATH"),
        os.environ.get("EIDOS_OWNER_LOCAL_RIGHTS_SHA256"),
        os.environ.get("EIDOS_OWNER_PILOT_TENANT_ID"),
    )
    if all(value is None for value in values):
        return None
    if any(not isinstance(value, str) or not value.strip() for value in values):
        raise RuntimeError("owner-local rights configuration is incomplete")
    path_value, digest, tenant_id = values
    if (len(digest) != 64 or any(character not in "0123456789abcdef" for character in digest)
            or tenant_id != tenant_id.strip() or len(tenant_id) > 200):
        raise RuntimeError("owner-local rights configuration is invalid")
    path = Path(path_value)
    if not path.is_absolute():
        raise RuntimeError("owner-local rights configuration is invalid")
    return OwnerLocalRightsConfig(path, digest, tenant_id)


def load_projection_runtime():
    qwen_snapshot = os.environ.get("EIDOS_QWEN_SNAPSHOT")
    embedding = LocalQwenEmbedding(Path(qwen_snapshot)) if qwen_snapshot else None
    rights_bytes = None
    rights_path_raw = os.environ.get("EIDOS_SYNTHETIC_RIGHTS_MANIFEST")
    if rights_path_raw:
        rights_path = Path(rights_path_raw)
        try:
            if rights_path.is_symlink() or not rights_path.is_file():
                raise ValueError("rights manifest path is not a regular file")
            rights_bytes = rights_path.read_bytes()
        except OSError as exc:
            raise RuntimeError("synthetic rights manifest is unavailable") from exc
        if hashlib.sha256(rights_bytes).hexdigest() not in {
            "e6c23c54c561f9dc5122f0ba8e188abf53043775fd3e43ec6ef7f5582f93e8ca",
            E92_RIGHTS_MANIFEST_SHA256,
            E101_RIGHTS_MANIFEST_SHA256,
        }:
            raise RuntimeError("synthetic rights manifest is not approved")
    return embedding, rights_bytes
