"""Generate the v0.6 M5 local preview from one checked-in synthetic fixture."""

from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import sys
from typing import Any

from eidos.dataset.sources import SourceMessage, SourceRecord
from eidos.retrieval.v06_corpus import map_synthetic_source_record
from eidos.retrieval.v06_corpus_manifest import build_synthetic_corpus_manifest
from eidos.retrieval.v06_exact_term_response import adapt_exact_term_lookup
from eidos.retrieval.v06_index_lineage import IndexLineageSpec, build_index_lineage_manifest
from eidos.retrieval.v06_synthetic_index import build_synthetic_index


ROOT = Path(__file__).resolve().parents[2]
SOURCE_PATH = ROOT / "evals/fixtures/m4-synthetic-journey-v1.json"
OUTPUT_PATH = ROOT / "prototypes/v06/preview-data.js"
INDEX_CONFIG = json.dumps(
    {"posting": "exact supplied source span", "normalization": "none"},
    sort_keys=True,
    separators=(",", ":"),
).encode("utf-8")


def _build_preview_context() -> tuple[bytes, str, Any, Any]:
    source_bytes = SOURCE_PATH.read_bytes()
    source_payload = json.loads(source_bytes)
    if (
        not isinstance(source_payload, dict)
        or source_payload.get("fixture_status") != "synthetic_only"
        or not isinstance(source_payload.get("fixture_id"), str)
        or not isinstance(source_payload.get("message"), dict)
    ):
        raise ValueError("CHECKED_IN_SYNTHETIC_FIXTURE_REQUIRED")
    message_payload = source_payload["message"]
    if (
        message_payload.get("role") != "user"
        or not isinstance(message_payload.get("id"), str)
        or not isinstance(message_payload.get("content_part_id"), str)
        or not isinstance(message_payload.get("text"), str)
        or "source_time" in message_payload
    ):
        raise ValueError("SYNTHETIC_FIXTURE_SOURCE_SHAPE_INVALID")

    fixture_id = source_payload["fixture_id"]
    source_record = SourceRecord(
        source_record_id=fixture_id,
        conversation_group_id=fixture_id,
        messages=(SourceMessage(
            message_id=message_payload["id"],
            content_part_id=message_payload["content_part_id"],
            message_ordinal=0,
            role=message_payload["role"],
            locale=None,
            source_time=None,
            text=message_payload["text"],
        ),),
    )
    records = map_synthetic_source_record(source_record)
    corpus_manifest = build_synthetic_corpus_manifest(records)
    config_sha256 = hashlib.sha256(INDEX_CONFIG).hexdigest()
    lineage = build_index_lineage_manifest(
        records,
        IndexLineageSpec(
            source_release_ref_id=fixture_id,
            corpus_manifest_sha256=corpus_manifest.sha256,
            index_ref_id="v06-m5-preview-index",
            index_config_ref_id="exact-source-span-no-normalization-v1",
            index_config_sha256=config_sha256,
            locale_filter=None,
            filter_ref_ids=(),
        ),
    )
    index = build_synthetic_index(records, corpus_manifest, lineage)
    return source_bytes, fixture_id, records, index


def _source_origin(source_bytes: bytes, fixture_id: str, records: Any) -> dict[str, Any]:
    return {
        "path": "evals/fixtures/m4-synthetic-journey-v1.json",
        "fixture_id": fixture_id,
        "fixture_sha256": hashlib.sha256(source_bytes).hexdigest(),
        "fixture_status": "synthetic_only",
        "locator_expectations": {
            "corpus_record_id": records[0].corpus_record_id,
            "source_record_id": records[0].source_locator.source_record_id,
            "conversation_group_id": records[0].source_locator.conversation_group_id,
            "message_id": records[0].source_locator.message_id,
            "content_part_id": records[0].source_locator.content_part_id,
            "message_ordinal": records[0].source_locator.message_ordinal,
        },
        "source_time_status": "unknown",
        "locator_derivation": "fixture_id_used_for_source_and_single_conversation_group",
        "provenance_status": "NOT_INDEPENDENTLY_VERIFIED",
    }


def _index_origin(index: Any) -> dict[str, Any]:
    return {
        "index_identity_id": index.index_identity_id,
        "source_release_ref_id": index.source_release_ref_id,
        "index_ref_id": index.index_ref_id,
        "index_config_ref_id": index.index_config_ref_id,
        "index_config_sha256": index.index_config_sha256,
        "corpus_manifest_sha256": index.corpus_manifest_sha256,
        "lineage_manifest_sha256": index.lineage_manifest_sha256,
        "manifest_sha256": index.manifest_sha256,
        "preparation_status": index.preparation_status,
        "runnable": index.runnable,
        "provenance_status": "NOT_INDEPENDENTLY_VERIFIED",
    }


