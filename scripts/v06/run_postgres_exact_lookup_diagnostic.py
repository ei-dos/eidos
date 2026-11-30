"""Run one guarded local PostgreSQL exact-term diagnostic on the M4 fixture.

The command is opt-in and writes no telemetry to storage. It expects a newly
created disposable loopback database and emits only pinned identities, per-call
timings, outcome counts, and explicit non-evaluation status.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import platform
import re
import subprocess
import sys
from time import perf_counter_ns
from typing import Any
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import psycopg

from eidos.dataset.sources import SourceMessage, SourceRecord
from eidos.retrieval.v06_candidate_telemetry import (
    CandidateTelemetryError,
    build_candidate_telemetry_event,
    validate_candidate_telemetry_event,
)
from eidos.retrieval.v06_corpus import map_synthetic_source_record
from eidos.retrieval.v06_corpus_manifest import build_synthetic_corpus_manifest
from eidos.retrieval.v06_exact_term_response import adapt_exact_term_lookup
from eidos.retrieval.v06_index_lineage import IndexLineageSpec
from eidos.retrieval.v06_run_manifest import RunManifestSpec, build_run_manifest
from eidos.storage import CanonicalStorage
from eidos.storage.migrations import apply_migrations
from eidos.ingestion.synthetic_import_coordinator import _uuid7
from scripts.v06.build_grounded_answer_preview_data import INDEX_CONFIG, SOURCE_PATH


DATABASE_URL_ENV = "V02_SYNTHETIC_DATABASE_URL"
CLUSTER_PID_ENV = "EIDOS_V06_DIAGNOSTIC_CLUSTER_PID"
EXPECTED_DATABASE_PREFIX = "eidos_v06_index_"
EXPECTED_DATABASE_SUFFIX = "_synthetic"
EXPECTED_HOST = "127.0.0.1"
EXPECTED_PORT = 55447
INDEX_REF_ID = "v06-m5-preview-index"
INDEX_CONFIG_REF_ID = "exact-source-span-no-normalization-v1"
# Reuses the already checked-in preview generator's synthetic miss control.
EXISTING_PREVIEW_MISS_TERM = "synthetic phrase with no posting"
SHA256_PATTERN = re.compile(r"[0-9a-f]{64}\Z")
INDEX_ID_PATTERN = re.compile(r"v06si_[0-9a-f]{64}\Z")
REPORT_FIELDS = frozenset({
    "schema_version", "diagnostic_scope", "formal_status", "evaluation_status",
    "m6_pinned_measurement_dependency", "answer_generation_latency_status",
    "resource_cost_status", "environment", "identities", "outcome_counts",
    "lookups", "limitations",
})
ENVIRONMENT_FIELDS = frozenset({
    "owner", "purpose", "server_address", "server_port", "database_name",
    "postgres_server_version", "cluster_postmaster_pid", "python_version",
    "psycopg_version", "repository_commit", "diagnostic_script_sha256",
    "telemetry_contract_sha256",
})
IDENTITY_FIELDS = frozenset({
    "run_identity_sha256", "corpus_manifest_sha256", "index_identity_id",
    "index_manifest_sha256", "index_config_sha256", "index_preparation_status",
    "index_runnable", "source_time_status",
})
LOOKUP_FIELDS = frozenset({
    "lookup_kind", "retrieval_outcome", "abstention_reason",
    "measured_lookup_elapsed_ns", "duration_origin", "telemetry_duration_ms",
    "telemetry_duration_status", "telemetry_sha256",
})


class DiagnosticError(ValueError):
    """Content-free local diagnostic error."""

    def __init__(self, code: str) -> None:
        self.code = code
        super().__init__(code)


def validate_disposable_database_url(database_url: str) -> tuple[str, int, str]:
    """Validate target before any migration or DB connection is attempted."""
    if not isinstance(database_url, str):
        raise DiagnosticError("SYNTHETIC_DATABASE_URL_REQUIRED")
    parsed = urlsplit(database_url)
    database_name = parsed.path.rsplit("/", 1)[-1]
    if (
        parsed.scheme not in {"postgres", "postgresql"}
        or parsed.query
        or parsed.fragment
        or "?" in database_url
        or "#" in database_url
        or parsed.hostname != EXPECTED_HOST
        or parsed.port != EXPECTED_PORT
        or parsed.username != "eidos_test"
        or parsed.password is not None
        or not database_name.startswith(EXPECTED_DATABASE_PREFIX)
        or not database_name.endswith(EXPECTED_DATABASE_SUFFIX)
    ):
        raise DiagnosticError("V06_DIAGNOSTIC_DATABASE_TARGET_NOT_ALLOWED")
    return parsed.hostname, parsed.port, database_name


def run_diagnostic(database_url: str, cluster_postmaster_pid: int) -> dict[str, Any]:
    """Persist only the checked-in synthetic index, time two DB calls, then clean it."""
    host, port, database_name = validate_disposable_database_url(database_url)
    if not isinstance(cluster_postmaster_pid, int) or isinstance(cluster_postmaster_pid, bool) or cluster_postmaster_pid < 2:
        raise DiagnosticError("CLUSTER_POSTMASTER_PID_INVALID")

    fixture_bytes = SOURCE_PATH.read_bytes()
    fixture = json.loads(fixture_bytes)
    if (
        not isinstance(fixture, dict)
        or fixture.get("fixture_status") != "synthetic_only"
        or not isinstance(fixture.get("fixture_id"), str)
        or not isinstance(fixture.get("message"), dict)
    ):
        raise DiagnosticError("CHECKED_IN_SYNTHETIC_FIXTURE_REQUIRED")
    message = fixture["message"]
    if (
        message.get("role") != "user"
        or not isinstance(message.get("id"), str)
        or not isinstance(message.get("content_part_id"), str)
        or not isinstance(message.get("text"), str)
        or "source_time" in message
    ):
        raise DiagnosticError("SYNTHETIC_FIXTURE_SHAPE_INVALID")

    fixture_id = fixture["fixture_id"]
    source_record = SourceRecord(
        source_record_id=fixture_id,
        conversation_group_id=fixture_id,
        messages=(SourceMessage(
            message_id=message["id"],
            # Canonical storage IDs are UUIDs; this checked-in fixture's part
            # locator is a descriptive string, so assign a diagnostic-local ID.
            content_part_id=_uuid7(),
            message_ordinal=0,
            role=message["role"],
            locale=None,
            source_time=None,
            text=message["text"],
        ),),
    )
    records = map_synthetic_source_record(source_record)
    corpus_manifest = build_synthetic_corpus_manifest(records)
    index_config_sha256 = hashlib.sha256(INDEX_CONFIG).hexdigest()
    lineage_spec = IndexLineageSpec(
        source_release_ref_id=fixture_id,
        corpus_manifest_sha256=corpus_manifest.sha256,
        index_ref_id=INDEX_REF_ID,
        index_config_ref_id=INDEX_CONFIG_REF_ID,
        index_config_sha256=index_config_sha256,
        locale_filter=None,
        filter_ref_ids=(),
    )
    run_manifest = build_run_manifest(RunManifestSpec(
        config_sha256=index_config_sha256,
        source_release_ref=fixture_id,
        index_version_ref=INDEX_REF_ID,
        config_version_ref=INDEX_CONFIG_REF_ID,
        source_refs=(hashlib.sha256(fixture_bytes).hexdigest(),),
    ))
    exact_term = records[0].text[
        records[0].source_span.start_offset:records[0].source_span.end_offset
    ]

    _validate_listening_cluster_owner(port, cluster_postmaster_pid)
    apply_migrations(database_url)
    environment = _read_and_validate_database_environment(
        database_url,
        host=host,
        port=port,
        database_name=database_name,
        cluster_postmaster_pid=cluster_postmaster_pid,
    )
    storage = CanonicalStorage(database_url)
    ephemeral_tenant_id = "v06-diagnostic-" + os.urandom(16).hex()
    try:
        source_import_id = _seed_checked_in_import(database_url, ephemeral_tenant_id, records)
        store_result = storage.replace_v06_synthetic_index_snapshot(
            ephemeral_tenant_id,
            records,
            lineage_spec,
            source_import_bindings={record.corpus_record_id: source_import_id for record in records},
        )
        if (
            store_result.get("state") != "stored"
            or store_result.get("preparation_status") != "PREPARATION_ONLY"
            or store_result.get("runnable") is not False
        ):
            raise DiagnosticError("SYNTHETIC_INDEX_PREPARATION_FAILED")
        snapshot = storage.get_v06_synthetic_index_snapshot(
            ephemeral_tenant_id,
            INDEX_REF_ID,
            source_import_id=source_import_id,
        )
        if (
            not isinstance(snapshot, dict)
            or snapshot.get("preparation_status") != "PREPARATION_ONLY"
            or snapshot.get("runnable") is not False
            or snapshot.get("corpus_manifest_sha256") != corpus_manifest.sha256
            or snapshot.get("index_config_sha256") != index_config_sha256
            or not isinstance(snapshot.get("entries"), list)
            or len(snapshot["entries"]) != len(records)
            or any(not isinstance(entry, dict) for entry in snapshot["entries"])
            or {entry.get("corpus_record_id") for entry in snapshot["entries"]}
            != {record.corpus_record_id for record in records}
        ):
            raise DiagnosticError("SYNTHETIC_INDEX_SNAPSHOT_INVALID")

        calls: list[dict[str, Any]] = []
        for lookup_kind, term in (
            ("CHECKED_IN_FIXTURE_EXACT_SPAN", exact_term),
            ("EXISTING_PREVIEW_NO_POSTING_CONTROL", EXISTING_PREVIEW_MISS_TERM),
        ):
            started_ns = perf_counter_ns()
            lookup_result = storage.lookup_v06_synthetic_index_exact_term(
                ephemeral_tenant_id,
                INDEX_REF_ID,
                term,
                source_import_id=source_import_id,
            )
            elapsed_ns = perf_counter_ns() - started_ns
            envelope = adapt_exact_term_lookup(term, lookup_result, records)
            telemetry_event = build_candidate_telemetry_event({
                "adapter_envelope": envelope,
                "run_identity_sha256": run_manifest.run_identity_sha256,
                "corpus_manifest_sha256": snapshot["corpus_manifest_sha256"],
                "index_identity_id": snapshot["index_identity_id"],
                "index_manifest_sha256": snapshot["manifest_sha256"],
                "index_config_sha256": snapshot["index_config_sha256"],
                "retrieval_duration_ms": elapsed_ns // 1_000_000,
            })
            calls.append({
                "lookup_kind": lookup_kind,
                "retrieval_outcome": telemetry_event["retrieval_outcome"],
                "abstention_reason": telemetry_event["abstention_reason"],
                "measured_lookup_elapsed_ns": elapsed_ns,
                "duration_origin": "MEASURED_AROUND_CANONICAL_STORAGE_LOOKUP_CALL",
                "telemetry_duration_ms": telemetry_event["retrieval_duration_ms"],
                "telemetry_duration_status": telemetry_event["retrieval_duration_status"],
                "telemetry_sha256": telemetry_event["telemetry_sha256"],
            })
            calls[-1]["telemetry_event"] = telemetry_event

        report = {
            "schema_version": "eidos.v06.local-postgres-lookup-diagnostic.v1",
            "diagnostic_scope": "LOCAL_ENGINEERING_DIAGNOSTIC_ONLY",
            "formal_status": "PREPARATION_ONLY",
            "evaluation_status": "NOT_EVALUATED",
            "m6_pinned_measurement_dependency": "UNVERIFIED",
            "answer_generation_latency_status": "NOT_MEASURED",
            "resource_cost_status": "NOT_MEASURED",
            "environment": {
                "owner": "CTO02",
                "purpose": "one checked-in synthetic exact hit and the existing no-posting control",
                "server_address": environment["server_address"],
                "server_port": environment["server_port"],
                "database_name": environment["database_name"],
                "postgres_server_version": environment["postgres_server_version"],
                "cluster_postmaster_pid": cluster_postmaster_pid,
                "python_version": platform.python_version(),
                "psycopg_version": psycopg.__version__,
                "repository_commit": _repository_commit(),
                "diagnostic_script_sha256": _file_sha256(Path(__file__)),
                "telemetry_contract_sha256": _file_sha256(
                    ROOT / "src/eidos/retrieval/v06_candidate_telemetry.py"
                ),
            },
            "identities": {
                "run_identity_sha256": run_manifest.run_identity_sha256,
                "corpus_manifest_sha256": snapshot["corpus_manifest_sha256"],
                "index_identity_id": snapshot["index_identity_id"],
                "index_manifest_sha256": snapshot["manifest_sha256"],
                "index_config_sha256": snapshot["index_config_sha256"],
                "index_preparation_status": snapshot["preparation_status"],
                "index_runnable": snapshot["runnable"],
                "source_time_status": "unknown",
            },
            "outcome_counts": {
                "lookup_calls": len(calls),
                "hits": sum(call["retrieval_outcome"] == "HIT" for call in calls),
                "abstentions": sum(call["retrieval_outcome"] == "ABSTENTION" for call in calls),
            },
            "lookups": calls,
            "limitations": [
                "one checked-in synthetic fixture and one existing synthetic no-posting control only",
                "per-call wall-clock duration covers the CanonicalStorage lookup method call, including local connection and result handling",
                "telemetry duration is caller supplied to the content-free schema; the report separately labels the measured local call duration",
                "no percentile, product performance, semantic quality, or M6 evaluation claim",
                "telemetry is returned in memory and is not persisted",
            ],
        }
        validate_diagnostic_report(report)
        return report
    finally:
        _delete_ephemeral_tenant(database_url, ephemeral_tenant_id)


def validate_diagnostic_report(report: dict[str, Any]) -> None:
    """Reject report fields outside the content-free output contract."""
    if not isinstance(report, dict) or set(report) != REPORT_FIELDS:
        raise DiagnosticError("DIAGNOSTIC_REPORT_FIELDS_INVALID")
    if (
        report.get("schema_version") != "eidos.v06.local-postgres-lookup-diagnostic.v1"
        or report.get("diagnostic_scope") != "LOCAL_ENGINEERING_DIAGNOSTIC_ONLY"
        or report.get("formal_status") != "PREPARATION_ONLY"
        or report.get("evaluation_status") != "NOT_EVALUATED"
        or report.get("m6_pinned_measurement_dependency") != "UNVERIFIED"
        or report.get("answer_generation_latency_status") != "NOT_MEASURED"
        or report.get("resource_cost_status") != "NOT_MEASURED"
    ):
        raise DiagnosticError("DIAGNOSTIC_REPORT_STATUS_INVALID")
    environment = report["environment"]
    if not isinstance(environment, dict) or set(environment) != ENVIRONMENT_FIELDS:
        raise DiagnosticError("DIAGNOSTIC_ENVIRONMENT_FIELDS_INVALID")
    if (
        environment.get("owner") != "CTO02"
        or environment.get("server_address") != EXPECTED_HOST
        or environment.get("server_port") != EXPECTED_PORT
        or not str(environment.get("database_name", "")).startswith(EXPECTED_DATABASE_PREFIX)
        or not str(environment.get("database_name", "")).endswith(EXPECTED_DATABASE_SUFFIX)
    ):
        raise DiagnosticError("DIAGNOSTIC_ENVIRONMENT_INVALID")
    identities = report["identities"]
    if not isinstance(identities, dict) or set(identities) != IDENTITY_FIELDS:
        raise DiagnosticError("DIAGNOSTIC_IDENTITY_FIELDS_INVALID")
    for field in (
        "run_identity_sha256", "corpus_manifest_sha256", "index_manifest_sha256",
        "index_config_sha256",
    ):
        if not isinstance(identities[field], str) or not SHA256_PATTERN.fullmatch(identities[field]):
            raise DiagnosticError("DIAGNOSTIC_IDENTITY_INVALID")
    if (
        not isinstance(identities["index_identity_id"], str)
        or not INDEX_ID_PATTERN.fullmatch(identities["index_identity_id"])
        or identities["index_preparation_status"] != "PREPARATION_ONLY"
        or identities["index_runnable"] is not False
        or identities["source_time_status"] != "unknown"
    ):
        raise DiagnosticError("DIAGNOSTIC_IDENTITY_INVALID")
    counts = report["outcome_counts"]
    if (
        not isinstance(counts, dict)
        or set(counts) != {"lookup_calls", "hits", "abstentions"}
        or counts != {"lookup_calls": 2, "hits": 1, "abstentions": 1}
    ):
        raise DiagnosticError("DIAGNOSTIC_OUTCOME_COUNTS_INVALID")
    lookups = report["lookups"]
    if not isinstance(lookups, list) or len(lookups) != 2:
        raise DiagnosticError("DIAGNOSTIC_LOOKUPS_INVALID")
    for lookup in lookups:
        if not isinstance(lookup, dict) or set(lookup) != LOOKUP_FIELDS | {"telemetry_event"}:
            raise DiagnosticError("DIAGNOSTIC_LOOKUP_FIELDS_INVALID")
        if (
            not isinstance(lookup["measured_lookup_elapsed_ns"], int)
            or isinstance(lookup["measured_lookup_elapsed_ns"], bool)
            or lookup["measured_lookup_elapsed_ns"] < 0
            or lookup["duration_origin"] != "MEASURED_AROUND_CANONICAL_STORAGE_LOOKUP_CALL"
            or lookup["telemetry_duration_status"] != "CALLER_SUPPLIED_NOT_INDEPENDENTLY_VERIFIED"
            or not isinstance(lookup["telemetry_duration_ms"], int)
            or isinstance(lookup["telemetry_duration_ms"], bool)
            or lookup["telemetry_duration_ms"] < 0
            or not isinstance(lookup["telemetry_sha256"], str)
            or not SHA256_PATTERN.fullmatch(lookup["telemetry_sha256"])
        ):
            raise DiagnosticError("DIAGNOSTIC_LOOKUP_VALUE_INVALID")
        event = lookup["telemetry_event"]
        validate_candidate_telemetry_event(event)
        if (
            event["telemetry_sha256"] != lookup["telemetry_sha256"]
            or event["retrieval_duration_ms"] != lookup["telemetry_duration_ms"]
            or event["retrieval_outcome"] != lookup["retrieval_outcome"]
            or event["abstention_reason"] != lookup["abstention_reason"]
            or event["evaluation_status"] != "NOT_EVALUATED"
        ):
            raise DiagnosticError("DIAGNOSTIC_TELEMETRY_LINK_INVALID")
    if not isinstance(report["limitations"], list) or not all(
        isinstance(item, str) for item in report["limitations"]
    ):
        raise DiagnosticError("DIAGNOSTIC_LIMITATIONS_INVALID")


def _read_and_validate_database_environment(
    database_url: str,
    *,
    host: str,
    port: int,
    database_name: str,
    cluster_postmaster_pid: int,
) -> dict[str, Any]:
    with psycopg.connect(database_url) as connection:
        server_name, address, actual_port, version = connection.execute(
            "SELECT current_database(), host(inet_server_addr()), inet_server_port(), current_setting('server_version')"
        ).fetchone()
    if (
        server_name != database_name
        or address != host
        or actual_port != port
        or actual_port != EXPECTED_PORT
        or cluster_postmaster_pid < 2
    ):
        raise DiagnosticError("V06_DIAGNOSTIC_CONNECTED_TARGET_MISMATCH")
    return {
        "database_name": server_name,
        "server_address": address,
        "server_port": actual_port,
        "postgres_server_version": version,
    }


def _validate_listening_cluster_owner(port: int, expected_pid: int) -> None:
    """Require the named local PostgreSQL postmaster to own the target listener."""
    try:
        result = subprocess.run(
            ["lsof", "-nP", f"-iTCP:{port}", "-sTCP:LISTEN", "-t"],
            check=True,
            capture_output=True,
            text=True,
            timeout=3,
        )
    except (OSError, subprocess.SubprocessError):
        raise DiagnosticError("DISPOSABLE_CLUSTER_OWNER_UNVERIFIED") from None
    listener_pids = {
        line.strip() for line in result.stdout.splitlines() if line.strip().isdigit()
    }
    if listener_pids != {str(expected_pid)}:
        raise DiagnosticError("DISPOSABLE_CLUSTER_OWNER_MISMATCH")


def _delete_ephemeral_tenant(database_url: str, tenant_id: str) -> None:
    with psycopg.connect(database_url) as connection:
        with connection.transaction():
            connection.execute("SELECT set_config('eidos.tenant_id', %s, true)", (tenant_id,))
            connection.execute("DELETE FROM message_source_time_sidecars WHERE user_id = %s", (tenant_id,))
            connection.execute("DELETE FROM message_content_parts WHERE user_id = %s", (tenant_id,))
            connection.execute("DELETE FROM messages WHERE user_id = %s", (tenant_id,))
            connection.execute("DELETE FROM source_imports WHERE user_id = %s", (tenant_id,))
            connection.execute(
                "DELETE FROM tenant_lifecycle_controls WHERE user_id = %s",
                (tenant_id,),
            )


def _seed_checked_in_import(database_url: str, tenant_id: str, records: tuple[Any, ...]) -> str:
    """Persist canonical rows for the checked-in synthetic fixture only."""
    source_import_id = _uuid7()
    consent_record_id = _uuid7()
    with psycopg.connect(database_url) as connection:
        with connection.transaction():
            connection.execute("SELECT set_config('eidos.tenant_id', %s, true)", (tenant_id,))
            connection.execute(
                "INSERT INTO tenant_lifecycle_controls (user_id) VALUES (%s) ON CONFLICT DO NOTHING",
                (tenant_id,),
            )
            connection.execute(
                """INSERT INTO source_imports (
                     user_id, source_import_id, source_type, source_content_hash,
                     consent_record_id, consent_version, consent_scope_ids, consent_status,
                     status, observed_at, recorded_at, source_locator, parser_name,
                     parser_version, failure_code, failure_code_present, schema_version
                   ) VALUES (%s,%s,'synthetic_test',%s,%s,'test-v1','[]'::jsonb,'verified',
                             'completed','2026-01-01T00:00:00Z','2026-01-01T00:00:00Z',
                             'checked-in-synthetic-fixture','synthetic-test','1',NULL,true,'1')""",
                (tenant_id, source_import_id, "sha256:raw-v1:" + "a" * 64, consent_record_id),
            )
            for record in records:
                locator = record.source_locator
                message_id = _uuid7()
                connection.execute(
                    """INSERT INTO messages (
                         user_id, message_id, source_import_id, conversation_id,
                         source_message_id, source_record_index, locator_parser_version,
                         role, original_role, sequence, event_time, observed_at, recorded_at,
                         parser_version, content_digest, provenance, schema_version
                       ) VALUES (%s,%s,%s,%s,%s,%s,'synthetic-v1',%s,%s,%s,NULL,
                                 '2026-01-01T00:00:00Z','2026-01-01T00:00:00Z',
                                 'synthetic-v1',%s,'{}'::jsonb,'1')""",
                    (tenant_id, message_id, source_import_id, locator.conversation_group_id,
                     locator.message_id, locator.message_ordinal, locator.role, locator.role,
                     locator.message_ordinal,
                     "sha256:jcs-rfc8785-message-v1:" + hashlib.sha256(record.text.encode()).hexdigest()),
                )
                connection.execute(
                    """INSERT INTO message_content_parts
                       (user_id, message_id, content_part_id, ordinal, part_type, payload)
                       VALUES (%s,%s,%s,0,'text',%s::jsonb)""",
                    (tenant_id, message_id, locator.content_part_id, json.dumps({
                        "content_part_id": locator.content_part_id, "type": "text", "text": record.text,
                    })),
                )
    return source_import_id


def _repository_commit() -> str:
    try:
        return subprocess.run(
            ["git", "rev-parse", "HEAD"],
            cwd=ROOT,
            check=True,
            capture_output=True,
            text=True,
            timeout=3,
        ).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        raise DiagnosticError("REPOSITORY_COMMIT_UNAVAILABLE") from None


def _file_sha256(path: Path) -> str:
    try:
        return hashlib.sha256(path.read_bytes()).hexdigest()
    except OSError:
        raise DiagnosticError("DIAGNOSTIC_FILE_HASH_UNAVAILABLE") from None


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cluster-postmaster-pid", type=int, required=True)
    arguments = parser.parse_args(argv)
    database_url = os.environ.get(DATABASE_URL_ENV)
    try:
        report = run_diagnostic(database_url, arguments.cluster_postmaster_pid)
    except CandidateTelemetryError as error:
        print(json.dumps({"status": "DIAGNOSTIC_FAILED", "error_code": error.code}), file=sys.stderr)
        return 1
    except DiagnosticError as error:
        print(json.dumps({"status": "DIAGNOSTIC_FAILED", "error_code": error.code}), file=sys.stderr)
        return 1
    except Exception:
        print("DIAGNOSTIC_FAILED; details suppressed", file=sys.stderr)
        return 1
    print(json.dumps(report, ensure_ascii=True, sort_keys=True, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
