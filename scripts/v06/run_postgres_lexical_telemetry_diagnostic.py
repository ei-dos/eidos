"""Run a content-free M7 telemetry smoke over one checked-in M4 fixture."""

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
    build_postgres_lexical_candidate_telemetry_event,
    validate_postgres_lexical_candidate_telemetry_event,
)
from eidos.retrieval.v06_corpus import map_synthetic_source_record
from eidos.retrieval.v06_corpus_manifest import build_synthetic_corpus_manifest
from eidos.retrieval.v06_index_lineage import IndexLineageSpec
from eidos.retrieval.v06_postgres_lexical_candidates import (
    retrieve_postgres_lexical_candidates,
)
from eidos.storage import CanonicalStorage
from eidos.storage.migrations import apply_migrations
from eidos.ingestion.synthetic_import_coordinator import _uuid7
from scripts.v06.build_grounded_answer_preview_data import INDEX_CONFIG


DATABASE_URL_ENV = "V02_SYNTHETIC_DATABASE_URL"
CLUSTER_PID_ENV = "EIDOS_V06_M7_CLUSTER_PID"
EXPECTED_HOST = "127.0.0.1"
EXPECTED_PORT = 55449
DATABASE_PREFIX = "eidos_v06_m7_lexical_"
DATABASE_SUFFIX = "_synthetic"
INDEX_REF_ID = "v06-m7-postgres-lexical-diagnostic"
INDEX_CONFIG_REF_ID = "exact-source-span-no-normalization-v1"
QUERY_CONFIG_REF_ID = "postgres-simple-fts-no-rank-v1"
QUERY_CASES = (
    ("m7-smoke-known-token-v1", "enjoy", "FIXED_SYNTHETIC_LEXICAL_HIT"),
    (
        "m7-smoke-no-match-control-v1",
        "synthetic phrase with no posting",
        "EXISTING_SYNTHETIC_NO_MATCH_CONTROL",
    ),
)
SOURCE_PATH = ROOT / "evals/fixtures/m4-synthetic-journey-v1.json"
SHA256_PATTERN = re.compile(r"[0-9a-f]{64}\Z")
INDEX_ID_PATTERN = re.compile(r"v06si_[0-9a-f]{64}\Z")
REPORT_FIELDS = frozenset({
    "schema_version", "diagnostic_scope", "formal_status", "evaluation_status",
    "m6_pinned_measurement_dependency", "m7_status",
    "answer_generation_latency_status", "resource_cost_status", "environment",
    "identities", "outcome_counts", "lookups", "limitations",
})
ENVIRONMENT_FIELDS = frozenset({
    "owner", "purpose", "server_address", "server_port", "database_name",
    "postgres_server_version", "cluster_postmaster_pid", "python_version",
    "psycopg_version", "repository_commit", "runner_sha256",
    "telemetry_contract_sha256", "lexical_candidate_contract_sha256",
})
IDENTITY_FIELDS = frozenset({
    "corpus_manifest_sha256", "source_time_status", "index_ref_id",
    "index_identity_id", "index_manifest_sha256", "index_config_ref_id",
    "index_config_sha256", "query_config_ref_id", "query_config_sha256",
    "query_refs", "query_sha256s", "run_identity_sha256s",
})
LOOKUP_FIELDS = frozenset({
    "query_ref_id", "query_sha256", "lookup_kind", "retrieval_outcome",
    "abstention_reason", "candidate_count", "measured_lookup_elapsed_ns",
    "duration_origin", "telemetry_duration_ms", "telemetry_duration_status",
    "telemetry_sha256", "telemetry_event",
})


class DiagnosticError(ValueError):
    """Content-free failure from the guarded local diagnostic."""

    def __init__(self, code: str) -> None:
        self.code = code
        super().__init__(code)


class _TimedStorage:
    """Delegate storage operations while timing only the lexical repository call."""

    def __init__(self, storage: CanonicalStorage) -> None:
        self._storage = storage
        self.elapsed_ns: list[int] = []

    def lookup_v06_synthetic_index_lexical(self, *args: Any, **kwargs: Any) -> dict[str, Any]:
        started_ns = perf_counter_ns()
        try:
            return self._storage.lookup_v06_synthetic_index_lexical(*args, **kwargs)
        finally:
            self.elapsed_ns.append(perf_counter_ns() - started_ns)


