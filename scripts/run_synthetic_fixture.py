"""Print the canonical v1 output for the synthetic vertical-slice fixture."""

from __future__ import annotations

import json
from pathlib import Path

from eidos.worker.synthetic_pipeline import process_synthetic_fixture

ROOT = Path(__file__).resolve().parents[1]
FIXTURE = ROOT / "evals" / "fixtures" / "vertical-slice-synthetic-v1.json"


def main() -> None:
    fixture = json.loads(FIXTURE.read_text(encoding="utf-8"))
    result = process_synthetic_fixture(fixture)
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
