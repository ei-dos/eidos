"""Read-only validation and approval fence for the E90 draft meaning catalogs.

Technical validation produces review candidates, never production meanings.
PM01 approval of the complete saved version is an external gate on EIDOS-90;
this first slice deliberately has no production or indexing output path.
"""

from __future__ import annotations

import json
import stat
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path
from typing import Any

EXPECTED_AXES = (
    "aesthetics_expression", "behavior_patterns", "core_values",
    "decision_criteria", "emotional_responses", "goals_aspirations",
    "inquiry_depth", "interest_topics", "motivation_drivers",
    "preferences", "relationship_style", "thinking_style",
)
REVIEW_SCHEMA = "eidos-meaning-review-candidate-v1"
MAP_VERSION = "pdm-map:v0.7-m4-review-candidate:v1"
APPROVED_MAP_VERSION = "pdm-map:v0.7-m4:approved-v1"
MANIFEST_NAME = "review-manifest.json"
SEMANTIC_REVIEW_NAME = "semantic-review.json"
APPROVAL_MANIFEST_NAME = "approval-manifest.json"
APPROVED_REVIEW_MANIFEST_SHA256 = "21c461fd1e9c0d8c45a3418f90cd69064f30adb28b255d8cea0488b25e1715d2"
APPROVED_SEMANTIC_REVIEW_SHA256 = "8ceef4060f4748d510ed32924006d501c53e19e15be98b9284d083e3f4aab415"
APPROVED_CANDIDATE_VERSION = "eidos-base-meaning-candidate-v0.7-m4:95834247b8457abf77ec7155af0da29bd530dfe59ab73dd87c6b00e857767916"
APPROVED_DECISION = {
    "task_id": "EIDOS-90",
    "role": "PM01",
    "card_url": "https://app.notion.com/p/43f3269b1acd8190873de42524206b75",
    "approved_candidate_commit": "18cbc7e234cf8bb0002224ae86bbc7d07812c3ca",
    "candidate_version": APPROVED_CANDIDATE_VERSION,
    "approved_review_manifest_sha256": APPROVED_REVIEW_MANIFEST_SHA256,
    "approved_semantic_review_sha256": APPROVED_SEMANTIC_REVIEW_SHA256,
}
ASSIGNMENT_RULES = {
    "source": "validated direct user evidence with exact source lineage and time state",
    "hlm": "supported authored meaning and ownership; abstain on quote, negation, ambiguity or conflict",
    "pdm": "both target or focus and qualifying condition must have direct evidence",
    "boundary": "unsupported or out-of-domain evidence remains unassigned; draft IDs never activate cells",
}
_CATALOG_KEYS = frozenset({
    "schema", "status", "identity", "axis_id", "axis_name",
    "region_count", "meaning_count", "regions",
})
_REGION_KEYS = frozenset({
    "draft_region", "region_number", "name", "include",
    "exclude_or_neighbor", "count", "meanings",
})
_MEANING_KEYS = frozenset({
    "draft_id", "slot", "kind", "label", "definition", "requires",
    "excludes", "contrast_check", "review_status",
})
_COMPOSED_KEYS = _MEANING_KEYS | {"target_or_focus", "qualifying_condition"}


class CatalogValidationError(ValueError):
    """The draft set or its frozen review manifest is malformed or changed."""


class CatalogApprovalRequired(PermissionError):
    """Drafts have no PM-approved production/indexing representation."""


@dataclass(frozen=True, slots=True)
class CatalogReview:
    candidate_version: str
    map_version: str
    map_contract_sha256: str
    catalog_set_sha256: str
    definition_rule_set_sha256: str
    catalog_hashes: tuple[tuple[str, str], ...]
    definition_rule_hashes: tuple[tuple[str, str], ...]
    draft_count: int
    technical_valid_count: int
    pm_approved_count: int
    screen_connected_count: int


@dataclass(frozen=True, slots=True)
class ApprovedMeaning:
    production_id: str
    draft_id: str
    map_version: str
    label: str
    definition: str
    requires: str
    excludes: str
    definition_sha256: str
    rule_sha256: str
    target_or_focus: str | None = None
    qualifying_condition: str | None = None


@dataclass(frozen=True, slots=True)
class ApprovedCatalog:
    candidate_version: str
    map_version: str
    map_contract_sha256: str
    review_map_version: str
    review_map_contract_sha256: str
    approved_count: int
    screen_connected_count: int
    meanings: tuple[ApprovedMeaning, ...]