def build_preview_data() -> dict[str, Any]:
    """Build the checked-in static hit/miss preview from one synthetic source."""
    source_bytes, fixture_id, records, index = _build_preview_context()
    exact_term = records[0].text[
        records[0].source_span.start_offset:records[0].source_span.end_offset
    ]
    hit_lookup = _lookup_result(index, exact_term)
    miss_lookup = _lookup_result(index, "synthetic phrase with no posting")
    hit_envelope = adapt_exact_term_lookup(exact_term, hit_lookup, records)
    miss_envelope = adapt_exact_term_lookup("synthetic phrase with no posting", miss_lookup, records)

    return {
        "schema_version": "eidos.v06.m5-preview-data.v1",
        "preview_only": True,
        "not_evaluation_data": True,
        "source_origin": _source_origin(source_bytes, fixture_id, records),
        "index_origin": _index_origin(index),
        "exact_phrase": exact_term,
        "candidate_envelope": hit_envelope,
        "miss_envelope": miss_envelope,
    }


def build_lookup_preview_data(query: str) -> dict[str, Any]:
    """Run one exact query through the local checked-in synthetic M4 index."""
    if not isinstance(query, str):
        raise TypeError("PREVIEW_QUERY_MUST_BE_STRING")
    source_bytes, fixture_id, records, index = _build_preview_context()
    lookup = _lookup_result(index, query)
    envelope = adapt_exact_term_lookup(query, lookup, records)
    return {
        "schema_version": "eidos.v06.m5-local-lookup-response.v1",
        "preview_only": True,
        "not_evaluation_data": True,
        "source_origin": _source_origin(source_bytes, fixture_id, records),
        "index_origin": _index_origin(index),
        "candidate_envelope": envelope,
    }


def _lookup_result(index: Any, exact_term: str) -> dict[str, Any]:
    posting = next((posting for posting in index.postings if posting.term == exact_term), None)
    matches = []
    if posting is not None:
        for source in posting.sources:
            matches.append({
                "corpus_record_id": source.corpus_record_id,
                "source_record_id": source.source_record_id,
                "conversation_group_id": source.conversation_group_id,
                "message_id": source.message_id,
                "content_part_id": source.content_part_id,
                "role": source.role,
                "message_ordinal": source.message_ordinal,
                "start_offset": source.start_offset,
                "end_offset": source.end_offset,
                "source_text_sha256": source.source_text_sha256,
                "span_sha256": source.span_sha256,
                "source_time": source.source_time,
                "source_time_status": source.source_time_status,
            })
    return {
        "lookup_status": "EXACT_HIT" if matches else "ABSTAIN",
        "abstention_reason": None if matches else "NO_EXACT_HIT",
        "index_identity_id": index.index_identity_id,
        "index_preparation_status": index.preparation_status,
        "lookup_scope": "LOCAL_SYNTHETIC_BASELINE",
        "evaluation_status": "NOT_EVALUATED",
        "source_release_ref_id": index.source_release_ref_id,
        "corpus_manifest_sha256": index.corpus_manifest_sha256,
        "lineage_manifest_sha256": index.lineage_manifest_sha256,
        "manifest_sha256": index.manifest_sha256,
        "term_sha256": hashlib.sha256(exact_term.encode("utf-8")).hexdigest(),
        "matches": matches,
    }


def render_preview_javascript(data: dict[str, Any]) -> str:
    serialized = json.dumps(data, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return (
        '"use strict";\n'
        "(function (root) {\n"
        f"  const data = {serialized};\n"
        "  root.__V06_PREVIEW_DATA__ = data;\n"
        '  if (typeof module === "object" && module.exports) module.exports = data;\n'
        '})(typeof window === "object" ? window : globalThis);\n'
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="verify the generated asset without writing")
    args = parser.parse_args(argv)
    expected = render_preview_javascript(build_preview_data())
    if args.check:
        if not OUTPUT_PATH.exists() or OUTPUT_PATH.read_text(encoding="utf-8") != expected:
            print("PREVIEW_DATA_STALE")
            return 1
        print("PREVIEW_DATA_CURRENT; fixture and index provenance remain unverified")
        return 0
    OUTPUT_PATH.write_text(expected, encoding="utf-8")
    print("PREVIEW_DATA_WRITTEN; fixture and index provenance remain unverified")
    return 0


if __name__ == "__main__":
    sys.exit(main())
