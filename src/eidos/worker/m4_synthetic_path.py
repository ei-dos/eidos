"""Compose the M4 synthetic input-to-Moonphase journey."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from eidos.memory.moonphase import project_moonphase
from eidos.observations.synthetic_m4 import build_synthetic_pdm_observation
from eidos.ulm.synthetic_registry import map_synthetic_concept


def process_m4_synthetic_journey(
    source: Mapping[str, Any], registry: Mapping[str, Any]
) -> dict[str, Any]:
    """Return separate PDM, ULM mapping, and Moonphase read-model records."""
    records = build_synthetic_pdm_observation(source)
    mapping = map_synthetic_concept(records["ulm_mapping_input"], registry)
    moonphase = project_moonphase(records["pdm_observation"], mapping, source["message"])
    return {
        "pdm_observation": records["pdm_observation"],
        "ulm_mapping": mapping,
        "moonphase": moonphase,
    }