def _require(condition: bool, message: str) -> None:
    if not condition:
        raise CatalogValidationError(message)


def _text(value: object, label: str) -> str:
    _require(isinstance(value, str) and bool(value.strip()), f"{label} must be nonempty text")
    return value


def _strict_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise CatalogValidationError(f"duplicate JSON key: {key}")
        result[key] = value
    return result


def _read_json(path: Path, *, max_bytes: int) -> tuple[dict[str, Any], bytes]:
    _require(not path.is_symlink() and path.is_file(), f"catalog file must be regular: {path.name}")
    _require(stat.S_ISREG(path.stat().st_mode) and path.stat().st_size <= max_bytes,
             f"catalog file exceeds bound: {path.name}")
    raw = path.read_bytes()
    try:
        value = json.loads(raw.decode("utf-8"), object_pairs_hook=_strict_object)
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise CatalogValidationError(f"catalog JSON is invalid: {path.name}") from exc
    _require(isinstance(value, dict), f"catalog root must be an object: {path.name}")
    return value, raw


def _digest(value: object) -> str:
    raw = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return sha256(raw).hexdigest()


def validate_draft_catalogs(root: Path) -> CatalogReview:
    """Validate all 12×9×100 saved drafts without granting approval."""
    root = Path(root)
    paths = sorted(root.glob("*/catalog.json"))
    _require(len(paths) == len(EXPECTED_AXES)
             and tuple(path.parent.name for path in paths) == EXPECTED_AXES,
             "exactly the 12 expected axis catalogs are required")

    seen_ids: set[str] = set()
    seen_definitions: set[str] = set()
    contrast_refs: list[str] = []
    catalog_hashes: list[tuple[str, str]] = []
    rule_hashes: list[tuple[str, str]] = []
    for path in paths:
        axis = path.parent.name
        data, raw = _read_json(path, max_bytes=2_000_000)
        catalog_hashes.append((axis, sha256(raw).hexdigest()))
        _require(set(data) == _CATALOG_KEYS, f"{axis}: catalog fields differ")
        _require(data["schema"] == "eidos-base-meaning-candidates-3"
                 and data["status"] == "authoring_draft_not_approved"
                 and data["identity"] == "draft_not_production_id", f"{axis}: draft identity changed")
        _require(data["axis_id"] == axis and bool(_text(data["axis_name"], "axis_name")),
                 f"{axis}: axis identity changed")
        _require(type(data["region_count"]) is int and data["region_count"] == 9
                 and type(data["meaning_count"]) is int and data["meaning_count"] == 900,
                 f"{axis}: axis counts differ")
        regions = data["regions"]
        _require(isinstance(regions, list) and len(regions) == 9, f"{axis}: regions differ")
        region_numbers: set[int] = set()
        for region in regions:
            _require(isinstance(region, dict) and set(region) == _REGION_KEYS,
                     f"{axis}: region fields differ")
            number = region["region_number"]
            _require(type(number) is int and 1 <= number <= 9 and number not in region_numbers,
                     f"{axis}: duplicate or invalid region number")
            region_numbers.add(number)
            prefix = f"{axis}/r{number:02d}"
            _require(region["draft_region"] == prefix, f"{prefix}: draft region differs")
            for field in ("name", "include", "exclude_or_neighbor"):
                _text(region[field], f"{prefix}.{field}")
            _require(region["include"] != region["exclude_or_neighbor"],
                     f"{prefix}: inclusion and exclusion rules coincide")
            meanings = region["meanings"]
            _require(type(region["count"]) is int and region["count"] == 100
                     and isinstance(meanings, list) and len(meanings) == 100,
                     f"{prefix}: meaning count differs")
            slots: set[int] = set()
            composed_pairs: set[tuple[str, str]] = set()
            for meaning in meanings:
                _require(isinstance(meaning, dict), f"{prefix}: meaning must be an object")
                slot = meaning.get("slot")
                _require(type(slot) is int and 1 <= slot <= 100 and slot not in slots,
                         f"{prefix}: duplicate or invalid slot")
                slots.add(slot)
                authored = slot <= 2
                _require(set(meaning) == (_MEANING_KEYS if authored else _COMPOSED_KEYS),
                         f"{prefix}: meaning fields differ")
                expected_id = f"{prefix}/{'r3-' if authored else ''}m{slot:03d}"
                draft_id = meaning["draft_id"]
                _require(draft_id == expected_id and draft_id not in seen_ids,
                         f"{prefix}: duplicate or unstable draft ID")
                seen_ids.add(draft_id)
                _require(meaning["kind"] == ("individually_authored_candidate" if authored
                                              else "composed_candidate")
                         and meaning["review_status"] == "not_reviewed",
                         f"{draft_id}: review state or kind differs")
                for field in ("label", "definition", "requires", "excludes"):
                    _text(meaning[field], f"{draft_id}.{field}")
                _require(meaning["definition"] not in seen_definitions,
                         f"{draft_id}: duplicate definition")
                seen_definitions.add(meaning["definition"])
                _require(meaning["requires"] != meaning["excludes"],
                         f"{draft_id}: inclusion and exclusion rules coincide")
                contrast = meaning["contrast_check"]
                _require(isinstance(contrast, dict), f"{draft_id}: contrast rule is missing")
                if authored:
                    other = f"{prefix}/r3-m{3-slot:03d}"
                    _require(contrast == {"other_anchor_candidate": other},
                             f"{draft_id}: authored contrast differs")
                    contrast_refs.append(other)
                else:
                    target = _text(meaning["target_or_focus"], f"{draft_id}.target_or_focus")
                    condition = _text(meaning["qualifying_condition"], f"{draft_id}.qualifying_condition")
                    _require(target in meaning["requires"] and condition in meaning["requires"],
                             f"{draft_id}: direct target/condition requirement differs")
                    _require((target, condition) not in composed_pairs,
                             f"{draft_id}: composed target/condition is duplicated")
                    composed_pairs.add((target, condition))
                    _require(set(contrast) == {"same_target_other_conditions",
                                               "same_condition_other_targets"},
                             f"{draft_id}: composed contrast fields differ")
                    range_text = _text(contrast["same_target_other_conditions"], "contrast range")
                    endpoints = range_text.split("–")
                    _require(len(endpoints) == 2 and all(item.startswith(prefix + "/m") for item in endpoints),
                             f"{draft_id}: contrast range differs")
                    contrast_refs.extend(endpoints)
                    others = contrast["same_condition_other_targets"]
                    _require(isinstance(others, list) and len(others) == 6
                             and all(isinstance(item, str) for item in others)
                             and len(set(others)) == 6,
                             f"{draft_id}: contrast target list differs")
                    contrast_refs.extend(others)
                rule_hashes.append((draft_id, _digest({
                    "axis_id": axis, "region_number": number,
                    "region_include": region["include"],
                    "region_exclude": region["exclude_or_neighbor"],
                    "meaning": meaning,
                })))
            _require(slots == set(range(1, 101)), f"{prefix}: slots are incomplete")
            targets = {target for target, _condition in composed_pairs}
            conditions = {condition for _target, condition in composed_pairs}
            _require(len(targets) == 7 and len(conditions) == 14
                     and composed_pairs == {(target, condition) for target in targets for condition in conditions},
                     f"{prefix}: 7-by-14 composed rules are incomplete")
        _require(region_numbers == set(range(1, 10)), f"{axis}: regions are incomplete")
    _require(len(seen_ids) == len(seen_definitions) == 10800,
             "the catalog must contain 10,800 unique IDs and definitions")
    _require(all(ref in seen_ids for ref in contrast_refs),
             "a contrast rule references a missing draft")

    catalog_hashes.sort()
    rule_hashes.sort()
    catalog_set_sha = sha256("\n".join(f"{key}:{digest}" for key, digest in catalog_hashes).encode()).hexdigest()
    rule_set_sha = sha256("\n".join(f"{key}:{digest}" for key, digest in rule_hashes).encode()).hexdigest()
    map_contract_sha = _digest({"map_version": MAP_VERSION, "assignment_rules": ASSIGNMENT_RULES})
    review_sha = sha256(f"{catalog_set_sha}:{rule_set_sha}:{map_contract_sha}".encode()).hexdigest()
    return CatalogReview(
        candidate_version=f"eidos-base-meaning-candidate-v0.7-m4:{review_sha}",
        map_version=MAP_VERSION,
        map_contract_sha256=map_contract_sha,
        catalog_set_sha256=catalog_set_sha,
        definition_rule_set_sha256=rule_set_sha,
        catalog_hashes=tuple(catalog_hashes),
        definition_rule_hashes=tuple(rule_hashes),
        draft_count=10800,
        technical_valid_count=10800,
        pm_approved_count=0,
        screen_connected_count=0,
    )


