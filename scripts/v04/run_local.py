#!/usr/bin/env python3
"""Run the local synthetic-only v0.4 aggregate pipeline."""

from __future__ import annotations

import json
from pathlib import Path
import sys

from eidos.analytics.runner import run_local_analytics


def main() -> int:
    repository_root = Path(__file__).resolve().parents[2]
    try:
        artifact = run_local_analytics(repository_root)
    except Exception as error:
        code = getattr(error, "code", "ANALYTICS_RUN_FAILED")
        print(json.dumps({"state": "failed", "safe_error_code": str(code)}, sort_keys=True))
        return 1
    print(json.dumps({
        "state": "succeeded",
        "release_id": artifact.release_id,
        "run_key": artifact.run_key,
        "schema_version": artifact.schema_version,
        "duckdb_version": artifact.duckdb_version,
        "parquet_sha256": artifact.parquet_sha256,
        "row_count": artifact.row_count,
        "dimensions": list(artifact.dimensions),
        "published_at": artifact.published_at,
    }, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
