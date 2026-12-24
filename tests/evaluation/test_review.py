# Imported pytest fixture is intentionally rebound by named test parameters.
# ruff: noqa: F811
"""E74 synthetic expectations stay bound to the frozen synthetic release."""

from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path
import json

import pytest

from eidos.evaluation.review import (
    REFERENCE_SHA256, ReviewNotAuthorized, review_synthetic_evidence,
)
from eidos.evaluation.rights import withdraw
from test_transform import RIGHTS, RIGHTS_SHA, context, transform  # noqa: F401


REFERENCE = Path(__file__).parent / "fixtures" / "synthetic_review_reference.json"


def test_synthetic_expectations_are_frozen_product_blind_and_not_human_gold():
    reference = json.loads(REFERENCE.read_text(encoding="utf-8"))
    assert reference["reference_version"] == "v0.5-m5-synthetic-expectation-v2"
    assert reference["authoring_role"] == "Slave07"
    assert reference["authoring_method"] == "agent_authored_from_pinned_synthetic_source_before_product_output"
    assert {"not_human_review", "not_human_gold"} <= set(reference["limits"])
    assert reference["model_candidate"] == {"state": "not_run"}
    assert reference["ai_evaluation"] == {"state": "not_run"}
    assert all(record["candidate_label_id"] is None for record in reference["records"])
    assert all(record["reference_value"] == {"state": "not_reviewed", "label_id": None,
                                                    "reviewer": None, "provenance": None}
               for record in reference["records"])
    assert {record["label_domain"] for record in reference["records"]} == {"hlm", "pdm"}


def review(source, registry, transformation=None, reference_bytes=None):
    transformation = transformation or transform(source, registry)
    return review_synthetic_evidence(
        source, rights_manifest_bytes=RIGHTS, withdrawal_registry=registry,
        evaluated_at=datetime(2026, 12, 21, tzinfo=timezone.utc),
        transformation=transformation,
        reference_bytes=REFERENCE.read_bytes() if reference_bytes is None else reference_bytes,
    )


def test_pinned_review_has_distinct_hlm_expectation_and_pdm_abstentions(context):
    source, registry = context
    transformed = transform(source, registry)
    result = review(source, registry, transformed)
    assert source.reads == 2
    assert result.reference_sha256 == REFERENCE_SHA256
    assert result.transform_output_sha256 == transformed.output_sha256
    assert len(result.labels) == 4
    assert [(item.label_domain, item.synthetic_judgment) for item in result.labels] == [
        ("hlm", "supported"), ("pdm", "abstained"),
        ("hlm", "abstained"), ("pdm", "abstained"),
    ]
    assert result.labels[0].synthetic_expected_label_id == "synthetic:hlm:participant:fox"
    assert all(item.candidate_label_id is None for item in result.labels)
    assert all(item.reference_label_id is None for item in result.labels)
    assert all(item.reference_state == "not_reviewed" for item in result.labels)
    assert all(item.synthetic_expected_label_id is None for item in result.labels[1:])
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


def test_e75_json_record_transform_review_keeps_current_rights_and_lineage(tmp_path):
    from eidos.evaluation.transform import transform_heldout_records
    from eidos.evaluation.review import review_heldout_records

    fixture_dir = Path(__file__).parent / "fixtures"
    registry = tmp_path / "withdrawals"
    registry.mkdir()

    class CountingHeldoutSource:
        def __init__(self):
            self.reads = 0

        def read_bytes(self):
            self.reads += 1
            return (fixture_dir / "heldout_source.json").read_bytes()

    source = CountingHeldoutSource()
    when = datetime(2026, 12, 21, tzinfo=timezone.utc)
    transformed = transform_heldout_records(
        source, fixture_dir=fixture_dir, withdrawal_registry=registry,
        evaluated_at=when,
    )
    reviewed = review_heldout_records(
        source, transformation=transformed, fixture_dir=fixture_dir,
        withdrawal_registry=registry, evaluated_at=when,
    )
    assert source.reads == 2
    assert len(transformed.records) == len(reviewed.records) == 12
    assert {record.record_id for record in transformed.records} == {
        record.record_id for record in reviewed.records
    }
    assert all(record.source_locator and record.exact_text_sha256 for record in reviewed.records)
    assert all(record.reference_state == "synthetic_expected_not_human_reviewed"
               for record in reviewed.records)
    assert all("text" not in record.__dict__ for record in reviewed.records)

    withdraw(registry, "d8d3b585f5a5af8a13afdb49292ee1809cdeda74ef14958d88a0930556de7233")
    with pytest.raises(PermissionError, match="withdrawn_or_unknown_state"):
        review_heldout_records(
            source, transformation=transformed, fixture_dir=fixture_dir,
            withdrawal_registry=registry, evaluated_at=when,
        )
    assert source.reads == 2


def test_e75_transform_denies_missing_withdrawal_state_before_source_read(tmp_path):
    from eidos.evaluation.transform import SourceNotAuthorized, transform_heldout_records

    class UnreadableSource:
        def read_bytes(self):
            raise AssertionError("source read before authorization")

    with pytest.raises(SourceNotAuthorized, match="withdrawal_state_unavailable"):
        transform_heldout_records(
            UnreadableSource(), fixture_dir=Path(__file__).parent / "fixtures",
            withdrawal_registry=tmp_path / "missing",
            evaluated_at=datetime(2026, 12, 21, tzinfo=timezone.utc),
        )


def test_e75_transform_replay_is_deterministic_and_tamper_blocks_review(tmp_path):
    from eidos.evaluation.transform import transform_heldout_records
    from eidos.evaluation.review import ReviewNotAuthorized, review_heldout_records

    fixture_dir = Path(__file__).parent / "fixtures"
    registry = tmp_path / "withdrawals"
    registry.mkdir()
    when = datetime(2026, 12, 21, tzinfo=timezone.utc)
    source = fixture_dir / "heldout_source.json"
    first = transform_heldout_records(
        source, fixture_dir=fixture_dir, withdrawal_registry=registry,
        evaluated_at=when,
    )
    second = transform_heldout_records(
        source, fixture_dir=fixture_dir, withdrawal_registry=registry,
        evaluated_at=when,
    )
    assert first == second
    assert first.output_sha256
    tampered = replace(first, records=(replace(first.records[0], start=1), *first.records[1:]))
    with pytest.raises(ReviewNotAuthorized, match="unapproved_heldout_transform"):
        review_heldout_records(
            source, transformation=tampered, fixture_dir=fixture_dir,
            withdrawal_registry=registry, evaluated_at=when,
        )
