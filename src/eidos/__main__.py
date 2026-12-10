"""Run the M1 pipeline against explicit input files."""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import sys

from sqlalchemy import create_engine

from eidos.pipeline import run_pipeline, serialize_result
from eidos.storage import PostgresRepository


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tenant-id", required=True, help="trusted tenant selected by the caller")
    parser.add_argument(
        "--input", action="append", required=True, help="input JSON file; repeat for a batch"
    )
    args = parser.parse_args(argv)

    database_url = os.environ.get("EIDOS_DATABASE_URL")
    if not database_url:
        parser.error("EIDOS_DATABASE_URL must be set in the environment.")
    try:
        payloads = [Path(path).read_bytes() for path in args.input]
    except OSError:
        parser.error("could not read an input file")

    engine = None
    try:
        engine = create_engine(database_url, pool_pre_ping=True)
        result = run_pipeline(
            payloads,
            tenant_id=args.tenant_id,
            repository=PostgresRepository(engine),
        )
        print(json.dumps(serialize_result(result), ensure_ascii=False, sort_keys=True))
        return 0
    except Exception as exc:
        print(f"EIDOS pipeline failed ({type(exc).__name__}).", file=sys.stderr)
        return 1
    finally:
        if engine is not None:
            engine.dispose()


if __name__ == "__main__":
    raise SystemExit(main())
