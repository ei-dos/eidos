"""EIDOS-90 draft catalog safety and version review tests."""

from pathlib import Path
import json
import shutil

import pytest

from eidos.pdm.meaning_catalog import (
    CatalogApprovalRequired,
    CatalogValidationError,
    emit_production_meanings,
    indexable_meanings,
    review_draft_catalogs,
    validate_draft_catalogs,
)


CATALOG_ROOT = Path(__file__).parents[2] / "docs/ontology/base-meanings"


def test_listening_without_interruption_requires_a_spoken_turn_not_written_message():
    catalog = json.loads((CATALOG_ROOT / "relationship_style/catalog.json").read_text(encoding="utf-8"))
    region = catalog["regions"][1]
    meaning = next(item for item in region["meanings"] if item["draft_id"] == "relationship_style/r02/m004")

    assert meaning["target_or_focus"] == "말을 끊지 않고 듣기"
    assert meaning["qualifying_condition"] == "음성 통화에서"


def test_surprise_is_not_asserted_before_the_unexpected_event_is_encountered():
    catalog = json.loads((CATALOG_ROOT / "emotional_responses/catalog.json").read_text(encoding="utf-8"))
    region = catalog["regions"][4]
    composed = region["meanings"][2:]
    assert "예상 중" not in {meaning["qualifying_condition"] for meaning in composed}


def test_sleep_does_not_require_mid_sleep_reporting_or_joint_execution():
    catalog = json.loads((CATALOG_ROOT / "behavior_patterns/catalog.json").read_text(encoding="utf-8"))
    region = catalog["regions"][7]
    composed = region["meanings"][2:]
    conditions = {meaning["qualifying_condition"] for meaning in composed}
    assert "중간 상태 보고" not in conditions
    assert "공동으로 함" not in conditions


def test_reconciliation_does_not_precede_the_conflict_it_repairs():
    catalog = json.loads((CATALOG_ROOT / "relationship_style/catalog.json").read_text(encoding="utf-8"))
    region = catalog["regions"][6]
    assert "사전에" not in {meaning["qualifying_condition"] for meaning in region["meanings"][2:]}


def test_anticipation_is_tied_to_a_future_event_not_its_aftermath():
    catalog = json.loads((CATALOG_ROOT / "emotional_responses/catalog.json").read_text(encoding="utf-8"))
    region = catalog["regions"][7]
    assert "사건 직후" not in {meaning["qualifying_condition"] for meaning in region["meanings"][2:]}


def test_all_10800_unreviewed_drafts_cannot_be_emitted_or_indexed_as_production():
    review = review_draft_catalogs(CATALOG_ROOT)

    assert (review.draft_count, review.technical_valid_count,
            review.pm_approved_count, review.screen_connected_count) == (10800, 10800, 0, 0)
    with pytest.raises(CatalogApprovalRequired):
        emit_production_meanings(review)
    with pytest.raises(CatalogApprovalRequired):
        indexable_meanings(review)
    assert len(review.catalog_hashes) == 12
    assert len(review.definition_rule_hashes) == 10800
    assert len({key for key, _digest in review.definition_rule_hashes}) == 10800
    assert len({_digest for _key, _digest in review.definition_rule_hashes}) == 10800
    assert len(review.candidate_version.rsplit(":", 1)[-1]) == 64
    assert len(review.map_contract_sha256) == 64


def test_semantic_screen_lists_every_region_anchor_and_grid_without_claiming_approval():
    audit = json.loads((CATALOG_ROOT / "semantic-review.json").read_text(encoding="utf-8"))
    assert audit["authoring_role"] == "Slave07"
    assert audit["status"] == "EIDOS-authored_screen_pending_PM01_review"
    assert audit["coverage"] == {"regions": 108, "authored_anchors": 216,
                                 "composed_pairs": 10584}
    assert len(audit["regions"]) == 108
    assert len({region["draft_region"] for region in audit["regions"]}) == 108
    assert sum(len(region["authored_anchor_ids"]) for region in audit["regions"]) == 216
    assert all(len(region["targets"]) == 7 and len(region["conditions"]) == 14
               and region["composed_pair_count"] == 98 for region in audit["regions"])
    assert {item["issue_id"] for item in audit["issues"]} == {
        "E90-S01", "E90-S02", "E90-S03", "E90-S04", "E90-S05", "E90-S06"}
    assert sum(item["affected_composed_count"] for item in audit["issues"]) == 42
    assert review_draft_catalogs(CATALOG_ROOT).pm_approved_count == 0


def test_changed_semantic_screen_invalidates_frozen_candidate(tmp_path):
    target = tmp_path / "catalog"
    shutil.copytree(CATALOG_ROOT, target)
    path = target / "semantic-review.json"
    audit = json.loads(path.read_text(encoding="utf-8"))
    audit["issues"][0]["reason"] += " Changed."
    path.write_text(json.dumps(audit, ensure_ascii=False), encoding="utf-8")
    with pytest.raises(CatalogValidationError, match="frozen review manifest"):
        review_draft_catalogs(target)


@pytest.mark.parametrize("mutation", ["duplicate_id", "duplicate_definition", "missing_rule", "premature_approval"])
def test_catalog_shape_and_approval_violations_fail_closed(tmp_path, mutation):
    target = tmp_path / "catalog"
    shutil.copytree(CATALOG_ROOT, target)
    path = target / "preferences/catalog.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    first, second = data["regions"][0]["meanings"][:2]
    if mutation == "duplicate_id":
        second["draft_id"] = first["draft_id"]
    elif mutation == "duplicate_definition":
        second["definition"] = first["definition"]
    elif mutation == "missing_rule":
        first["requires"] = ""
    else:
        first["review_status"] = "approved"
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")

    with pytest.raises(CatalogValidationError):
        review_draft_catalogs(target)


def test_changed_definition_has_new_identity_and_invalidates_frozen_manifest(tmp_path):
    original = review_draft_catalogs(CATALOG_ROOT)
    target = tmp_path / "catalog"
    shutil.copytree(CATALOG_ROOT, target)
    path = target / "preferences/catalog.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    draft = data["regions"][0]["meanings"][0]
    draft_id = draft["draft_id"]
    draft["definition"] += " 합성 변경 검증용."
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")

    changed = validate_draft_catalogs(target)
    before = dict(original.definition_rule_hashes)
    after = dict(changed.definition_rule_hashes)
    assert before[draft_id] != after[draft_id]
    assert sum(before[key] != after[key] for key in before) == 1
    assert changed.catalog_set_sha256 != original.catalog_set_sha256
    with pytest.raises(CatalogValidationError, match="frozen review manifest"):
        review_draft_catalogs(target)
