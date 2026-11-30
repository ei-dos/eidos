"""Guarded synthetic import-to-M4 candidate smoke; no evaluation claim."""

from __future__ import annotations

from hashlib import sha256
from io import BytesIO
import json
import os
import subprocess
import unittest
from pathlib import Path
from urllib.parse import urlsplit
from uuid import uuid4
from zipfile import ZIP_DEFLATED, ZipFile

import psycopg

from eidos.api.imports import ImportApplication
from eidos.dataset.contracts import SourceLocator
from eidos.ingestion.synthetic_export_adapter import (
    SYNTHETIC_EXPORT_FORMAT,
    SYNTHETIC_EXPORT_MEMBER,
    SyntheticZipExportAdapter,
)
from eidos.ingestion.synthetic_import_coordinator import (
    ConsentGrant,
    SyntheticImportWorker,
    TrustedPrincipal,
    _uuid7,
)
from eidos.ingestion.upload_preflight import UploadPreflightLimits
from eidos.retrieval.v06_corpus import (
    CORPUS_RECORD_SCHEMA_VERSION,
    CorpusRecord,
    CorpusSourceSpan,
)
from eidos.retrieval.v06_corpus_manifest import build_synthetic_corpus_manifest
from eidos.retrieval.v06_exact_term_response import adapt_exact_term_lookup
from eidos.retrieval.v06_index_lineage import IndexLineageSpec
from eidos.retrieval.v06_postgres_lexical_candidates import (
    retrieve_postgres_lexical_candidates,
)
from eidos.storage import CanonicalStorage
from eidos.storage.migrations import apply_migrations


DATABASE_URL = os.environ.get("EIDOS_V06_M5_IMPORT_CANDIDATE_SYNTHETIC_DATABASE_URL")
CLUSTER_PID = os.environ.get("EIDOS_V06_M5_IMPORT_CANDIDATE_CLUSTER_PID")
EXPECTED_HOST = "127.0.0.1"
EXPECTED_PORT = 55461
EXPECTED_DATABASE = "eidos_v06_m5_canonical_import_synthetic"
M4_FIXTURE_PATH = (
    Path(__file__).resolve().parents[2]
    / "evals/fixtures/m4-synthetic-journey-v1.json"
)
LIMITS = UploadPreflightLimits(100_000, 8, 50_000, 90_000, 100.0)
INDEX_REF_ID = "v06-m5-canonical-import-smoke-v1"
EXACT_TERM = "morning walk"


class _Consent:
    def __init__(self) -> None:
        self.consent_record_id = _uuid7()

    def verify(self, _principal: TrustedPrincipal, required_scope: str) -> ConsentGrant:
        return ConsentGrant(self.consent_record_id, "synthetic-v1", (required_scope,))


def _validate_disposable_database_url(database_url: str, expected_pid: int) -> None:
    try:
        parsed = urlsplit(database_url)
        port = parsed.port
    except ValueError:
        raise RuntimeError("M5_CANDIDATE_DATABASE_TARGET_INVALID") from None
    if (
        parsed.scheme not in {"postgres", "postgresql"}
        or parsed.hostname != EXPECTED_HOST
        or port != EXPECTED_PORT
        or parsed.username != "eidos_test"
        or parsed.password is not None
        or parsed.query
        or parsed.fragment
        or "?" in database_url
        or "#" in database_url
        or parsed.path != f"/{EXPECTED_DATABASE}"
        or any(key.startswith("PG") for key in os.environ)
        or not isinstance(expected_pid, int)
        or isinstance(expected_pid, bool)
        or expected_pid < 2
    ):
        raise RuntimeError("M5_CANDIDATE_DATABASE_TARGET_NOT_ALLOWED")
    try:
        result = subprocess.run(
            ["lsof", "-nP", f"-iTCP:{EXPECTED_PORT}", "-sTCP:LISTEN", "-t"],
            check=True,
            capture_output=True,
            text=True,
            timeout=3,
        )
    except (OSError, subprocess.SubprocessError):
        raise RuntimeError("M5_CANDIDATE_CLUSTER_OWNER_UNVERIFIED") from None
    pids = {line.strip() for line in result.stdout.splitlines() if line.strip().isdigit()}
    if pids != {str(expected_pid)}:
        raise RuntimeError("M5_CANDIDATE_CLUSTER_OWNER_MISMATCH")


