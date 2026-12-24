"""E75 phase-1 freeze: metadata rights before held-out source-byte reads."""

import json
from datetime import datetime, timezone
from hashlib import sha256
from pathlib import Path

from eidos.evaluation.rights import DescriptorBinding, authorize_current, withdraw

FIXTURES = Path(__file__).parent / "fixtures"
LOCK_SHA256 = "3c5166c9e35bac37ef1f8fab91e1565cd998484d3dc2ec34e4f4e663bf8cd963"
NOW = datetime(2026, 12, 21, tzinfo=timezone.utc)


def _metadata():
    lock_bytes = (FIXTURES / "heldout_release.lock.json").read_bytes()
    assert sha256(lock_bytes).hexdigest() == LOCK_SHA256
    lock = json.loads(lock_bytes)
    descriptor_bytes = (FIXTURES / "heldout_descriptor.json").read_bytes()
    rights_bytes = (FIXTURES / "heldout_rights.json").read_bytes()
    expectations_bytes = (FIXTURES / "heldout_expectations.json").read_bytes()
    assert sha256(descriptor_bytes).hexdigest() == lock["descriptor_sha256"]
    assert sha256(rights_bytes).hexdigest() == lock["rights_manifest_sha256"]
    assert sha256(expectations_bytes).hexdigest() == lock["expectations_sha256"]
    descriptor = json.loads(descriptor_bytes)
    binding = DescriptorBinding(
        descriptor["descriptor_version"], lock["descriptor_sha256"],
        descriptor["source_id"], descriptor["source_revision"],
    )
    return lock, descriptor, binding, rights_bytes, expectations_bytes


def test_new_bilingual_release_is_disjoint_and_rights_gated_before_read(tmp_path):
    lock, descriptor, binding, rights_bytes, expectations_bytes = _metadata()
    groups = descriptor["groups"]
    assert {(group["language"], group["split"]) for group in groups} == {
        ("ko", "held_out"), ("en", "held_out"),
    }
    assert {group["group_id"] for group in groups}.isdisjoint(descriptor["development_group_ids"])
    assert descriptor["product_index_excluded"] is True
    registry = tmp_path / "withdrawals"
    registry.mkdir()
    def decision(operation):
        return authorize_current(
            rights_bytes, registry=registry,
            expected_manifest_sha256=lock["rights_manifest_sha256"],
            expected_descriptor=binding, operation=operation,
            evaluated_at=NOW,
        )
    for operation in ("read", "transform", "review", "regenerate"):
        assert decision(operation).allowed
    assert decision("publish").reason == "permission_denied"

    # Source bytes are opened only after the exact metadata and fresh rights pass.
    source_bytes = (FIXTURES / "heldout_source.json").read_bytes()
    assert sha256(source_bytes).hexdigest() == lock["source_sha256"]
    source = json.loads(source_bytes)
    expectations = json.loads(expectations_bytes)
    assert source["source_id"] == descriptor["source_id"] == lock["source_id"]
    assert source["source_revision"] == descriptor["source_revision"] == lock["source_revision"]
    assert len(source["records"]) == len(expectations["cases"]) == lock["record_count"] == 12
    assert {case["record_id"] for case in expectations["cases"]} == {
        record["record_id"] for record in source["records"]
    }
    for record, case in zip(source["records"], expectations["cases"], strict=True):
        assert case["record_id"] == record["record_id"]
        assert case["group_id"] == record["group_id"]
        assert case["language"] == record["language"]
        assert case["role"] == record["role"]
        assert case["exact_text_sha256"] == sha256(record["text"].encode("utf-8")).hexdigest()
        assert case["reference_state"] == "synthetic_expected_not_human_reviewed"
    assert all(record["text"] not in expectations_bytes.decode("utf-8")
               for record in source["records"])

    withdraw(registry, lock["rights_manifest_sha256"])
    for operation in ("read", "transform", "review", "regenerate", "publish"):
        assert decision(operation).reason == "withdrawn_or_unknown_state"
