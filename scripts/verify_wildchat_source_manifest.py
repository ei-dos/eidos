"""Verify the pinned WildChat source-manifest metadata without downloading data."""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path

MANIFEST_PATH = (
    Path(__file__).resolve().parents[1]
    / "docs/reference-data/wildchat-4.8m-source-manifest.json"
)
EXPECTED_SHARDS = 86


def main() -> int:
    manifest = json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))
    shards = manifest["shards"]
    if len(shards) != EXPECTED_SHARDS or manifest["shard_count"] != EXPECTED_SHARDS:
        raise SystemExit("WILDCHAT_SHARD_COUNT_MISMATCH")
    if len({shard["path"] for shard in shards}) != EXPECTED_SHARDS:
        raise SystemExit("WILDCHAT_DUPLICATE_SHARD_PATH")
    if any(re.fullmatch(r"[0-9a-f]{64}", shard["sha256"]) is None for shard in shards):
        raise SystemExit("WILDCHAT_INVALID_SHARD_SHA256")
    if sum(shard["size_bytes"] for shard in shards) != manifest["total_shard_bytes"]:
        raise SystemExit("WILDCHAT_TOTAL_SIZE_MISMATCH")
    canonical_shards = json.dumps(
        shards, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    ).encode("utf-8")
    if hashlib.sha256(canonical_shards).hexdigest() != manifest["shard_manifest_sha256"]:
        raise SystemExit("WILDCHAT_MANIFEST_SHA256_MISMATCH")
    print(
        "WILDCHAT_SOURCE_MANIFEST_VALID",
        manifest["revision"],
        f"{EXPECTED_SHARDS}_shards",
        manifest["shard_manifest_sha256"],
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
