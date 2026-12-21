"""E74 human reference review stays bound to the frozen synthetic release."""

from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path
import json

import pytest

from eidos.evaluation.review import (
    REFERENCE_SHA256, ReviewNotAuthorized, review_synthetic_evidence,
)
from eidos.evaluation.rights import withdraw
from test_transform import RIGHTS, RIGHTS_SHA, context, transform


REFERENCE = Path(__file__).parent / "fixtures" / "synthetic_review_reference.json"


def test_human_reference_is_frozen_and_product_blind():
    reference = json.loads(REFERENCE.read_text(encoding="utf-8"))
    assert reference["reference_version"] == "v0.5-m5-human-reference-v1"
    assert reference["model_candidate"] == {"state": "not_run"}
    assert reference["ai_evaluation"] == {"state": "not_run"}
    assert all(record["candidate_label_id"] is None for record in reference["records"])
    assert {record["label_domain"] for record in reference["records"]} == {"hlm", "pdm"}


def review(source, registry, transformation=None, reference_bytes=None):
    transformation = transformation or transform(source, registry)
    return review_synthetic_evidence(
        source, rights_manifest_bytes=RIGHTS, withdrawal_registry=registry,
        evaluated_at=datetime(2026, 12, 21, tzinfo=timezone.utc),
        transformation=transformation,
        reference_bytes=REFERENCE.read_bytes() if reference_bytes is None else reference_bytes,
    )


def test_pinned_review_has_distinct_hlm_reference_and_pdm_abstentions(context):
    source, registry = context
    transformed = transform(source, registry)
    result = review(source, registry, transformed)
    assert source.reads == 2
    assert result.reference_sha256 == REFERENCE_SHA256
    assert result.transform_output_sha256 == transformed.output_sha256
    assert len(result.labels) == 4
    assert [(item.label_domain, item.reviewer_judgment) for item in result.labels] == [
        ("hlm", "supported"), ("pdm", "abstained"),
        ("hlm", "abstained"), ("pdm", "abstained"),
    ]
    assert result.labels[0].reference_label_id == "synthetic:hlm:participant:fox"
    assert all(item.candidate_label_id is None for item in result.labels)
    assert all(item.reference_label_id is None for item in result.labels[1:])
    assert all(item.source_locator and item.exact_text_sha256 for item in result.labels)


def test_withdrawal_denies_review_before_another_source_read(context):
    source, registry = context
    transformed = transform(source, registry)
    withdraw(registry, RIGHTS_SHA)
    with pytest.raises(ReviewNotAuthorized, match="withdrawn_or_unknown_state"):
        review(source, registry, transformed)
    assert source.reads == 1


def test_missing_withdrawal_state_denies_review_before_source_read(context):
    source, registry = context
    transformed = transform(source, registry)
    registry.rmdir()
    with pytest.raises(ReviewNotAuthorized, match="withdrawal_state_unavailable"):
        review(source, registry, transformed)
    assert source.reads == 1


def test_altered_reference_or_transform_cannot_be_reviewed(context):
    source, registry = context
    transformed = transform(source, registry)
    with pytest.raises(ReviewNotAuthorized, match="reference_mismatch"):
        review(source, registry, transformed, REFERENCE.read_bytes() + b" ")
    with pytest.raises(ReviewNotAuthorized, match="unapproved_transform_output"):
        review(source, registry, replace(transformed, output_sha256="0" * 64))
    assert source.reads == 1


def test_changed_source_is_rejected_at_exact_digest_boundary(context):
    source, registry = context
    transformed = transform(source, registry)
    source.path.write_bytes(source.path.read_bytes() + b"changed")
    with pytest.raises(ReviewNotAuthorized, match="source_digest_mismatch"):
        review(source, registry, transformed)
    assert source.reads == 2