def validate_disposable_database_url(database_url: str) -> tuple[str, int, str]:
    """Reject all connection overrides before migrations or DB connections."""
    if not isinstance(database_url, str):
        raise DiagnosticError("SYNTHETIC_DATABASE_URL_REQUIRED")
    try:
        parsed = urlsplit(database_url)
        port = parsed.port
    except ValueError:
        raise DiagnosticError("M7_DIAGNOSTIC_DATABASE_TARGET_NOT_ALLOWED") from None
    database_name = parsed.path.rsplit("/", 1)[-1]
    if (
        parsed.scheme not in {"postgres", "postgresql"}
        or parsed.query
        or parsed.fragment
        or "?" in database_url
        or "#" in database_url
        or parsed.hostname != EXPECTED_HOST
        or port != EXPECTED_PORT
        or parsed.username != "eidos_test"
        or parsed.password is not None
        or not database_name.startswith(DATABASE_PREFIX)
        or not database_name.endswith(DATABASE_SUFFIX)
    ):
        raise DiagnosticError("M7_DIAGNOSTIC_DATABASE_TARGET_NOT_ALLOWED")
    return EXPECTED_HOST, EXPECTED_PORT, database_name


def _validate_listener_owner(port: int, expected_pid: int) -> None:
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
    pids = {line.strip() for line in result.stdout.splitlines() if line.strip().isdigit()}
    if pids != {str(expected_pid)}:
        raise DiagnosticError("DISPOSABLE_CLUSTER_OWNER_MISMATCH")


