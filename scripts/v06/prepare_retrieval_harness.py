"""Validate synthetic metadata for harness preparation; never run evaluation."""

from __future__ import annotations

from collections.abc import Mapping
import hashlib
import json
import sys
from typing import Any


MANIFEST_SCHEMA_VERSION = "eidos.v06.retrieval-harness-preparation-manifest.v1"
CONFIG_SCHEMA_VERSION = "eidos.v06.retrieval-harness-preparation-config.v1"
PREPARATION_ID = "synthetic-metadata-preparation-v1"
SOURCE_CLASS = "synthetic_metadata_only"

_MANIFEST_FIELDS = {
    "schema_version", "preparation_id", "source_class", "config_sha256",
}
_CONFIG_FIELDS = {
    "schema_version", "preparation_id", "source_class", "retrieval_enabled",
    "evaluation_enabled", "includes_records", "includes_queries",
}


def _canonical_bytes(value: Mapping[str, Any]) -> bytes:
    return json.dumps(
        value, sort_keys=True, separators=(",", ":"), ensure_ascii=True,
    ).encode("utf-8")


def build_synthetic_metadata() -> tuple[dict[str, Any], dict[str, Any]]:
    """Return a deterministic, in-memory metadata-only preparation pair."""
    config: dict[str, Any] = {
        "schema_version": CONFIG_SCHEMA_VERSION,
        "preparation_id": PREPARATION_ID,
        "source_class": SOURCE_CLASS,
        "retrieval_enabled": False,
        "evaluation_enabled": False,
        "includes_records": False,
        "includes_queries": False,
    }
    manifest = {
        "schema_version": MANIFEST_SCHEMA_VERSION,
        "preparation_id": PREPARATION_ID,
        "source_class": SOURCE_CLASS,
        "config_sha256": hashlib.sha256(_canonical_bytes(config)).hexdigest(),
    }
    return manifest, config


def prepare_harness(
    manifest: Mapping[str, Any], config: Mapping[str, Any],
) -> dict[str, Any]:
    """Validate preparation metadata and return a non-evaluation receipt.

    The validator accepts only the explicit metadata schema. It does not read
    files, source records, messages, queries, corpora, indexes, or databases.
    """
    if not isinstance(manifest, Mapping) or set(manifest) != _MANIFEST_FIELDS:
        raise ValueError("PREPARATION_MANIFEST_SCHEMA_INVALID")
    if not isinstance(config, Mapping) or set(config) != _CONFIG_FIELDS:
        raise ValueError("PREPARATION_CONFIG_SCHEMA_INVALID")
    if (
        manifest.get("schema_version") != MANIFEST_SCHEMA_VERSION
        or config.get("schema_version") != CONFIG_SCHEMA_VERSION
        or manifest.get("preparation_id") != PREPARATION_ID
        or config.get("preparation_id") != PREPARATION_ID
        or manifest.get("source_class") != SOURCE_CLASS
        or config.get("source_class") != SOURCE_CLASS
    ):
        raise ValueError("PREPARATION_METADATA_VERSION_MISMATCH")
    if any(config.get(flag) is not False for flag in (
        "retrieval_enabled", "evaluation_enabled", "includes_records", "includes_queries",
    )):
        raise ValueError("PREPARATION_SCOPE_UNSUPPORTED")

    config_sha256 = hashlib.sha256(_canonical_bytes(config)).hexdigest()
    if manifest.get("config_sha256") != config_sha256:
        raise ValueError("PREPARATION_CONFIG_CHECKSUM_MISMATCH")
    manifest_sha256 = hashlib.sha256(_canonical_bytes(manifest)).hexdigest()
    return {
        "preparation_status": "PREPARATION_ONLY",
        "evaluation_status": "NOT_EVALUATION",
        "preparation_id": PREPARATION_ID,
        "manifest_sha256": manifest_sha256,
        "config_sha256": config_sha256,
        "validation": "metadata_valid",
        "limitations": [
            "No records, messages, queries, or corpus data were loaded.",
            "No retrieval, database, network, indexing, or quality evaluation was performed.",
            "M6 remains unmet.",
        ],
    }


def main() -> int:
    manifest, config = build_synthetic_metadata()
    try:
        receipt = prepare_harness(manifest, config)
    except ValueError as error:
        print(json.dumps({
            "preparation_status": "PREPARATION_ONLY",
            "evaluation_status": "NOT_EVALUATION",
            "error": str(error),
            "limitations": ["M6 remains unmet."],
        }, sort_keys=True))
        return 1
    print(json.dumps(receipt, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
