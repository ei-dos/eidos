"""Deterministic lookup against a small version-pinned synthetic ULM fixture."""

from __future__ import annotations

from collections.abc import Mapping
import re
from typing import Any


def map_synthetic_concept(
    mapping_input: Mapping[str, Any], registry: Mapping[str, Any]
) -> dict[str, Any]:
    """Map by exact normalized alias, or return an explicit unmapped result."""
    version = registry.get("registry_version")
    concepts = registry.get("concepts")
    if not isinstance(version, str) or not version or not isinstance(concepts, list):
        raise ValueError("INVALID_ULM_REGISTRY")
    claim = mapping_input.get("claim")
    observation_id = mapping_input.get("observation_id")
    if not isinstance(claim, str) or not claim or not isinstance(observation_id, str) or not observation_id:
        raise ValueError("INVALID_MAPPING_INPUT")
    normalized_claim = _normalize(claim)
    matches: list[tuple[str, str]] = []
    for concept in concepts:
        if not isinstance(concept, Mapping):
            raise ValueError("INVALID_ULM_CONCEPT")
        concept_id = concept.get("concept_id")
        aliases = concept.get("aliases")
        if not isinstance(concept_id, str) or not concept_id or not isinstance(aliases, list):
            raise ValueError("INVALID_ULM_CONCEPT")
        for alias in aliases:
            if not isinstance(alias, str) or not alias:
                raise ValueError("INVALID_ULM_ALIAS")
            if normalized_claim == _normalize(alias):
                matches.append((concept_id, alias))
    if len(matches) > 1:
        raise ValueError("AMBIGUOUS_ULM_ALIAS")
    if not matches:
        return {
            "observation_id": observation_id,
            "status": "unmapped",
            "concept_id": None,
            "mapping_type": None,
            "mapping_confidence": None,
            "registry_version": version,
        }
    concept_id, alias = matches[0]
    return {
        "observation_id": observation_id,
        "status": "mapped",
        "concept_id": concept_id,
        "matched_alias": alias,
        "mapping_type": "synthetic_exact_alias",
        "mapping_confidence": 1.0,
        "registry_version": version,
    }


def _normalize(value: str) -> str:
    return re.sub(r"\s+", " ", value.strip().casefold())
