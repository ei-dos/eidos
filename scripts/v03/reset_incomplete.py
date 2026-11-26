"""Remove only incomplete v0.3 staging and clear the latest-attempt view."""

from __future__ import annotations

import json
import os
from pathlib import Path
import shutil


REPOSITORY_ROOT = Path(__file__).resolve().parents[2]
ALLOWED_ROOTS = {REPOSITORY_ROOT.resolve(), Path("/opt/airflow").resolve()}


def reset_incomplete(root: Path | None = None) -> None:
    root = (root or Path(os.environ.get("EIDOS_ARTIFACT_ROOT", REPOSITORY_ROOT))).resolve()
    if root not in ALLOWED_ROOTS:
        raise RuntimeError("V03_ARTIFACT_ROOT_NOT_INITIALIZED")
    artifact_root = root / "artifacts" / "v03"
    staging = artifact_root / "staging"
    if not staging.is_dir() and not (artifact_root / "operator-status").is_dir():
        raise RuntimeError("V03_ARTIFACT_ROOT_NOT_INITIALIZED")
    if staging.exists():
        if staging.is_symlink() or staging.resolve().parent != artifact_root:
            raise RuntimeError("V03_STAGING_PATH_INVALID")
        for child in staging.iterdir():
            if child.is_symlink():
                child.unlink()
            elif child.is_dir():
                shutil.rmtree(child)
            else:
                child.unlink()
    status_directory = artifact_root / "operator-status"
    status_directory.mkdir(parents=True, exist_ok=True)
    status_path = status_directory / "latest-attempt.json"
    last_successful = None
    try:
        current = json.loads(status_path.read_text(encoding="utf-8"))
        last_successful = current.get("last_successful_artifact") if isinstance(current, dict) else None
    except (OSError, UnicodeError, json.JSONDecodeError):
        pass
    payload = {
        "schema_version": 1,
        "latest_attempt": {
            "attempt_id": None,
            "run_key": None,
            "release_id": None,
            "state": "not_run",
            "attempt_number": 1,
            "started_at": None,
            "finished_at": None,
            "stage_states": {stage: "not_run" for stage in ("validate_release", "aggregate", "validate_artifact", "publish")},
            "safe_error_category": None,
        },
        "last_successful_artifact": last_successful,
    }
    temporary = status_path.with_suffix(".tmp")
    temporary.write_text(json.dumps(payload, sort_keys=True, separators=(",", ":")) + "\n", encoding="utf-8")
    os.replace(temporary, status_path)


if __name__ == "__main__":
    reset_incomplete()
