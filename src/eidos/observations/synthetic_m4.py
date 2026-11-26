"""Build a bounded, synthetic-only PDM observation with exact source evidence."""

from __future__ import annotations

from collections.abc import Mapping
import re
from typing import Any

_CLAIM_PATTERN = re.compile(r"^I enjoy (?P<activity>.+)\.$")


def build_synthetic_pdm_observation(source: Mapping[str, Any]) -> dict[str, Any]:
    """Return one PDM observation and its evidence from an authored fixture.

    This entry point accepts only the explicit M4 synthetic fixture shape. It
    does not upgrade unverified attribution labels from imported user exports.
    """
    if source.get("fixture_status") != "synthetic_only":
        raise ValueError("SYNTHETIC_FIXTURE_REQUIRED")
    message = source.get("message")
    if not isinstance(message, Mapping) or message.get("role") != "user":
        raise ValueError("USER_SOURCE_MESSAGE_REQUIRED")
    text = message.get("text")
    if not isinstance(text, str) or not text:
        raise ValueError("SOURCE_TEXT_REQUIRED")
    match = _CLAIM_PATTERN.fullmatch(text)
    if match is None:
        raise ValueError("SYNTHETIC_RULE_NO_MATCH")
    message_id = message.get("id")
    content_part_id = message.get("content_part_id")
    user_id = source.get("user_id")
    if any(not isinstance(value, str) or not value for value in (message_id, content_part_id, user_id)):
        raise ValueError("INVALID_SYNTHETIC_SOURCE_ID")
    observation_id = f"pdm:{message_id}"
    claim = f"Enjoys {match['activity']}"
    dimension_id = "preferences"
    start, end, excerpt = 0, len(text), text
    event_time = {"kind": "unknown", "start": None, "end": None, "source_expression": None}

    return {
        "pdm_observation": {
            "id": observation_id,
            "user_id": user_id,
            "dimension_id": dimension_id,
            "claim": claim,
            "event_time": dict(event_time),
            "observation_confidence": None,
            "salience": None,
            "source_message_id": message_id,
            "source_role": message["role"],
            "evidence": {
                "id": f"evidence:{observation_id}:0-{len(text)}",
                "content_part_id": content_part_id,
                "start_offset": start,
                "end_offset": end,
                "offset_unit": "unicode_code_point",
                "exact_text": excerpt,
                "attribution_status": "direct_user_authored",
                "evidence_confidence": 1.0,
            },
            "schema_version": "pdm-m4-synthetic-v1",
            "extractor_rule_version": "synthetic-enjoys-v1",
        },
        "ulm_mapping_input": {"observation_id": observation_id, "claim": claim},
    }
