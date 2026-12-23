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
