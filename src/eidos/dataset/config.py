"""Load the exact, version-pinned dataset preparation configuration."""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
from pathlib import Path
import math
from typing import Any

from eidos.dataset.chunking import MAX_CHUNK_TOKENS
from eidos.dataset.releases import DatasetRelease


_CONFIG_VERSIONS = {
    "v05-dataset-config-v1": {
        "config_schema": "eidos.v05.dataset-config.v1",
        "mapper_version": "synthetic-registry-mapper-v1",
        "transform_version": "m4-evidence-v1",
        "schema_version": "v05-dataset-v1",
    },
    "v05-dataset-config-v2": {
        "config_schema": "eidos.v05.dataset-config.v2",
        "mapper_version": "synthetic-registry-mapper-v2",
        "transform_version": "m4-nearest-mapping-v2",
        "schema_version": "v05-dataset-v2",
    },
}
_FIELDS = {
    "config_schema", "dataset_config_version", "scope", "source_id", "annotation_schema_version",
    "registry_version", "guideline_version", "parser_version", "transform_version",
    "schema_version", "mapper_version", "chunking", "evaluation", "model",
}


@dataclass(frozen=True, slots=True)
class DatasetConfig:
    """Validated values consumed by the local synthetic preparation path."""

    version: str
    max_chunk_tokens: int
    mapper_version: str
    split_version: str
    held_out_fraction: float
    split_seed: str
    evaluator_version: str


def load_dataset_config(release: DatasetRelease) -> DatasetConfig:
    """Load config bytes only when they match the already-validated release."""
    if not isinstance(release, DatasetRelease):
        raise ValueError("DATASET_RELEASE_REQUIRED")
    try:
        config_bytes = release.config_path.read_bytes()
    except OSError:
        raise ValueError("CONFIG_READ_FAILED") from None
    if hashlib.sha256(config_bytes).hexdigest() != release.config_sha256:
        raise ValueError("CONFIG_CHECKSUM_MISMATCH")
    try:
        value: Any = json.loads(config_bytes)
    except (json.JSONDecodeError, UnicodeDecodeError):
        raise ValueError("CONFIG_JSON_INVALID") from None
    if not isinstance(value, dict) or set(value) != _FIELDS:
        raise ValueError("CONFIG_SCHEMA_INVALID")
    config_version = value.get("dataset_config_version")
    if not isinstance(config_version, str):
        raise ValueError("CONFIG_VERSION_UNSUPPORTED")
    version_spec = _CONFIG_VERSIONS.get(config_version)
    if version_spec is None:
        raise ValueError("CONFIG_VERSION_UNSUPPORTED")
    if value.get("config_schema") != version_spec["config_schema"]:
        raise ValueError("CONFIG_SCHEMA_UNSUPPORTED")

    registry_version = _json_version(
        release.registry_path, "registry_version", release.registry_sha256,
    )
    guideline_version = _json_version(
        release.guideline_path, "guideline_version", release.guideline_sha256,
    )
    if guideline_version != release.guideline_version:
        raise ValueError("CONFIG_RELEASE_VERSION_MISMATCH")
    expected = {
        "source_id": release.source_id,
        "annotation_schema_version": release.annotation_schema_version,
        "registry_version": registry_version,
        "guideline_version": guideline_version,
        "parser_version": release.parser_version,
        "transform_version": release.transform_version,
        "schema_version": release.schema_version,
        "split_version": release.split_version,
        "evaluator_version": release.evaluator_version,
    }
    for key, expected_value in expected.items():
        actual_value = value.get(key)
        if key in {"split_version", "evaluator_version"}:
            actual_value = _mapping(value.get("evaluation"), "evaluation").get(key)
        if actual_value != expected_value:
            raise ValueError("CONFIG_RELEASE_VERSION_MISMATCH")

    for key in ("mapper_version", "transform_version", "schema_version"):
        if value.get(key) != version_spec[key]:
            raise ValueError("CONFIG_RELEASE_VERSION_MISMATCH")
    if release.schema_version != version_spec["schema_version"]:
        raise ValueError("CONFIG_RELEASE_VERSION_MISMATCH")
    if value.get("scope") != "project_owned_synthetic_only":
        raise ValueError("CONFIG_SCOPE_UNSUPPORTED")
    chunking = _mapping(value.get("chunking"), "chunking")
    if set(chunking) != {"max_chunk_tokens", "token_counter", "tokenizer"}:
        raise ValueError("CONFIG_CHUNKING_INVALID")
    max_chunk_tokens = chunking.get("max_chunk_tokens")
    if (
        not isinstance(max_chunk_tokens, int)
        or isinstance(max_chunk_tokens, bool)
        or not 1 <= max_chunk_tokens <= MAX_CHUNK_TOKENS
        or chunking.get("token_counter") != "injected_by_caller"
        or chunking.get("tokenizer") is not None
    ):
        raise ValueError("CONFIG_CHUNKING_UNSUPPORTED")

    evaluation = _mapping(value.get("evaluation"), "evaluation")
    if set(evaluation) != {"split_version", "held_out_fraction", "split_seed", "evaluator_version"}:
        raise ValueError("CONFIG_EVALUATION_INVALID")
    fraction = evaluation.get("held_out_fraction")
    if (
        not isinstance(fraction, (int, float))
        or isinstance(fraction, bool)
        or not math.isfinite(fraction)
        or not 0 < fraction < 1
    ):
        raise ValueError("CONFIG_SPLIT_FRACTION_INVALID")
    split_seed = evaluation.get("split_seed")
    if not isinstance(split_seed, str) or not split_seed:
        raise ValueError("CONFIG_SPLIT_SEED_INVALID")
    model = _mapping(value.get("model"), "model")
    if set(model) != {"provider", "model_id"} or model != {"provider": "none", "model_id": None}:
        raise ValueError("CONFIG_MODEL_UNSELECTED")

    return DatasetConfig(
        version=config_version,
        max_chunk_tokens=max_chunk_tokens,
        mapper_version=_nonempty(value.get("mapper_version"), "mapper_version"),
        split_version=release.split_version,
        held_out_fraction=float(fraction),
        split_seed=split_seed,
        evaluator_version=release.evaluator_version,
    )


def _json_version(path: Path, key: str, expected_sha256: str) -> str:
    try:
        content = path.read_bytes()
    except OSError:
        raise ValueError("PINNED_VERSION_FILE_INVALID") from None
    if hashlib.sha256(content).hexdigest() != expected_sha256:
        raise ValueError("PINNED_VERSION_FILE_CHECKSUM_MISMATCH")
    try:
        value = json.loads(content)
    except (json.JSONDecodeError, UnicodeDecodeError):
        raise ValueError("PINNED_VERSION_FILE_INVALID") from None
    return _nonempty(value.get(key) if isinstance(value, dict) else None, key)


def _mapping(value: object, field: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise ValueError(f"CONFIG_{field.upper()}_INVALID")
    return value


def _nonempty(value: object, field: str) -> str:
    if not isinstance(value, str) or not value:
        raise ValueError(f"CONFIG_{field.upper()}_INVALID")
    return value
