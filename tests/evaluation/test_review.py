"""E74 human reference review stays bound to the frozen synthetic release."""

from pathlib import Path
import json


REFERENCE = Path(__file__).parent / "fixtures" / "synthetic_review_reference.json"


def test_human_reference_is_frozen_and_product_blind():
    reference = json.loads(REFERENCE.read_text(encoding="utf-8"))
    assert reference["reference_version"] == "v0.5-m5-human-reference-v1"
    assert reference["model_candidate"] == {"state": "not_run"}
    assert reference["ai_evaluation"] == {"state": "not_run"}
    assert all(record["candidate_label_id"] is None for record in reference["records"])
    assert {record["label_domain"] for record in reference["records"]} == {"hlm", "pdm"}
