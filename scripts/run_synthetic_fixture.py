"""Run and validate the canonical v1 synthetic vertical-slice fixture."""

from __future__ import annotations

import json
from pathlib import Path

from eidos.worker.synthetic_pipeline import SyntheticReplayCache

ROOT = Path(__file__).resolve().parents[1]
FIXTURE = ROOT / "evals" / "fixtures" / "vertical-slice-synthetic-v1.json"


def main() -> None:
    fixture = json.loads(FIXTURE.read_text(encoding="utf-8"))
    source_bytes = (FIXTURE.parent / fixture["source_file"]).read_bytes()
    source_data = json.loads(source_bytes)
    fixture["source_data"] = source_data
    golden = fixture.pop("expected_records")
    cache = SyntheticReplayCache()
    result = cache.execute(fixture, source_bytes)
    if result != golden:
        raise SystemExit("SYNTHETIC_GOLDEN_MISMATCH")
    if cache.execute(fixture, source_bytes) != result:
        raise SystemExit("SYNTHETIC_REPLAY_MISMATCH")
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
