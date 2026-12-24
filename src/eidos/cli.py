"""EIDOS command-line adapter; uses the same application services as the API."""

from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import date
from pathlib import Path

from sqlalchemy import create_engine

from eidos import application
from eidos.application.runtime_config import load_projection_runtime
from eidos.moonphase import utc_bounds_for_local_dates
from eidos.application.diagnostics.projection import project_stored_request
from eidos.application.diagnostics.fixture_import import import_fixture_documents
from eidos.cli_output import (
    serialize_request_result,
    serialize_request_summary,
    serialize_result,
    serialize_snapshot,
    serialize_stored_projection,
)
from eidos.storage import PostgresRepository


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--action", choices=("run", "prepare", "process", "native-import", "cancel", "delete", "item-delete", "source-delete", "read", "project-native", "project", "snapshot-read"),
                        required=True, help="native import/projection or explicit historical diagnostic action")
    parser.add_argument("--tenant-id", required=True, help="trusted tenant selected by the caller")
    parser.add_argument(
        "--input", action="append", default=[], help="input JSON file; repeat for a batch"
    )
    parser.add_argument("--input-label", action="append", help="explicit source filename per native input; defaults to private numbered labels")
    parser.add_argument("--request-id", help="stable tenant-scoped lifecycle request identifier")
    parser.add_argument("--export-namespace", help="stable namespace for native source identities")
    parser.add_argument("--import-intent", action="append", help="approved intent, once per input (defaults to development)")
    parser.add_argument("--source-id", help="source identity for source-delete")
    parser.add_argument("--source-revision", help="source revision for source-delete")
    parser.add_argument("--item-order", type=int, help="request item order for evidence read")
    parser.add_argument("--start-date", type=date.fromisoformat, help="inclusive local start date for projection")
    parser.add_argument("--end-date", type=date.fromisoformat, help="inclusive local end date for projection")
    parser.add_argument("--timezone", help="IANA timezone for projection date bounds")
    parser.add_argument("--conversation-choice", type=int, help="current visible native conversation choice")
    parser.add_argument("--selection-generation", type=int, help="current native selection generation")
    parser.add_argument("--stored-snapshot-id", help="stored Moonphase snapshot identifier")
    return parser


def execute_action(args, payloads, repository, parser, *, engine=None):
    intents = args.import_intent or ["development"] * len(payloads)
    if args.action == "native-import":
        if not args.request_id or not args.export_namespace or not payloads:
            parser.error("native-import requires --request-id, --export-namespace, and at least one --input")
        if args.import_intent and len(args.import_intent) > 1:
            parser.error("native-import accepts exactly one --import-intent")
        labels = args.input_label or [f"cli-input-{index:04d}" for index in range(len(payloads))]
        if (len(labels) != len(payloads) or len(set(labels)) != len(labels)
                or any(not label or "/" in label or "\\" in label or label in {".", ".."} for label in labels)):
            parser.error("native input labels must be distinct filenames, one per input")
        result = application.import_native_exports(
            list(zip(labels, payloads, strict=True)),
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
    elif args.action == "project-native":
        if (args.conversation_choice is None or args.selection_generation is None
                or args.start_date is None or args.end_date is None or not args.timezone):
            parser.error("project-native requires --conversation-choice, --selection-generation, dates and --timezone")
        embedding, rights_manifest = load_projection_runtime()
        if engine is None or embedding is None or rights_manifest is None:
            raise RuntimeError("approved native projection is not configured")
        start_utc, end_utc = utc_bounds_for_local_dates(args.start_date, args.end_date, args.timezone)
        result = application.project_selected_native(
            repository, tenant_id=args.tenant_id,
            conversation_choice=args.conversation_choice, selection_generation=args.selection_generation,
            start_utc=start_utc, end_utc=end_utc, timezone_name=args.timezone,
            embedding=embedding, meaning_vector_engine=engine, rights_manifest_bytes=rights_manifest,
        )
        output = {"stored_snapshot_id": result.stored_snapshot_id, "replayed": result.replayed,
                  **serialize_snapshot(result.snapshot)}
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
        result = import_fixture_documents(payloads, tenant_id=args.tenant_id, repository=repository, import_intents=intents)
        output = serialize_result(result)
    return output


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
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
        output = execute_action(args, payloads, repository, parser, engine=engine)
        print(json.dumps(output, ensure_ascii=False, sort_keys=True))
        return 0
    except Exception as exc:
        print(f"EIDOS pipeline failed ({type(exc).__name__}).", file=sys.stderr)
        return 1
    finally:
        if engine is not None:
            engine.dispose()
