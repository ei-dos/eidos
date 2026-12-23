"""Load the approved synthetic meaning map into the guarded local test database."""

from __future__ import annotations

import argparse
from hashlib import sha256
import json
import os
from pathlib import Path
from time import monotonic

from sqlalchemy import create_engine, text

from db_guard import read_env_file, validate_config
from eidos.hlm.embedding import DIMENSIONS, MODEL_REVISION, LocalQwenEmbedding
from eidos.pdm.meaning_catalog import load_approved_catalog
from eidos.storage.meaning_vectors import sync_approved_meaning_vectors


ROOT = Path(__file__).resolve().parents[2]


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--limit", type=int, default=10_800)
    args = parser.parse_args()
    if not 1 <= args.limit <= 10_800:
        parser.error("limit must be between 1 and 10800")
    values = read_env_file(ROOT / ".env")
    validate_config(values)
    snapshot = os.environ.get("EIDOS_QWEN_SNAPSHOT")
    if not snapshot:
        parser.error("EIDOS_QWEN_SNAPSHOT must name the pinned local model directory")
    model = LocalQwenEmbedding(Path(snapshot).resolve())
    catalog = load_approved_catalog(ROOT / "docs/ontology/base-meanings")
    selected = catalog.meanings[:args.limit]
    engine = create_engine(values["EIDOS_DATABASE_URL"], pool_pre_ping=True)
    started = monotonic()
    try:
        for offset in range(0, len(selected), 128):
            batch = selected[offset:offset + 128]
            result = sync_approved_meaning_vectors(
                engine, catalog, model,
                meaning_ids=tuple(meaning.production_id for meaning in batch),
            )
            print(f"approved_rows={offset + len(batch)} written={result.written_count} "
                  f"reused={result.reused_count} elapsed_s={monotonic() - started:.1f}", flush=True)

        with engine.connect() as connection:
            rows = connection.execute(text(
                "SELECT meaning_id,definition_sha256,vector_dims(embedding) AS dimensions,"
                "vector_norm(embedding) AS norm FROM eidos_meaning_vectors "
                "WHERE map_version=:map AND model_revision=:model"
            ), {"map": catalog.map_version, "model": MODEL_REVISION}).mappings().all()
        expected = {meaning.production_id: meaning.definition_sha256 for meaning in selected}
        actual = {row["meaning_id"]: row["definition_sha256"] for row in rows}
        if (len(rows) != len(actual) or actual != expected
                or any(row["dimensions"] != DIMENSIONS or abs(row["norm"] - 1.0) > 1e-4
                       for row in rows)):
            raise RuntimeError("approved vector row identity, count, dimension, or norm differs")
        digest = sha256(json.dumps(sorted(actual.items()), separators=(",", ":")).encode()).hexdigest()
        replay = sync_approved_meaning_vectors(
            engine, catalog, model, meaning_ids=tuple(expected),
        )
        if replay.written_count != 0 or replay.reused_count != len(expected):
            raise RuntimeError("approved vector replay recomputed unchanged definitions")
        print(f"verified_rows={len(rows)} identity_sha256={digest} replay_reused={replay.reused_count} "
              f"elapsed_s={monotonic() - started:.1f}", flush=True)
    finally:
        engine.dispose()


if __name__ == "__main__":
    main()