def manifest_payload(review: CatalogReview, semantic_review_sha256: str) -> dict[str, Any]:
    """The frozen PM review target; it contains no approval or production IDs."""
    return {
        "schema": REVIEW_SCHEMA,
        "status": "technical_candidate_pending_pm_approval",
        "task_id": "EIDOS-90",
        "candidate_version": review.candidate_version,
        "map_version": review.map_version,
        "map_contract_sha256": review.map_contract_sha256,
        "catalog_set_sha256": review.catalog_set_sha256,
        "definition_rule_set_sha256": review.definition_rule_set_sha256,
        "semantic_review_sha256": semantic_review_sha256,
        "catalog_sha256_by_axis": dict(review.catalog_hashes),
        "definition_rule_sha256_algorithm": "sha256-canonical-json-v1:axis,region,rules,meaning",
        "assignment_rules": ASSIGNMENT_RULES,
        "counts": {
            "draft": review.draft_count,
            "technical_valid": review.technical_valid_count,
            "pm_approved": review.pm_approved_count,
            "screen_connected": review.screen_connected_count,
        },
        "pm_approval": None,
    }


def review_draft_catalogs(root: Path) -> CatalogReview:
    """Validate the catalog and its exact saved review manifest together."""
    review = validate_draft_catalogs(root)
    audit, audit_raw = _read_json(Path(root) / SEMANTIC_REVIEW_NAME, max_bytes=262_144)
    _require(audit.get("schema") == "eidos-semantic-candidate-screen-v1"
             and audit.get("authoring_role") == "Slave07"
             and audit.get("status") == "EIDOS-authored_screen_pending_PM01_review"
             and audit.get("coverage") == {"regions": 108, "authored_anchors": 216,
                                            "composed_pairs": 10584},
             "semantic review method or coverage differs")
    regions = audit.get("regions")
    _require(isinstance(regions, list) and len(regions) == 108,
             "semantic review region inventory differs")
    _text(audit.get("method"), "semantic review method")
    _text(audit.get("limits"), "semantic review limits")
    axis_checks = audit.get("axis_checks")
    _require(isinstance(axis_checks, dict) and set(axis_checks) == set(EXPECTED_AXES)
             and all(isinstance(value, str) and value.strip() for value in axis_checks.values()),
             "semantic review axis checks differ")
    issues = audit.get("issues")
    _require(isinstance(issues, list) and len(issues) == 6
             and all(isinstance(item, dict) for item in issues),
             "semantic review issues differ")
    _require(all(isinstance(item.get("issue_id"), str) for item in issues)
             and len({item["issue_id"] for item in issues}) == len(issues)
             and all(item.get("affected_composed_count") == 7
                     and isinstance(item.get("reason"), str) and item["reason"].strip()
                     for item in issues),
             "semantic review issue evidence differs")
    expected: list[dict[str, Any]] = []
    for axis in EXPECTED_AXES:
        catalog, _ = _read_json(Path(root) / axis / "catalog.json", max_bytes=2_000_000)
        for region in catalog["regions"]:
            meanings = region["meanings"]
            expected.append({
                "draft_region": region["draft_region"],
                "name": region["name"],
                "authored_anchor_ids": [item["draft_id"] for item in meanings[:2]],
                "targets": list(dict.fromkeys(item["target_or_focus"] for item in meanings[2:])),
                "conditions": list(dict.fromkeys(item["qualifying_condition"] for item in meanings[2:])),
                "composed_pair_count": 98,
                "issue_ids": [item["issue_id"] for item in issues
                              if item.get("draft_region") == region["draft_region"]],
            })
    _require(regions == expected, "semantic review inventory differs from saved catalog")
    _require(all(item.get("draft_region") in {region["draft_region"] for region in expected}
                 and item.get("condition_after") in next(region["conditions"] for region in expected
                                                    if region["draft_region"] == item["draft_region"])
                 and item.get("condition_before") not in next(region["conditions"] for region in expected
                                                        if region["draft_region"] == item["draft_region"])
                 for item in issues), "semantic review resolutions differ from saved catalog")
    manifest, _raw = _read_json(Path(root) / MANIFEST_NAME, max_bytes=16_384)
    _require(manifest == manifest_payload(review, sha256(audit_raw).hexdigest()),
             "frozen review manifest differs from catalog/rule bytes")
    return review


