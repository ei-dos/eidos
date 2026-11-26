#!/usr/bin/env python3
"""Clear only failed/cancelled v0.4 staging attempts."""

from __future__ import annotations

import json
from pathlib import Path

from eidos.analytics.artifacts import reset_incomplete_staging


if __name__ == "__main__":
    repository_root = Path(__file__).resolve().parents[2].resolve(strict=True)
    removed = reset_incomplete_staging(repository_root)
    print(json.dumps({"removed_incomplete_attempts": removed}, sort_keys=True))
