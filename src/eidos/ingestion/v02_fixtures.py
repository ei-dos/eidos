"""Load deterministic, content-free-contract synthetic v0.2 import fixtures."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any


FIXTURE_DIRECTORY = (
    Path(__file__).resolve().parents[3] / "evals" / "fixtures" / "v02-multi-import"
)
EXPECTED_TENANT_ID = "tenant_synthetic_v02"


def _load_record(name: str) -> dict[str, Any]:
    value = json.loads((FIXTURE_DIRECTORY / name).read_text(encoding="utf-8"))
    if not isinstance(value, dict) or value.get("fixture_status") != "synthetic_only":
        raise ValueError("INVALID_V02_SYNTHETIC_FIXTURE")
    if value.get("tenant_id") != EXPECTED_TENANT_ID:
        raise ValueError("V02_FIXTURE_TENANT_MISMATCH")
    return value


def _source_digest(record: dict[str, Any]) -> str:
    encoded = json.dumps(
        record["source"], ensure_ascii=False, sort_keys=True, separators=(",", ":")
    ).encode("utf-8")
    return "sha256:" + hashlib.sha256(encoded).hexdigest()


def load_v02_import_fixtures() -> dict[str, Any]:
    """Return import A/B and replay scenarios after checking their invariants.

    Import A's replay has the exact same key and request digest. Its distinct
    new intent reuses the same source bytes/hash but must allocate a new ID.
    """
    import_a = _load_record("import-a.json")
    import_b = _load_record("import-b.json")
    if import_a["source_import_id"] == import_b["source_import_id"]:
        raise ValueError("V02_FIXTURE_IMPORT_IDS_NOT_DISTINCT")
    if import_a["request"]["idempotency_key"] != import_a["replay"]["idempotency_key"]:
        raise ValueError("V02_FIXTURE_REPLAY_KEY_MISMATCH")
    if import_a["request"]["request_digest"] != import_a["replay"]["request_digest"]:
        raise ValueError("V02_FIXTURE_REPLAY_REQUEST_MISMATCH")
    if import_a["same_content_new_intent"]["idempotency_key"] == import_a["request"]["idempotency_key"]:
        raise ValueError("V02_FIXTURE_NEW_INTENT_KEY_NOT_DISTINCT")
    if import_a["same_content_new_intent"]["expected_source_import_id"] in {
        import_a["source_import_id"], import_b["source_import_id"]
    }:
        raise ValueError("V02_FIXTURE_NEW_INTENT_ID_NOT_DISTINCT")
    if import_a["same_content_new_intent"]["source_content_hash"] != _source_digest(import_a):
        raise ValueError("V02_FIXTURE_NEW_INTENT_CONTENT_MISMATCH")
    for record in (import_a, import_b):
        if record["terminal_outcome"]["status"] not in {"completed", "completed_with_errors"}:
            raise ValueError("V02_FIXTURE_TERMINAL_STATE_INVALID")
        if not record["terminal_outcome"]["eligible_evidence_ids"]:
            raise ValueError("V02_FIXTURE_ELIGIBLE_EVIDENCE_REQUIRED")
        for lineage in record["lineage"]:
            if lineage["source_import_id"] != record["source_import_id"] or lineage["role"] != "user":
                raise ValueError("V02_FIXTURE_EVIDENCE_LINEAGE_INVALID")
    return {
        "tenant_id": EXPECTED_TENANT_ID,
        "imports": (import_a, import_b),
        "source_hashes": (_source_digest(import_a), _source_digest(import_b)),
    }