def _approved_payload(root: Path, review: CatalogReview) -> tuple[dict[str, Any], tuple[ApprovedMeaning, ...]]:
    """Build the exact approved identity table only after the fixed PM decision matches."""
    rule_hashes = dict(review.definition_rule_hashes)
    meanings: list[ApprovedMeaning] = []
    rows: list[dict[str, str]] = []
    for axis in EXPECTED_AXES:
        catalog, _ = _read_json(root / axis / "catalog.json", max_bytes=2_000_000)
        for region in catalog["regions"]:
            for item in region["meanings"]:
                draft_id = item["draft_id"]
                meaning = ApprovedMeaning(
                    production_id=f"pdm:v0.7-m4/{axis}/r{region['region_number']:02d}/m{item['slot']:03d}",
                    draft_id=draft_id,
                    map_version=APPROVED_MAP_VERSION,
                    label=item["label"],
                    definition=item["definition"],
                    requires=item["requires"],
                    excludes=item["excludes"],
                    definition_sha256=sha256(item["definition"].encode("utf-8")).hexdigest(),
                    rule_sha256=rule_hashes[draft_id],
                    target_or_focus=item.get("target_or_focus"),
                    qualifying_condition=item.get("qualifying_condition"),
                )
                meanings.append(meaning)
                rows.append({
                    "production_id": meaning.production_id,
                    "draft_id": meaning.draft_id,
                    "definition_sha256": meaning.definition_sha256,
                    "rule_sha256": meaning.rule_sha256,
                })
    payload = {
        "schema": "eidos-approved-meaning-map-v1",
        "status": "PM01_approved_exact_candidate",
        "approval": APPROVED_DECISION,
        "map_version": APPROVED_MAP_VERSION,
        "map_contract_sha256": _digest({"map_version": APPROVED_MAP_VERSION,
                                         "assignment_rules": ASSIGNMENT_RULES}),
        "review_map_version": review.map_version,
        "review_map_contract_sha256": review.map_contract_sha256,
        "catalog_set_sha256": review.catalog_set_sha256,
        "definition_rule_set_sha256": review.definition_rule_set_sha256,
        "approved_count": 10800,
        "screen_connected_count": 0,
        "meanings": rows,
    }
    return payload, tuple(meanings)


