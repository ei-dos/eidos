"""E90 exact-version approval transition and production identity fence."""

import json
from pathlib import Path
import shutil

import pytest

from eidos.pdm.meaning_catalog import (
    CatalogApprovalRequired,
    CatalogValidationError,
    emit_production_meanings,
    indexable_meanings,
    load_approved_catalog,
    review_draft_catalogs,
)


ROOT = Path(__file__).parents[2] / "docs/ontology/base-meanings"


def test_exact_pm_approved_version_exposes_stable_distinct_production_ids():
    approved = load_approved_catalog(ROOT)
    draft = review_draft_catalogs(ROOT)
    assert approved.candidate_version == draft.candidate_version
    assert approved.review_map_version == draft.map_version
    assert approved.map_version == "pdm-map:v0.7-m4:approved-v1"
    assert approved.map_version != draft.map_version
    assert approved.review_map_contract_sha256 == draft.map_contract_sha256
    assert approved.map_contract_sha256 != draft.map_contract_sha256
    assert (approved.approved_count, approved.screen_connected_count) == (10800, 0)
    assert len(approved.meanings) == 10800
    assert len({item.production_id for item in approved.meanings}) == 10800
    assert not ({item.production_id for item in approved.meanings}
                & {item.draft_id for item in approved.meanings})
    assert all(len(item.definition_sha256) == 64 and len(item.rule_sha256) == 64
               and item.map_version == approved.map_version for item in approved.meanings)
    assert approved.meanings[0].production_id == "pdm:v0.7-m4/aesthetics_expression/r01/m001"
    with pytest.raises(CatalogApprovalRequired):
        emit_production_meanings(draft)
    with pytest.raises(CatalogApprovalRequired):
        indexable_meanings(draft)


def test_approved_loader_requires_separate_manifest(tmp_path):
    target = tmp_path / "catalog"
    shutil.copytree(ROOT, target)
    (target / "approval-manifest.json").unlink()
    with pytest.raises(CatalogValidationError):
        load_approved_catalog(target)


@pytest.mark.parametrize("mutation", ["duplicate", "missing", "wrong_hash", "wrong_decision",
                                       "wrong_version", "wrong_review_version", "wrong_contract"])
def test_approved_loader_rejects_manifest_bypass(tmp_path, mutation):
    target = tmp_path / "catalog"
    shutil.copytree(ROOT, target)
    path = target / "approval-manifest.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    if mutation == "duplicate":
        data["meanings"][1]["production_id"] = data["meanings"][0]["production_id"]
    elif mutation == "missing":
        data["meanings"].pop()
    elif mutation == "wrong_hash":
        data["meanings"][0]["definition_sha256"] = "0" * 64
    elif mutation == "wrong_decision":
        data["approval"]["approved_review_manifest_sha256"] = "0" * 64
    elif mutation == "wrong_version":
        data["map_version"] = data["review_map_version"]
    elif mutation == "wrong_contract":
        data["map_contract_sha256"] = data["review_map_contract_sha256"]
    else:
        data["review_map_version"] = "pdm-map:unapproved"
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    with pytest.raises(CatalogValidationError):
        load_approved_catalog(target)


def test_changed_definition_revokes_exact_version_approval(tmp_path):
    target = tmp_path / "catalog"
    shutil.copytree(ROOT, target)
    path = target / "preferences/catalog.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    data["regions"][0]["meanings"][0]["definition"] += " Changed."
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    with pytest.raises(CatalogValidationError):
        load_approved_catalog(target)
