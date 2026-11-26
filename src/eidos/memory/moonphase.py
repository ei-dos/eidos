"""Build a read-only Moonphase view from distinct PDM and ULM records."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any


def project_moonphase(
    pdm_observation: Mapping[str, Any],
    ulm_mapping: Mapping[str, Any],
    source_message: Mapping[str, Any],
) -> dict[str, Any]:
    """Project one evidence-linked PDM observation and its optional ULM mapping."""
    if pdm_observation.get("id") != ulm_mapping.get("observation_id"):
        raise ValueError("MAPPING_OBSERVATION_MISMATCH")
    evidence = pdm_observation.get("evidence")
    start = evidence.get("start_offset") if isinstance(evidence, Mapping) else None
    end = evidence.get("end_offset") if isinstance(evidence, Mapping) else None
    source_text = source_message.get("text")
    if (
        not isinstance(evidence, Mapping)
        or evidence.get("attribution_status") != "direct_user_authored"
        or pdm_observation.get("source_role") != "user"
        or source_message.get("role") != "user"
        or source_message.get("id") != pdm_observation.get("source_message_id")
        or source_message.get("content_part_id") != evidence.get("content_part_id")
        or not isinstance(source_text, str)
        or not isinstance(start, int)
        or isinstance(start, bool)
        or not isinstance(end, int)
        or isinstance(end, bool)
        or not 0 <= start < end <= len(source_text)
        or not isinstance(evidence.get("exact_text"), str)
        or source_text[start:end] != evidence.get("exact_text")
    ):
        raise ValueError("DISPLAYABLE_EVIDENCE_REQUIRED")
    if ulm_mapping.get("status") not in {"mapped", "unmapped"}:
        raise ValueError("INVALID_MAPPING_STATUS")
    return {
        "observation": {
            "id": pdm_observation["id"],
            "dimension_id": pdm_observation["dimension_id"],
            "claim": pdm_observation["claim"],
            "event_time": dict(pdm_observation["event_time"]),
            "observation_confidence": pdm_observation.get("observation_confidence"),
            "salience": pdm_observation.get("salience"),
        },
        "evidence": {
            "id": evidence.get("id"),
            "source_message_id": pdm_observation.get("source_message_id"),
            "source_role": source_message["role"],
            "content_part_id": evidence.get("content_part_id"),
            "start_offset": evidence.get("start_offset"),
            "end_offset": evidence.get("end_offset"),
            "exact_text": evidence["exact_text"],
            "evidence_confidence": evidence.get("evidence_confidence"),
        },
        "ulm": dict(ulm_mapping),
        "read_model_version": "moonphase-m4-synthetic-v1",
    }
