"""Validate the current M7 artifact locally inside the disposable runner."""

from __future__ import annotations

import json
import os
from hashlib import sha256
from pathlib import Path


def current_artifact() -> dict[str, str]:
    root = Path(os.environ["EIDOS_BATCH_OUTPUT"]).resolve()
    pointer = json.loads((root / "current.json").read_text(encoding="utf-8"))
    artifact = (root / pointer["artifact"]).resolve()
    artifact.relative_to((root / "batches").resolve())
    if not artifact.is_file():
        raise ValueError("current artifact is missing")
    digest = sha256(artifact.read_bytes()).hexdigest()
    if digest != pointer["artifact_sha256"]:
        raise ValueError("current artifact digest does not match its pointer")
    return {key: str(pointer[key]) for key in ("release_id", "release_revision", "run_id",
            "attempt", "transform_version", "artifact_sha256")}


if __name__ == "__main__":
    print(json.dumps(current_artifact(), sort_keys=True))