def _source_object() -> dict[str, object]:
    fixture = json.loads(M4_FIXTURE_PATH.read_bytes())
    if fixture.get("fixture_status") != "synthetic_only":
        raise AssertionError("CHECKED_IN_SYNTHETIC_FIXTURE_REQUIRED")
    message = fixture.get("message")
    if not isinstance(message, dict):
        raise AssertionError("CHECKED_IN_SYNTHETIC_MESSAGE_REQUIRED")
    return {
        "source_record_id": fixture["fixture_id"],
        "conversation_id": fixture["fixture_id"],
        "message": {
            "source_message_id": message["id"],
            "source_content_part_id": message["content_part_id"],
            "role": message["role"],
            "text": message["text"],
            "event_time": None,
        },
    }


def _archive_from_source(source: dict[str, object]) -> bytes:
    message = source["message"]
    payload = {
        "format": SYNTHETIC_EXPORT_FORMAT,
        "conversations": [{
            "conversation_id": source["conversation_id"],
            "messages": [{
                "role": message["role"],
                "source_message_id": message["source_message_id"],
                "content_parts": [{"type": "text", "text": message["text"]}],
                "event_time": message["event_time"],
            }],
        }],
    }
    output = BytesIO()
    with ZipFile(output, "w", ZIP_DEFLATED) as archive:
        archive.writestr(
            SYNTHETIC_EXPORT_MEMBER,
            json.dumps(payload, ensure_ascii=False, separators=(",", ":")),
        )
    return output.getvalue()


def _corpus_record(source: dict[str, object]) -> CorpusRecord:
    message = source["message"]
    text = message["text"]
    start = text.index(EXACT_TERM)
    end = start + len(EXACT_TERM)
    text_sha256 = sha256(text.encode("utf-8")).hexdigest()
    return CorpusRecord(
        corpus_record_id="v06c_m5_smoke_" + sha256(
            f"{source['source_record_id']}:{message['source_message_id']}:{text_sha256}".encode()
        ).hexdigest(),
        schema_version=CORPUS_RECORD_SCHEMA_VERSION,
        candidate_status="synthetic_conditional",
        source_locator=SourceLocator(
            source_record_id=source["source_record_id"],
            conversation_group_id=source["conversation_id"],
            message_id=message["source_message_id"],
            content_part_id=message["source_content_part_id"],
            message_ordinal=0,
            role=message["role"],
            source_time=None,
        ),
        source_time_status="unknown",
        text=text,
        source_span=CorpusSourceSpan(start, end, text_sha256),
    )


class V06M5ImportCandidateGuardTests(unittest.TestCase):
    def test_database_guard_rejects_overrides_and_other_targets(self) -> None:
        base = f"postgresql://eidos_test@{EXPECTED_HOST}:{EXPECTED_PORT}/{EXPECTED_DATABASE}"
        for target in (
            base + "?host=other.example",
            base + "?dbname=production",
            base + "#fragment",
            base.replace("127.0.0.1", "localhost"),
            base.replace(str(EXPECTED_PORT), "5432"),
            base.replace(EXPECTED_DATABASE, "production"),
            base.replace("eidos_test@", "eidos_test:secret@"),
        ):
            with self.subTest(target=target), self.assertRaises(RuntimeError):
                _validate_disposable_database_url(target, 12345)


