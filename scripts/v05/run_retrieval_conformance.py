#!/usr/bin/env python3
"""Run the pinned v0.5 synthetic single-import retrieval conformance set."""

from __future__ import annotations

import json
from pathlib import Path
import sys

REPOSITORY_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPOSITORY_ROOT / "src"))

from eidos.quality.v05_retrieval_conformance import run_retrieval_conformance


def main() -> int:
    try:
        result = run_retrieval_conformance()
    except ValueError as error:
        print(json.dumps({"status": "failed", "error": str(error)}, sort_keys=True))
        return 1
    print(json.dumps(result, ensure_ascii=False, sort_keys=True))
    return 0 if result["failed"] == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