def load_approved_catalog(root: Path) -> ApprovedCatalog:
    """Expose production IDs only for PM01's byte-pinned E90 decision."""
    root = Path(root)
    review = review_draft_catalogs(root)
    _require(review.candidate_version == APPROVED_CANDIDATE_VERSION,
             "catalog candidate is not the PM01-approved version")
    _manifest, manifest_raw = _read_json(root / MANIFEST_NAME, max_bytes=16_384)
    _require(sha256(manifest_raw).hexdigest() == APPROVED_REVIEW_MANIFEST_SHA256,
             "review manifest is not the PM01-approved bytes")
    _audit, audit_raw = _read_json(root / SEMANTIC_REVIEW_NAME, max_bytes=262_144)
    _require(sha256(audit_raw).hexdigest() == APPROVED_SEMANTIC_REVIEW_SHA256,
             "semantic review is not the PM01-approved bytes")
    expected, meanings = _approved_payload(root, review)
    saved, _ = _read_json(root / APPROVAL_MANIFEST_NAME, max_bytes=4_000_000)
    _require(saved == expected, "approval manifest differs from the PM01-approved meaning identities")
    _require(len(meanings) == len({item.production_id for item in meanings}) == 10800,
             "production meaning IDs are missing or duplicated")
    return ApprovedCatalog(
        candidate_version=review.candidate_version,
        map_version=APPROVED_MAP_VERSION,
        map_contract_sha256=expected["map_contract_sha256"],
        review_map_version=review.map_version,
        review_map_contract_sha256=review.map_contract_sha256,
        approved_count=len(meanings),
        screen_connected_count=0,
        meanings=meanings,
    )


def emit_production_meanings(review: CatalogReview) -> tuple[object, ...]:
    """Fail closed until a separate PM-approved production version is delivered."""
    if not isinstance(review, CatalogReview):
        raise TypeError("review must be CatalogReview")
    raise CatalogApprovalRequired("EIDOS-90 drafts have no PM-approved production meaning version")


def indexable_meanings(review: CatalogReview) -> tuple[object, ...]:
    """No draft is eligible for model embedding or pgvector indexing."""
    return emit_production_meanings(review)