def run_diagnostic(database_url: str, cluster_postmaster_pid: int) -> dict[str, Any]:
    host, port, database_name = validate_disposable_database_url(database_url)
    if (
        not isinstance(cluster_postmaster_pid, int)
        or isinstance(cluster_postmaster_pid, bool)
        or cluster_postmaster_pid < 2
    ):
        raise DiagnosticError("CLUSTER_POSTMASTER_PID_INVALID")
    _validate_listener_owner(port, cluster_postmaster_pid)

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
        raise DiagnosticError("SYNTHETIC_FIXTURE_SOURCE_SHAPE_INVALID")

    fixture_id = fixture["fixture_id"]
    source_record = SourceRecord(
        source_record_id=fixture_id,
        conversation_group_id=fixture_id,
        messages=(SourceMessage(
            message_id=message["id"],
            # Canonical storage IDs are UUIDs; this checked-in fixture's part
            # locator is descriptive, so assign a diagnostic-local ID.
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

    apply_migrations(database_url)
    environment = _read_and_validate_database_environment(
        database_url,
        expected_host=host,
        expected_port=port,
        expected_database=database_name,
    )
    storage = CanonicalStorage(database_url)
    timed_storage = _TimedStorage(storage)
    ephemeral_tenant_id = "v06-m7-diagnostic-" + os.urandom(16).hex()
    try:
        source_import_id = _seed_checked_in_import(database_url, ephemeral_tenant_id, records)
        stored = storage.replace_v06_synthetic_index_snapshot(
            ephemeral_tenant_id,
            records,
            lineage_spec,
            source_import_bindings={record.corpus_record_id: source_import_id for record in records},
        )
        if (
            stored.get("state") != "stored"
            or stored.get("preparation_status") != "PREPARATION_ONLY"
            or stored.get("runnable") is not False
        ):
            raise DiagnosticError("SYNTHETIC_INDEX_PREPARATION_FAILED")

        lookups: list[dict[str, Any]] = []
        envelopes: list[dict[str, Any]] = []
        for query_ref_id, query, lookup_kind in QUERY_CASES:
            before = len(timed_storage.elapsed_ns)
            envelope = retrieve_postgres_lexical_candidates(
                timed_storage,
                ephemeral_tenant_id,
                INDEX_REF_ID,
                records,
                query=query,
                query_ref_id=query_ref_id,
                source_import_id=source_import_id,
            )
            if len(timed_storage.elapsed_ns) != before + 1:
                raise DiagnosticError("LEXICAL_LOOKUP_TIMING_NOT_CAPTURED")
            elapsed_ns = timed_storage.elapsed_ns[-1]
            telemetry = build_postgres_lexical_candidate_telemetry_event({
                "adapter_envelope": envelope,
                "retrieval_duration_ms": elapsed_ns // 1_000_000,
            })
            expected_outcome = "HIT" if lookup_kind == "FIXED_SYNTHETIC_LEXICAL_HIT" else "ABSTENTION"
            if telemetry["retrieval_outcome"] != expected_outcome:
                raise DiagnosticError("FIXED_SYNTHETIC_SMOKE_EXPECTATION_FAILED")
            lookups.append({
                "query_ref_id": query_ref_id,
                "query_sha256": envelope["identity"]["query_sha256"],
                "lookup_kind": lookup_kind,
                "retrieval_outcome": telemetry["retrieval_outcome"],
                "abstention_reason": telemetry["abstention_reason"],
                "candidate_count": len(envelope["candidates"]),
                "measured_lookup_elapsed_ns": elapsed_ns,
                "duration_origin": "MEASURED_AROUND_CANONICAL_STORAGE_LEXICAL_LOOKUP_CALL",
                "telemetry_duration_ms": telemetry["retrieval_duration_ms"],
                "telemetry_duration_status": telemetry["retrieval_duration_status"],
                "telemetry_sha256": telemetry["telemetry_sha256"],
                "telemetry_event": telemetry,
            })
            envelopes.append(envelope)

        first_identity = envelopes[0]["identity"]
        report = {
            "schema_version": "eidos.v06.m7.postgres-lexical-telemetry-diagnostic.v1",
            "diagnostic_scope": "LOCAL_ENGINEERING_DIAGNOSTIC_ONLY",
            "formal_status": "PREPARATION_ONLY",
            "evaluation_status": "NOT_EVALUATED",
            "m6_pinned_measurement_dependency": "UNVERIFIED",
            "m7_status": "PLAN",
            "answer_generation_latency_status": "NOT_MEASURED",
            "resource_cost_status": "NOT_MEASURED",
            "environment": {
                "owner": "CTO02",
                "purpose": "one checked-in synthetic lexical hit and one existing no-match control",
                "server_address": environment["server_address"],
                "server_port": environment["server_port"],
                "database_name": environment["database_name"],
                "postgres_server_version": environment["postgres_server_version"],
                "cluster_postmaster_pid": cluster_postmaster_pid,
                "python_version": platform.python_version(),
                "psycopg_version": psycopg.__version__,
                "repository_commit": _repository_commit(),
                "runner_sha256": _file_sha256(Path(__file__)),
                "telemetry_contract_sha256": _file_sha256(
                    ROOT / "src/eidos/retrieval/v06_candidate_telemetry.py"
                ),
                "lexical_candidate_contract_sha256": _file_sha256(
                    ROOT / "src/eidos/retrieval/v06_postgres_lexical_candidates.py"
                ),
            },
            "identities": {
                "corpus_manifest_sha256": first_identity["corpus_manifest_sha256"],
                "source_time_status": "unknown",
                "index_ref_id": first_identity["index_ref_id"],
                "index_identity_id": first_identity["index_identity_id"],
                "index_manifest_sha256": first_identity["index_manifest_sha256"],
                "index_config_ref_id": first_identity["index_config_ref_id"],
                "index_config_sha256": first_identity["index_config_sha256"],
                "query_config_ref_id": first_identity["query_config_ref_id"],
                "query_config_sha256": first_identity["query_config_sha256"],
                "query_refs": [lookup["query_ref_id"] for lookup in lookups],
                "query_sha256s": [lookup["query_sha256"] for lookup in lookups],
                "run_identity_sha256s": [
                    envelope["identity"]["run_identity_sha256"] for envelope in envelopes
                ],
            },
            "outcome_counts": {
                "lookup_calls": len(lookups),
                "hits": sum(item["retrieval_outcome"] == "HIT" for item in lookups),
                "abstentions": sum(item["retrieval_outcome"] == "ABSTENTION" for item in lookups),
            },
            "lookups": lookups,
            "limitations": [
                "one checked-in synthetic M4 source and one existing no-match control only",
                "query vectors are computed per call from supplied source-span text and are not persisted",
                "elapsed nanoseconds measure only the CanonicalStorage lexical lookup call",
                "telemetry duration milliseconds are separately caller supplied and marked unverified",
                "no percentiles, performance, semantic quality, Korean, or M6 evaluation claim",
                "telemetry events are returned in memory and are not persisted",
            ],
        }
        validate_diagnostic_report(report)
        return report
    finally:
        _delete_ephemeral_tenant(database_url, ephemeral_tenant_id)


def validate_diagnostic_report(report: dict[str, Any]) -> None:
    if not isinstance(report, dict) or set(report) != REPORT_FIELDS:
        raise DiagnosticError("DIAGNOSTIC_REPORT_FIELDS_INVALID")
    if (
        report.get("schema_version") != "eidos.v06.m7.postgres-lexical-telemetry-diagnostic.v1"
        or report.get("diagnostic_scope") != "LOCAL_ENGINEERING_DIAGNOSTIC_ONLY"
        or report.get("formal_status") != "PREPARATION_ONLY"
        or report.get("evaluation_status") != "NOT_EVALUATED"
        or report.get("m6_pinned_measurement_dependency") != "UNVERIFIED"
        or report.get("m7_status") != "PLAN"
        or report.get("answer_generation_latency_status") != "NOT_MEASURED"
        or report.get("resource_cost_status") != "NOT_MEASURED"
    ):
        raise DiagnosticError("DIAGNOSTIC_STATUS_INVALID")
    environment = report.get("environment")
    if not isinstance(environment, dict) or set(environment) != ENVIRONMENT_FIELDS:
        raise DiagnosticError("DIAGNOSTIC_ENVIRONMENT_FIELDS_INVALID")
    if (
        environment.get("owner") != "CTO02"
        or environment.get("server_address") != EXPECTED_HOST
        or environment.get("server_port") != EXPECTED_PORT
        or not str(environment.get("database_name", "")).startswith(DATABASE_PREFIX)
        or not str(environment.get("database_name", "")).endswith(DATABASE_SUFFIX)
    ):
        raise DiagnosticError("DIAGNOSTIC_ENVIRONMENT_INVALID")
    identities = report.get("identities")
    if not isinstance(identities, dict) or set(identities) != IDENTITY_FIELDS:
        raise DiagnosticError("DIAGNOSTIC_IDENTITY_FIELDS_INVALID")
    for field in (
        "corpus_manifest_sha256", "index_manifest_sha256", "index_config_sha256",
        "query_config_sha256",
    ):
        if not isinstance(identities[field], str) or not SHA256_PATTERN.fullmatch(identities[field]):
            raise DiagnosticError("DIAGNOSTIC_IDENTITY_INVALID")
    if not isinstance(identities["index_identity_id"], str) or not INDEX_ID_PATTERN.fullmatch(identities["index_identity_id"]):
        raise DiagnosticError("DIAGNOSTIC_IDENTITY_INVALID")
    if identities["source_time_status"] != "unknown" or identities["query_config_ref_id"] != QUERY_CONFIG_REF_ID:
        raise DiagnosticError("DIAGNOSTIC_IDENTITY_INVALID")
    for field in ("query_refs", "query_sha256s", "run_identity_sha256s"):
        values = identities[field]
        if not isinstance(values, list) or len(values) != 2:
            raise DiagnosticError("DIAGNOSTIC_IDENTITY_INVALID")
        for value in values:
            if not isinstance(value, str) or not SHA256_PATTERN.fullmatch(value) and field != "query_refs":
                raise DiagnosticError("DIAGNOSTIC_IDENTITY_INVALID")
    counts = report.get("outcome_counts")
    if counts != {"lookup_calls": 2, "hits": 1, "abstentions": 1}:
        raise DiagnosticError("DIAGNOSTIC_OUTCOME_COUNTS_INVALID")
    lookups = report.get("lookups")
    if not isinstance(lookups, list) or len(lookups) != 2:
        raise DiagnosticError("DIAGNOSTIC_LOOKUPS_INVALID")
    expected_lookups = (
        ("m7-smoke-known-token-v1", "HIT", None, 1),
        ("m7-smoke-no-match-control-v1", "ABSTENTION", "NO_LEXICAL_HIT", 0),
    )
    for index, (lookup, expected) in enumerate(zip(lookups, expected_lookups, strict=True)):
        if not isinstance(lookup, dict) or set(lookup) != LOOKUP_FIELDS:
            raise DiagnosticError("DIAGNOSTIC_LOOKUP_FIELDS_INVALID")
        if (
            lookup.get("query_ref_id") != expected[0]
            or lookup.get("retrieval_outcome") != expected[1]
            or lookup.get("abstention_reason") != expected[2]
            or lookup.get("candidate_count") != expected[3]
        ):
            raise DiagnosticError("DIAGNOSTIC_LOOKUP_EXPECTATION_INVALID")
        if (
            not isinstance(lookup["measured_lookup_elapsed_ns"], int)
            or isinstance(lookup["measured_lookup_elapsed_ns"], bool)
            or lookup["measured_lookup_elapsed_ns"] < 0
            or lookup["duration_origin"] != "MEASURED_AROUND_CANONICAL_STORAGE_LEXICAL_LOOKUP_CALL"
            or lookup["telemetry_duration_status"] != "CALLER_SUPPLIED_NOT_INDEPENDENTLY_VERIFIED"
            or not isinstance(lookup["telemetry_duration_ms"], int)
            or not isinstance(lookup["telemetry_sha256"], str)
            or not SHA256_PATTERN.fullmatch(lookup["telemetry_sha256"])
        ):
            raise DiagnosticError("DIAGNOSTIC_LOOKUP_INVALID")
        event = lookup["telemetry_event"]
        validate_postgres_lexical_candidate_telemetry_event(event)
        if (
            event["telemetry_sha256"] != lookup["telemetry_sha256"]
            or event["retrieval_duration_ms"] != lookup["telemetry_duration_ms"]
            or event["retrieval_outcome"] != lookup["retrieval_outcome"]
            or event["abstention_reason"] != lookup["abstention_reason"]
            or event["run_identity_sha256"] != identities["run_identity_sha256s"][index]
            or event["corpus_manifest_sha256"] != identities["corpus_manifest_sha256"]
            or event["index_identity_id"] != identities["index_identity_id"]
            or event["index_manifest_sha256"] != identities["index_manifest_sha256"]
            or event["index_config_sha256"] != identities["index_config_sha256"]
        ):
            raise DiagnosticError("DIAGNOSTIC_TELEMETRY_LINK_INVALID")
    if not isinstance(report["limitations"], list) or not all(
        isinstance(item, str) for item in report["limitations"]
    ):
        raise DiagnosticError("DIAGNOSTIC_LIMITATIONS_INVALID")


def _read_and_validate_database_environment(
    database_url: str,
    *,
    expected_host: str,
    expected_port: int,
    expected_database: str,
) -> dict[str, Any]:
    with psycopg.connect(database_url) as connection:
        name, host, port, version = connection.execute(
            "SELECT current_database(), host(inet_server_addr()), inet_server_port(), current_setting('server_version')"
        ).fetchone()
    if (name, host, port) != (expected_database, expected_host, expected_port):
        raise DiagnosticError("V06_M7_CONNECTED_TARGET_MISMATCH")
    return {
        "database_name": name,
        "server_address": host,
        "server_port": port,
        "postgres_server_version": version,
    }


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
    except (CandidateTelemetryError, DiagnosticError) as error:
        print(json.dumps({"status": "DIAGNOSTIC_FAILED", "error_code": error.code}), file=sys.stderr)
        return 1
    except Exception:
        print("DIAGNOSTIC_FAILED; details suppressed", file=sys.stderr)
        return 1
    print(json.dumps(report, ensure_ascii=True, sort_keys=True, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
