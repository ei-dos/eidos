"""Write content-free split mechanics evidence for the pinned synthetic kit."""

from __future__ import annotations

import argparse
from collections import Counter
import hashlib
import json
from pathlib import Path
import sys
from typing import Any

REPOSITORY_ROOT = Path(__file__).resolve().parents[2]
KIT_MANIFEST_SHA256 = "2063d57c4f2ef55e574b1a54ccf624d8043772cb7c2243cae7b2ce928fe402ce"
KIT_INPUTS = {
    "data/development_inputs.jsonl": "317444e32b953faf95a7bf7955a7d974f62287402b992aa26a6f39c6ca479111",
    "data/held_out_inputs.jsonl": "c8b2d73c3df1d31a930f4dfd4d328dadc7a34b64cdd720bdcf9f8238e01f17e8",
}
DEFAULT_KIT_ROOT = Path.home() / "Downloads/EIDOS-Annotation-Kit-v0.1"
DEFAULT_OUTPUT = REPOSITORY_ROOT / "evals/fixtures/v05/split-audits/synthetic-kit-split-audit-v1.json"
_INPUT_FIELDS = {
    "case_id", "context", "conversation_group_id", "language", "message_time_utc", "target_text",
}
sys.path.insert(0, str(REPOSITORY_ROOT / "src"))

from eidos.dataset.config import load_dataset_config
from eidos.dataset.releases import LEGACY_MANIFEST_RELATIVE_PATH, load_dataset_release
from eidos.dataset.rights import SYNTHETIC_PURPOSE
from eidos.quality.v05_mapping_eval import DatasetSplit, assign_group_splits


class SplitAuditError(ValueError):
    """Content-free failure for the pinned split-only audit."""


def _sha256(path: Path) -> tuple[bytes, str]:
    try:
        payload = path.read_bytes()
    except OSError:
        raise SplitAuditError("AUDIT_INPUT_UNAVAILABLE") from None
    return payload, hashlib.sha256(payload).hexdigest()


def _read_metadata_rows(payload: bytes) -> list[tuple[str, str]]:
    rows: list[tuple[str, str]] = []
    try:
        for line in payload.splitlines():
            record: Any = json.loads(line)
            if not isinstance(record, dict):
                raise SplitAuditError("AUDIT_RECORD_INVALID")
            if set(record) != _INPUT_FIELDS:
                raise SplitAuditError("AUDIT_RECORD_SCHEMA_UNSUPPORTED")
            group_id = record.get("conversation_group_id")
            language = record.get("language")
            if (
                not isinstance(group_id, str)
                or not group_id
                or not isinstance(language, str)
                or language not in {"ko", "en"}
            ):
                raise SplitAuditError("AUDIT_RECORD_METADATA_INVALID")
            rows.append((group_id, language))
    except (json.JSONDecodeError, UnicodeDecodeError):
        raise SplitAuditError("AUDIT_INPUT_INVALID") from None
    if not rows:
        raise SplitAuditError("AUDIT_INPUT_EMPTY")
    return rows


