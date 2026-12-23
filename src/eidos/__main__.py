"""Run the M1 pipeline against explicit input files."""

from __future__ import annotations

import argparse
from datetime import date
import json
import os
from pathlib import Path
import sys

from sqlalchemy import create_engine

from eidos import application
from eidos.pipeline import (
    project_stored_request,
    run_pipeline,
    serialize_request_result,
    serialize_request_summary,
    serialize_result,
    serialize_snapshot,
    serialize_stored_projection,
)
from eidos.storage import PostgresRepository


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--action", choices=("run", "prepare", "process", "native-import", "cancel", "delete", "item-delete", "source-delete", "read", "project", "snapshot-read"),
                        default="run", help="synchronous import lifecycle action")
    parser.add_argument("--tenant-id", required=True, help="trusted tenant selected by the caller")
    parser.add_argument(
        "--input", action="append", default=[], help="input JSON file; repeat for a batch"
    )
    parser.add_argument("--request-id", help="stable tenant-scoped lifecycle request identifier")
    parser.add_argument("--export-namespace", help="stable namespace for native source identities")
    parser.add_argument("--import-intent", action="append", help="approved intent, once per input (defaults to development)")
    parser.add_argument("--source-id", help="source identity for source-delete")
    parser.add_argument("--source-revision", help="source revision for source-delete")
    parser.add_argument("--item-order", type=int, help="request item order for evidence read")
    parser.add_argument("--start-date", type=date.fromisoformat, help="inclusive local start date for projection")
    parser.add_argument("--end-date", type=date.fromisoformat, help="inclusive local end date for projection")
    parser.add_argument("--timezone", help="IANA timezone for projection date bounds")
    parser.add_argument("--stored-snapshot-id", help="stored Moonphase snapshot identifier")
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
        repository = PostgresRepository(engine)
        intents = args.import_intent or ["development"] * len(payloads)
        if args.action == "native-import":
            if not args.request_id or not args.export_namespace or not payloads:
                parser.error("native-import requires --request-id, --export-namespace, and at least one --input")
            if len(args.import_intent) > 1:
                parser.error("native-import accepts exactly one --import-intent")
            result = application.import_native_exports(
                [(f"cli-input-{index:04d}", payload)
                 for index, payload in enumerate(payloads)],
                export_namespace=args.export_namespace,
                tenant_id=args.tenant_id,
                request_id=args.request_id,
                repository=repository,
                import_intent=args.import_intent[0] if args.import_intent else "native-export",
            )
            output = {
                "request_id": result.request.request_id,
                "request_status": result.request.status,
                "replayed": result.request.replayed,
                "fingerprint": result.request.fingerprint,
                "outcomes": [{
                    "item_order": outcome.item_order,
                    "conversation_id": outcome.conversation_id,
                    "source_id": outcome.source_id,
                    "source_revision": outcome.source_revision,
                    "source_sha256": outcome.source_sha256,
                    "source_locator": outcome.source_locator,
                    "disposition": outcome.disposition,
                    "item_outcome": outcome.item_outcome,
                    "reason_code": outcome.reason_code,
                } for outcome in result.outcomes],
            }
        elif args.action in {"prepare", "process"}:
            if not args.request_id or not payloads:
                parser.error("prepare/process require --request-id and at least one --input")
            result = (repository.prepare_request(args.tenant_id, args.request_id, payloads, import_intents=intents)
                      if args.action == "prepare" else
                      repository.process_request(args.tenant_id, args.request_id, payloads, import_intents=intents))
            output = serialize_request_result(result)
        elif args.action in {"cancel", "delete"}:
            if not args.request_id:
                parser.error("cancel/delete require --request-id")
            success = (repository.cancel_request(args.tenant_id, args.request_id) if args.action == "cancel"
                       else repository.delete_request(args.tenant_id, args.request_id))
            output = {"request_id": args.request_id, "action": args.action, "succeeded": success}
        elif args.action == "item-delete":
            if not args.request_id or args.item_order is None:
                parser.error("item-delete requires --request-id and --item-order")
            try:
                success = application.delete_import_request_item(
                    repository, tenant_id=args.tenant_id,
                    request_id=args.request_id, item_order=args.item_order,
                )
            except LookupError:
                success = False
            output = {"request_id": args.request_id, "item_order": args.item_order,
                      "action": args.action, "succeeded": success}
        elif args.action == "source-delete":
            if not args.source_id or not args.source_revision:
                parser.error("source-delete requires --source-id and --source-revision")
            output = {"source_id": args.source_id, "source_revision": args.source_revision,
                      "deleted": repository.delete_source(args.tenant_id, args.source_id, args.source_revision)}
        elif args.action == "read":
            if not args.request_id:
                parser.error("read requires --request-id")
            if args.item_order is None:
                output = serialize_request_summary(repository.get_request(args.tenant_id, args.request_id))
            else:
                output = {"request_id": args.request_id, "item_order": args.item_order,
                          "evidence": repository.get_request_evidence(args.tenant_id, args.request_id, args.item_order)}
        elif args.action == "project":
            if not args.request_id or args.item_order is None:
                parser.error("project requires --request-id and --item-order")
            if args.start_date is None or args.end_date is None or not args.timezone:
                parser.error("project requires --start-date, --end-date, and --timezone")
            output = serialize_stored_projection(project_stored_request(
                repository,
                tenant_id=args.tenant_id,
                request_id=args.request_id,
                item_order=args.item_order,
                start_date=args.start_date,
                end_date=args.end_date,
                timezone_name=args.timezone,
            ))
        elif args.action == "snapshot-read":
            if not args.stored_snapshot_id or not args.request_id or args.item_order is None:
                parser.error("snapshot-read requires --stored-snapshot-id, --request-id, and --item-order")
            output = serialize_snapshot(repository.get_moonphase_snapshot(
                args.tenant_id,
                args.stored_snapshot_id,
                args.request_id,
                args.item_order,
            ))
        else:
            if not payloads:
                parser.error("run requires at least one --input")
            result = run_pipeline(payloads, tenant_id=args.tenant_id, repository=repository, import_intents=intents)
            output = serialize_result(result)
        print(json.dumps(output, ensure_ascii=False, sort_keys=True))
        return 0
    except Exception as exc:
        print(f"EIDOS pipeline failed ({type(exc).__name__}).", file=sys.stderr)
        return 1
    finally:
        if engine is not None:
            engine.dispose()


if __name__ == "__main__":
    raise SystemExit(main())