@unittest.skipUnless(
    DATABASE_URL and CLUSTER_PID,
    "dedicated v0.6 M5 synthetic candidate PostgreSQL target is not configured",
)
class V06M5CanonicalImportCandidateTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        _validate_disposable_database_url(DATABASE_URL, int(CLUSTER_PID))
        apply_migrations(DATABASE_URL)

    def setUp(self) -> None:
        self.user_id = f"v06-m5-import-candidate-{uuid4()}"
        self.principal = TrustedPrincipal(self.user_id, True)
        self.storage = CanonicalStorage(DATABASE_URL)
        self.adapter = SyntheticZipExportAdapter(LIMITS)
        self.app = ImportApplication(
            consent_verifier=_Consent(),
            adapter=self.adapter,
            storage=self.storage,
            preflight_limits=LIMITS,
        )
        self.worker = SyntheticImportWorker(self.storage, self.adapter)

    def tearDown(self) -> None:
        with psycopg.connect(DATABASE_URL) as connection, connection.transaction():
            connection.execute("SELECT set_config('eidos.tenant_id', %s, true)", (self.user_id,))
            for table in (
                "v06_synthetic_index_import_bindings",
                "v06_synthetic_index_entries",
                "v06_synthetic_index_source_tombstones",
                "v06_synthetic_index_generations",
                "user_annotation_evidence_spans",
                "user_annotations",
                "evidence_spans",
                "observation_candidates",
                "extraction_run_inputs",
                "extraction_runs",
                "message_source_time_sidecars",
                "message_content_parts",
                "messages",
                "source_imports",
                "tenant_lifecycle_controls",
            ):
                connection.execute(f"DELETE FROM {table} WHERE user_id=%s", (self.user_id,))

    def test_one_source_object_imports_binds_queries_and_replays_deterministically(self) -> None:
        source = _source_object()
        archive = _archive_from_source(source)
        record = _corpus_record(source)
        principal = self.principal

        accepted = self.app.post_import(
            archive, principal=principal, idempotency_key="m5-canonical-import-smoke-v1"
        )
        self.assertEqual(accepted.status_code, 202)
        source_import_id = accepted.body["source_import_id"]
        self.assertEqual(self.storage.get_import_status(self.user_id, source_import_id)["status"], "processing")

        ingest_job = self.storage.claim_next_job(self.user_id, "m5-canonical-import-worker")
        self.assertEqual(ingest_job["source_import_id"], source_import_id)
        self.worker.process_ingest_job(self.user_id, ingest_job, archive)
        while True:
            job = self.storage.claim_next_job(self.user_id, "m5-canonical-import-worker")
            if job is None:
                break
            self.assertEqual(job["source_import_id"], source_import_id)
            self.worker.process_conversation_job(self.user_id, job, archive)

        self.assertEqual(self.storage.get_import_status(self.user_id, source_import_id)["status"], "completed")
        messages = self.storage.list_messages(self.user_id, source_import_id)
        self.assertEqual(len(messages), 1)
        canonical_message = messages[0]
        self.assertEqual(canonical_message["source_import_id"], source_import_id)
        self.assertEqual(canonical_message["source_message_id"], source["message"]["source_message_id"])
        self.assertEqual(canonical_message["conversation_id"], source["conversation_id"])
        self.assertEqual(canonical_message["role"], source["message"]["role"])
        self.assertEqual(canonical_message["content_parts"][0]["text"], source["message"]["text"])
        canonical_part_id = canonical_message["content_parts"][0]["content_part_id"]
        self.assertNotEqual(canonical_part_id, source["message"]["source_content_part_id"])

        corpus_manifest = build_synthetic_corpus_manifest((record,))
        config_sha256 = sha256(b"v06-m5-canonical-import-candidate-smoke-v1").hexdigest()
        lineage = IndexLineageSpec(
            source_release_ref_id="m5-synthetic-source-object-v1",
            corpus_manifest_sha256=corpus_manifest.sha256,
            index_ref_id=INDEX_REF_ID,
            index_config_ref_id="m5-import-smoke-config-v1",
            index_config_sha256=config_sha256,
            locale_filter=None,
            filter_ref_ids=(),
        )
        source_import_bindings = {record.corpus_record_id: source_import_id}
        stored = self.storage.replace_v06_synthetic_index_snapshot(
            self.user_id,
            (record,),
            lineage,
            source_import_bindings=source_import_bindings,
        )
        replay = self.storage.replace_v06_synthetic_index_snapshot(
            self.user_id,
            (record,),
            lineage,
            source_import_bindings=source_import_bindings,
        )
        self.assertTrue(stored["changed"])
        self.assertFalse(replay["changed"])
        self.assertEqual(stored["active_index_identity_id"], replay["active_index_identity_id"])

        with psycopg.connect(DATABASE_URL) as connection:
            connection.execute("SELECT set_config('eidos.tenant_id', %s, true)", (self.user_id,))
            bridge = connection.execute(
                """SELECT source_content_part_id, canonical_message_id,
                          canonical_content_part_id
                   FROM v06_synthetic_index_import_bindings
                   WHERE user_id=%s AND source_import_id=%s AND index_identity_id=%s
                     AND corpus_record_id=%s""",
                (self.user_id, source_import_id, stored["active_index_identity_id"], record.corpus_record_id),
            ).fetchone()
        self.assertEqual(bridge[0], source["message"]["source_content_part_id"])
        self.assertEqual(str(bridge[1]), canonical_message["message_id"])
        self.assertEqual(str(bridge[2]), canonical_part_id)

        exact_result = self.storage.lookup_v06_synthetic_index_exact_term(
            self.user_id,
            INDEX_REF_ID,
            EXACT_TERM,
            source_import_id=source_import_id,
        )
        adapted = adapt_exact_term_lookup(EXACT_TERM, exact_result, (record,))
        self.assertEqual(adapted["status"], "candidate_evidence")
        self.assertEqual(adapted["evaluation_status"], "NOT_EVALUATED")
        self.assertEqual(adapted["candidate_status"], "synthetic_conditional")
        self.assertEqual(adapted["index_identity_id"], stored["active_index_identity_id"])
        candidate = adapted["candidates"][0]
        self.assertEqual(candidate["exact_text"], EXACT_TERM)
        self.assertEqual(
            record.text[candidate["start_offset"]:candidate["end_offset"]], EXACT_TERM
        )
        self.assertEqual(candidate["source_record_id"], source["source_record_id"])
        self.assertEqual(candidate["conversation_group_id"], source["conversation_id"])
        self.assertEqual(candidate["message_id"], source["message"]["source_message_id"])
        self.assertEqual(candidate["content_part_id"], source["message"]["source_content_part_id"])
        self.assertIsNone(candidate["source_time"])
        self.assertEqual(candidate["source_time_status"], "unknown")

        replay_acceptance = self.app.post_import(
            archive, principal=principal, idempotency_key="m5-canonical-import-smoke-v1"
        )
        self.assertEqual(replay_acceptance.status_code, 202)
        self.assertEqual(replay_acceptance.body["source_import_id"], source_import_id)
        replay_lookup = self.storage.lookup_v06_synthetic_index_exact_term(
            self.user_id, INDEX_REF_ID, EXACT_TERM, source_import_id=source_import_id
        )
        self.assertEqual(adapt_exact_term_lookup(EXACT_TERM, replay_lookup, (record,)), adapted)

        miss = self.storage.lookup_v06_synthetic_index_exact_term(
            self.user_id,
            INDEX_REF_ID,
            "term absent from the imported message",
            source_import_id=source_import_id,
        )
        miss_response = adapt_exact_term_lookup(
            "term absent from the imported message", miss, (record,)
        )
        self.assertEqual(miss_response["status"], "abstained")
        self.assertEqual(miss_response["abstention_reason"], "NO_EXACT_HIT")

        unknown_time = retrieve_postgres_lexical_candidates(
            self.storage,
            self.user_id,
            INDEX_REF_ID,
            (record,),
            query=EXACT_TERM,
            query_ref_id="m5-import-unknown-source-time-v1",
            source_import_id=source_import_id,
            requires_source_time=True,
        )
        self.assertEqual(unknown_time["status"], "abstained")
        self.assertEqual(unknown_time["abstention_reason"], "UNKNOWN_SOURCE_TIME")
        self.assertEqual(unknown_time["candidates"], [])
        self.assertIsNone(record.source_locator.source_time)

        ambiguous = adapt_exact_term_lookup(EXACT_TERM, exact_result, (record, record))
        self.assertEqual(ambiguous["status"], "abstained")
        self.assertEqual(ambiguous["abstention_reason"], "SOURCE_BINDING_FAILED")
        self.assertEqual(ambiguous["candidates"], [])


if __name__ == "__main__":
    unittest.main()