def build_audit_report(kit_root: Path) -> dict[str, object]:
    manifest_path = kit_root / "dataset_manifest.json"
    manifest_bytes, manifest_sha256 = _sha256(manifest_path)
    if manifest_sha256 != KIT_MANIFEST_SHA256:
        raise SplitAuditError("KIT_MANIFEST_CHECKSUM_MISMATCH")
    try:
        manifest: Any = json.loads(manifest_bytes)
    except (json.JSONDecodeError, UnicodeDecodeError):
        raise SplitAuditError("KIT_MANIFEST_INVALID") from None
    if (
        not isinstance(manifest, dict)
        or manifest.get("dataset_version") != "eidos-m6-synthetic-candidates-v0.1"
        or manifest.get("data_origin") != "wholly synthetic; no user data"
        or manifest.get("rows") != 400
        or manifest.get("input_sha256") != KIT_INPUTS
    ):
        raise SplitAuditError("KIT_MANIFEST_UNSUPPORTED")

    input_rows: list[tuple[str, str]] = []
    source_hashes: dict[str, str] = {}
    for relative_path, expected_sha256 in KIT_INPUTS.items():
        payload, actual_sha256 = _sha256(kit_root / relative_path)
        if actual_sha256 != expected_sha256:
            raise SplitAuditError("KIT_SOURCE_CHECKSUM_MISMATCH")
        source_hashes[relative_path] = actual_sha256
        input_rows.extend(_read_metadata_rows(payload))
    if len(input_rows) != manifest["rows"]:
        raise SplitAuditError("KIT_ROW_COUNT_MISMATCH")
    language_totals = Counter(language for _, language in input_rows)
    if language_totals != Counter({"ko": manifest.get("ko"), "en": manifest.get("en")}):
        raise SplitAuditError("KIT_LANGUAGE_COUNTS_MISMATCH")

    groups_by_language: dict[str, set[str]] = {"ko": set(), "en": set()}
    rows_by_language: Counter[str] = Counter()
    for group_id, language in input_rows:
        groups_by_language[language].add(group_id)
        rows_by_language[language] += 1
    if any(len(groups_by_language[language]) != rows_by_language[language] for language in ("ko", "en")):
        raise SplitAuditError("KIT_GROUP_ASSIGNMENT_NOT_ONE_TO_ONE")

    release = load_dataset_release(
        LEGACY_MANIFEST_RELATIVE_PATH,
        REPOSITORY_ROOT,
        requested_purpose=SYNTHETIC_PURPOSE,
    )
    config = load_dataset_config(release)
    plan = assign_group_splits(
        [group_id for group_id, _ in input_rows],
        seed=config.split_seed,
        held_out_fraction=config.held_out_fraction,
    )
    split_for_group = {item.conversation_group_id: item.split for item in plan.assignments}
    if len(split_for_group) != len(input_rows):
        raise SplitAuditError("KIT_GROUPS_NOT_UNIQUE")

    counts: dict[str, dict[str, int]] = {
        language: {split.value: 0 for split in DatasetSplit}
        for language in ("ko", "en")
    }
    group_counts: dict[str, dict[str, int]] = {
        language: {split.value: 0 for split in DatasetSplit}
        for language in ("ko", "en")
    }
    groups_seen: dict[str, set[tuple[str, DatasetSplit]]] = {"ko": set(), "en": set()}
    for group_id, language in input_rows:
        split = split_for_group[group_id]
        counts[language][split.value] += 1
        groups_seen[language].add((group_id, split))
    for language in ("ko", "en"):
        for group_id, split in groups_seen[language]:
            group_counts[language][split.value] += 1

    overlap_count = sum(
        len({group for group, split in groups_seen[language] if split is DatasetSplit.TRAIN}
            & {group for group, split in groups_seen[language] if split is DatasetSplit.HELD_OUT})
        for language in ("ko", "en")
    )
    if overlap_count:
        raise SplitAuditError("GROUP_LEAKAGE_DETECTED")

    return {
        "audit_schema": "eidos.v05.synthetic-split-audit.v1",
        "audit_implementation_sha256": hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
        "purpose": "split_and_group_leakage_mechanics_only",
        "eidos_reference_release": {
            "release_id": release.release_id,
            "release_key": release.release_key,
            "manifest_sha256": release.manifest_sha256,
            "source_id": release.source_id,
            "source_sha256": release.source_sha256,
            "config_sha256": release.config_sha256,
            "registry_sha256": release.registry_sha256,
            "guideline_sha256": release.guideline_sha256,
            "split_version": config.split_version,
        },
        "audit_input": {
            "dataset_version": manifest["dataset_version"],
            "data_origin": "wholly_synthetic_user_supplied_kit",
            "manifest_sha256": manifest_sha256,
            "source_sha256": source_hashes,
        },
        "assignment": {
            "algorithm": plan.split_version,
            "seed": plan.seed,
            "held_out_fraction": plan.held_out_fraction,
            "assignment_count": len(plan.assignments),
            "group_ids_emitted": False,
            "label_values_read": False,
            "source_text_emitted": False,
        },
        "counts_by_language": {
            language: {
                "rows": counts[language],
                "independent_groups": group_counts[language],
            }
            for language in ("ko", "en")
        },
        "train_held_out_group_overlap": overlap_count,
        "claim_boundary": (
            "This verifies deterministic split mechanics only. The kit taxonomy is not crosswalked "
            "to EIDOS M2 or the pinned ULM registry. It is not human-gold, mapping-quality, "
            "representativeness, Korean-service-coverage, or product-value evidence."
        ),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--kit-root", type=Path, default=DEFAULT_KIT_ROOT)
    arguments = parser.parse_args()
    try:
        report = build_audit_report(arguments.kit_root)
        output_path = DEFAULT_OUTPUT.absolute()
        if output_path.resolve(strict=False) != output_path:
            raise SplitAuditError("AUDIT_OUTPUT_PATH_UNSAFE")
        if REPOSITORY_ROOT not in output_path.parents:
            raise SplitAuditError("AUDIT_OUTPUT_OUTSIDE_REPOSITORY")
        if output_path.exists() and output_path.is_symlink():
            raise SplitAuditError("AUDIT_OUTPUT_PATH_UNSAFE")
        output_path.parent.mkdir(parents=True, exist_ok=True)
        serialized = json.dumps(report, indent=2, sort_keys=True, ensure_ascii=False) + "\n"
        output_path.write_text(serialized, encoding="utf-8")
    except (OSError, SplitAuditError, ValueError) as error:
        code = str(error) if isinstance(error, SplitAuditError) else "AUDIT_FAILED"
        print(code, file=sys.stderr)
        return 1
    print(f"SPLIT_AUDIT_WRITTEN {output_path.relative_to(REPOSITORY_ROOT)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
