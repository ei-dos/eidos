from __future__ import annotations

from io import BytesIO
import json
import hashlib
from pathlib import Path
import unittest
from unittest.mock import patch
from zipfile import ZIP_DEFLATED, ZipFile

from eidos.ingestion import synthetic_import_coordinator as coordinator_module
from eidos.ingestion.synthetic_export_metadata import audit_synthetic_export_metadata
from eidos.ingestion.import_outcomes import ImportOutcome
from eidos.ingestion.synthetic_import_coordinator import (
    AdaptedBatch,
    ConsentGrant,
    LifecycleStart,
    TrustedPrincipal,
    SyntheticImportWorker,
    accept_synthetic_upload,
    coordinate_synthetic_import,
)
from eidos.ingestion.synthetic_export_adapter import (
    SYNTHETIC_EXPORT_MEMBER,
    SyntheticZipExportAdapter,
)
from eidos.ingestion.upload_preflight import UploadPreflightLimits


SENTINEL = "SYNTHETIC_USER_SENTINEL_DO_NOT_LEAK"
UNSUPPORTED_SENTINEL = "SYNTHETIC_UNSUPPORTED_PAYLOAD"
LIMITS = UploadPreflightLimits(20_000, 8, 8_000, 12_000, 100)
SOURCE_IMPORT_ID = "019b0000-0000-7000-8000-000000000001"
FIXTURE_PATH = Path(__file__).resolve().parents[2] / "evals/fixtures/synthetic-export-adapter-v1.json"


def synthetic_archive(extra_value: str = "stable") -> bytes:
    payload_object = json.loads(FIXTURE_PATH.read_text(encoding="utf-8"))
    if extra_value != "stable":
        payload_object["conversations"][0]["messages"][1]["content_parts"][0]["text"] = extra_value
    payload = json.dumps(payload_object).encode("utf-8")
    buffer = BytesIO()
    with ZipFile(buffer, "w", ZIP_DEFLATED) as archive:
        archive.writestr(SYNTHETIC_EXPORT_MEMBER, payload)
        archive.writestr("fixture-note.txt", "synthetic auxiliary member")
    return buffer.getvalue()


def synthetic_observation_archive() -> bytes:
    payload_object = json.loads(FIXTURE_PATH.read_text(encoding="utf-8"))
    payload_object["conversations"][0]["messages"][0]["content_parts"][0]["text"] = (
        "After my morning walk, I felt energized and want to do it again tomorrow."
    )
    buffer = BytesIO()
    with ZipFile(buffer, "w", ZIP_DEFLATED) as archive:
        archive.writestr(SYNTHETIC_EXPORT_MEMBER, json.dumps(payload_object).encode("utf-8"))
    return buffer.getvalue()


class FakePrincipalResolver:
    def __init__(self, events: list[str]) -> None:
        self.events = events

    def resolve(self, trusted_host_context: object) -> TrustedPrincipal:
        self.events.append("principal")
        return TrustedPrincipal("trusted-tenant", True)


class FakeConsentVerifier:
    contract_version = "synthetic-consent-contract-v1"

    def __init__(self, events: list[str]) -> None:
        self.events = events

    def verify(self, principal: TrustedPrincipal, required_scope: str) -> ConsentGrant:
        self.events.append("consent")
        return ConsentGrant("synthetic-consent-id", "synthetic-v1", (required_scope,))


class RecordingSyntheticAdapter:
    synthetic_fixture_only = True
    version = "eidos-synthetic-export-adapter-v1"

    def __init__(self, events: list[str]) -> None:
        self.events = events
        self.calls = 0
        self.adapter = SyntheticZipExportAdapter(LIMITS)

    def adapt(self, archive_bytes: bytes) -> AdaptedBatch:
        self.events.append("adapter")
        self.calls += 1
        return self.adapter.adapt(archive_bytes)


class FakeSourceTimeMapper:
    def __init__(self, events: list[str]) -> None:
        self.events = events

    def map_times(self, records, *, source_digest: str):
        self.events.append("time_map")
        return tuple(
            {
                **record,
                "source_time_provenance": "synthetic_fixture",
                "tenant_id": "client-controlled",
                "user_id": "client-controlled-user",
            }
            for record in records
        )


class FakeLifecycle:
    def __init__(self, events: list[str]) -> None:
        self.events = events
        self.entries: dict[tuple[str, str], tuple[str, object, ImportOutcome | None]] = {}
        self.persisted: list[tuple[str, tuple[dict, ...], tuple[dict, ...]]] = []

    def begin_import(self, *, tenant_id, idempotency_key, source_digest, **kwargs):
        self.events.append("begin")
        key = (tenant_id, idempotency_key)
        prior = self.entries.get(key)
        if prior:
            if prior[0] != source_digest:
                return LifecycleStart("conflict")
            return LifecycleStart("replay", prior[1], prior[2], SOURCE_IMPORT_ID)
        handle = object()
        self.entries[key] = (source_digest, handle, None)
        return LifecycleStart("new", handle, None, SOURCE_IMPORT_ID)

    def commit_import(self, handle, *, tenant_id, records, quarantined_records, outcome):
        self.events.append("commit")
        for key, (digest, existing_handle, _) in self.entries.items():
            if existing_handle is handle:
                committed_records = tuple(dict(record) for record in records)
                committed_quarantine = tuple(dict(record) for record in quarantined_records)
                self.persisted.append((tenant_id, committed_records, committed_quarantine))
                self.entries[key] = (digest, handle, outcome)
                return
        raise AssertionError("unknown lifecycle handle")

    def fail_import(self, handle, outcome):
        self.events.append("fail")


class FakeStorage:
    def __init__(self):
        self.calls = []

    def accept_import_and_enqueue_jobs(self, user_id, record, **kwargs):
        self.calls.append(("accept", user_id, record, kwargs))
        return {"disposition": "new", "source_import_id": record["source_import_id"], "job_ids": ["job"]}

    def validate_job_dispatch(self, user_id, job_id, token):
        self.calls.append(("dispatch_check", user_id, job_id, token))

    def get_leased_job_source_hash(self, user_id, job_id, token):
        self.calls.append(("source_hash", user_id, job_id, token))
        for call in self.calls:
            if call[0] == "accept":
                return call[2]["source_content_hash"]
        raise AssertionError("source import not accepted")

    def get_source_import(self, user_id, source_import_id):
        for call in self.calls:
            if call[0] == "accept" and call[2]["source_import_id"] == source_import_id:
                record = dict(call[2])
                record.setdefault("user_id", user_id)
                record.setdefault("source_locator", "synthetic-fixture://archive")
                record.setdefault("parser_name", "synthetic-export-adapter")
                record.setdefault("parser_version", "eidos-synthetic-export-adapter-v1")
                record.setdefault("status", "processing")
                record.setdefault("consent_status", "verified")
                return record
        return {
            "user_id": user_id,
            "source_import_id": source_import_id,
            "status": "processing",
            "consent_status": "verified",
            "source_locator": "synthetic-fixture://archive",
            "parser_name": "synthetic-export-adapter",
            "parser_version": "eidos-synthetic-export-adapter-v1",
        }

    def fanout_import_job(self, user_id, job_id, token, jobs):
        self.calls.append(("fanout", user_id, job_id, token, jobs))
        return ["child-job"]

    def commit_conversation_job(self, user_id, job_id, token, **kwargs):
        self.calls.append(("commit", user_id, job_id, token, kwargs))
        return {"job_state": "succeeded"}


class SyntheticImportCoordinatorTests(unittest.TestCase):
    def test_upload_accepts_before_parse_and_worker_redacts_quarantine(self):
        events: list[str] = []
        adapter = RecordingSyntheticAdapter(events)
        storage = FakeStorage()
        archive = synthetic_archive()
        accepted = accept_synthetic_upload(
            archive, trusted_host_context=object(), idempotency_key="accept-before-parse",
            principal_resolver=FakePrincipalResolver(events), consent_verifier=FakeConsentVerifier(events),
            adapter=adapter, storage=storage, preflight_limits=LIMITS,
        )
        self.assertEqual(accepted["disposition"], "new")
        self.assertEqual(adapter.calls, 0)
        ingest_job = {"job_id": "019b0000-0000-7000-8000-000000000001", "lease_token": "019b0000-0000-7000-8000-000000000002"}
        worker = SyntheticImportWorker(storage, adapter)
        self.assertEqual(worker.process_ingest_job("trusted-tenant", ingest_job, archive), ["child-job"])
        convo_job = {
            "job_id": "019b0000-0000-7000-8000-000000000003", "lease_token": "019b0000-0000-7000-8000-000000000004",
            "source_import_id": accepted["source_import_id"], "conversation_id": "synthetic-conversation-adapter-001",
        }
        worker.process_conversation_job("trusted-tenant", convo_job, archive)
        commit = [call for call in storage.calls if call[0] == "commit"][0][4]
        self.assertEqual(commit["counts"], {"accepted": 2, "rejected": 0, "unsupported": 1, "quarantined": 1})
        self.assertEqual(commit["extraction_run"]["input_message_ids"], [message["message_id"] for message in commit["messages"]])
        self.assertEqual(commit["observation_candidates"], [])
        self.assertEqual(commit["evidence_spans"], [])
        self.assertNotIn(UNSUPPORTED_SENTINEL, repr(commit["quarantines"]))
        self.assertNotIn("content_parts", commit["quarantines"][0])
        self.assertEqual(commit["source_time_sidecars"][0]["status"], "unknown")
        self.assertIsNone(commit["source_time_sidecars"][0]["raw_timestamp"])

    def test_observation_candidates_persist_as_quarantined_without_trusted_labels(self):
        archive = synthetic_observation_archive()
        events: list[str] = []
        adapter = RecordingSyntheticAdapter(events)
        storage = FakeStorage()
        accepted = accept_synthetic_upload(
            archive,
            trusted_host_context=object(),
            idempotency_key="observation-atomic-v1",
            principal_resolver=FakePrincipalResolver(events),
            consent_verifier=FakeConsentVerifier(events),
            adapter=adapter,
            storage=storage,
            preflight_limits=LIMITS,
        )
        worker = SyntheticImportWorker(storage, adapter)
        ingest_job = {
            "job_id": "019b0000-0000-7000-8000-000000000021",
            "lease_token": "019b0000-0000-7000-8000-000000000022",
        }
        worker.process_ingest_job("trusted-tenant", ingest_job, archive)
        conversation_job = {
            "job_id": "019b0000-0000-7000-8000-000000000023",
            "lease_token": "019b0000-0000-7000-8000-000000000024",
            "source_import_id": accepted["source_import_id"],
            "conversation_id": "synthetic-conversation-adapter-001",
        }
        worker.process_conversation_job("trusted-tenant", conversation_job, archive)
        commit = next(call[4] for call in storage.calls if call[0] == "commit")

        self.assertEqual(len(commit["observation_candidates"]), 2)
        self.assertTrue(all(item["candidate_status"] == "quarantined" for item in commit["observation_candidates"]))
        self.assertTrue(all(item["displayable"] is False for item in commit["observation_candidates"]))
        self.assertEqual(len(commit["evidence_spans"]), 3)
        self.assertTrue(all(item["validation_status"] == "invalid" for item in commit["evidence_spans"]))
        self.assertTrue(all(item["attribution_status"] == "uncertain" for item in commit["evidence_spans"]))
        self.assertTrue(all(item["attribution_reason"] == "MISSING_OR_INVALID_ATTRIBUTION" for item in commit["evidence_spans"]))
        self.assertTrue(all(item["label_verification"] == "unverified" for item in commit["evidence_spans"]))

    def test_quarantine_normalizes_attacker_controlled_role_and_type(self):
        payload = json.loads(FIXTURE_PATH.read_text(encoding="utf-8"))
        unsupported = payload["conversations"][0]["messages"][2]
        unsupported["role"] = SENTINEL
        unsupported["content_parts"][0]["type"] = SENTINEL
        data = json.dumps(payload).encode("utf-8")
        buffer = BytesIO()
        with ZipFile(buffer, "w", ZIP_DEFLATED) as archive:
            archive.writestr(SYNTHETIC_EXPORT_MEMBER, data)
        archive_bytes = buffer.getvalue()
        batch = SyntheticZipExportAdapter(LIMITS).adapt(archive_bytes)
        self.assertNotIn(SENTINEL, repr(batch.quarantined_records))
        storage = FakeStorage()
        storage.calls.append(("accept", "trusted-tenant", {
            "source_import_id": SOURCE_IMPORT_ID,
            "source_content_hash": "sha256:raw-v1:" + hashlib.sha256(archive_bytes).hexdigest(),
        }, {}))
        adapter = SyntheticZipExportAdapter(LIMITS)
        worker = SyntheticImportWorker(storage, adapter)
        job = {"job_id": "019b0000-0000-7000-8000-000000000011", "lease_token": "019b0000-0000-7000-8000-000000000012",
               "source_import_id": SOURCE_IMPORT_ID, "conversation_id": "synthetic-conversation-adapter-001"}
        worker.process_conversation_job("trusted-tenant", job, archive_bytes)
        commit = next(call[4] for call in storage.calls if call[0] == "commit")
        quarantine = commit["quarantines"][0]
        self.assertNotIn(SENTINEL, repr(quarantine))
        self.assertEqual(quarantine["original_role"], "unknown")
        self.assertEqual(quarantine["unsupported_type"], "other")

    def test_worker_rejects_archive_hash_mismatch_before_parsing(self):
        events = []
        adapter = RecordingSyntheticAdapter(events)
        storage = FakeStorage()
        archive = synthetic_archive()
        accepted = accept_synthetic_upload(
            archive, trusted_host_context=object(), idempotency_key="hash-check",
            principal_resolver=FakePrincipalResolver(events), consent_verifier=FakeConsentVerifier(events),
            adapter=adapter, storage=storage, preflight_limits=LIMITS,
        )
        worker = SyntheticImportWorker(storage, adapter)
        job = {"job_id": "019b0000-0000-7000-8000-000000000001", "lease_token": "019b0000-0000-7000-8000-000000000002"}
        with self.assertRaisesRegex(ValueError, "SOURCE_CONTENT_HASH_MISMATCH"):
            worker.process_ingest_job("trusted-tenant", job, archive + b"tampered")
        self.assertEqual(adapter.calls, 0)
        self.assertFalse(any(call[0] == "fanout" for call in storage.calls))

    def test_ingest_worker_rejects_rejection_map_with_unknown_conversation(self):
        class MalformedAdapter:
            synthetic_fixture_only = True
            version = "synthetic-test-v1"

            def adapt(self, archive_bytes):
                return AdaptedBatch(
                    accepted_records=(), rejected_count=1,
                    rejected_counts_by_conversation={"unknown-conversation": 1},
                    conversation_ids=("actual-conversation",),
                )

        archive = synthetic_archive()
        storage = FakeStorage()
        storage.calls.append(("accept", "trusted-tenant", {
            "source_import_id": SOURCE_IMPORT_ID,
            "source_content_hash": "sha256:raw-v1:" + hashlib.sha256(archive).hexdigest(),
        }, {}))
        worker = SyntheticImportWorker(storage, MalformedAdapter())
        job = {"job_id": "019b0000-0000-7000-8000-000000000021", "lease_token": "019b0000-0000-7000-8000-000000000022"}
        with self.assertRaisesRegex(ValueError, "INVALID_ADAPTER_BATCH"):
            worker.process_ingest_job("trusted-tenant", job, archive)
        self.assertFalse(any(call[0] == "fanout" for call in storage.calls))

    def test_rejected_records_are_attributed_to_their_conversation(self):
        payload = json.loads(FIXTURE_PATH.read_text(encoding="utf-8"))
        first = payload["conversations"][0]
        first["messages"].append({"role": "user", "unexpected_field": "private"})
        second = {"conversation_id": "synthetic-conversation-adapter-002", "messages": [
            {"role": "assistant", "unexpected_field": "also-private"},
            {"role": "user", "content_parts": [{"type": "text", "text": "second convo"}]},
        ]}
        payload["conversations"].append(second)
        data = json.dumps(payload).encode("utf-8")
        buffer = BytesIO()
        with ZipFile(buffer, "w", ZIP_DEFLATED) as archive:
            archive.writestr(SYNTHETIC_EXPORT_MEMBER, data)
        adapter = SyntheticZipExportAdapter(LIMITS)
        batch = adapter.adapt(buffer.getvalue())
        self.assertEqual(batch.rejected_count, 2)
        self.assertEqual(batch.rejected_counts_by_conversation, {
            "synthetic-conversation-adapter-001": 1,
            "synthetic-conversation-adapter-002": 1,
        })
        storage = FakeStorage()
        storage.calls.append(("accept", "trusted-tenant", {
            "source_import_id": SOURCE_IMPORT_ID,
            "source_content_hash": "sha256:raw-v1:" + hashlib.sha256(buffer.getvalue()).hexdigest(),
        }, {}))
        worker = SyntheticImportWorker(storage, adapter)
        for index, conversation_id in enumerate(batch.conversation_ids):
            job = {"job_id": f"019b0000-0000-7000-8000-00000000000{index+1}",
                   "lease_token": f"019b0000-0000-7000-8000-00000000001{index+1}",
                   "source_import_id": SOURCE_IMPORT_ID, "conversation_id": conversation_id}
            worker.process_conversation_job("trusted-tenant", job, buffer.getvalue())
        counts = [call[4]["counts"]["rejected"] for call in storage.calls if call[0] == "commit"]
        self.assertEqual(counts, [1, 1])
        self.assertEqual(sum(counts), batch.rejected_count)

    def test_ordering_retry_mismatch_partial_summary_and_non_disclosure(self):
        archive = synthetic_archive()
        events: list[str] = []
        principal = FakePrincipalResolver(events)
        consent = FakeConsentVerifier(events)
        adapter = RecordingSyntheticAdapter(events)
        mapper = FakeSourceTimeMapper(events)
        lifecycle = FakeLifecycle(events)
        ports = {
            "trusted_host_context": object(),
            "idempotency_key": "synthetic-key",
            "principal_resolver": principal,
            "consent_verifier": consent,
            "adapter": adapter,
            "source_time_mapper": mapper,
            "lifecycle": lifecycle,
            "preflight_limits": LIMITS,
        }

        decoded_strings: list[str] = []
        original_loads = json.loads

        def observe_loads(value, *args, **kwargs):
            if isinstance(value, str):
                decoded_strings.append(value)
            return original_loads(value, *args, **kwargs)

        real_preflight = coordinator_module.preflight_zip_upload

        def observe_preflight(*args, **kwargs):
            events.append("preflight")
            return real_preflight(*args, **kwargs)

        with patch("eidos.ingestion.synthetic_export_metadata.json.loads", side_effect=observe_loads):
            audit = audit_synthetic_export_metadata(
                archive,
                preflight_limits=LIMITS,
                synthetic_fixture_only=True,
            )
        with patch.object(coordinator_module, "preflight_zip_upload", side_effect=observe_preflight):
            outcome = coordinate_synthetic_import(archive, **ports)

        self.assertNotIn(SENTINEL, repr(audit))
        self.assertNotIn(SENTINEL, repr(outcome))
        self.assertTrue(all(SENTINEL not in value for value in decoded_strings))
        self.assertNotIn(SYNTHETIC_EXPORT_MEMBER, repr(audit))
        self.assertEqual(audit["conversation_member_count"], 1)
        self.assertEqual(outcome.status, "partial_success")
        self.assertEqual((outcome.accepted_count, outcome.rejected_count, outcome.unsupported_count), (2, 0, 1))
        self.assertEqual(outcome.error_categories, ())
        self.assertEqual(outcome.warning_categories, ("source_time_unknown", "unsupported_content_part"))
        self.assertLess(events.index("consent"), events.index("adapter"))
        self.assertLess(events.index("principal"), events.index("consent"))
        self.assertLess(events.index("consent"), events.index("preflight"))
        self.assertLess(events.index("preflight"), events.index("adapter"))
        self.assertLess(events.index("adapter"), events.index("time_map"))
        self.assertLess(events.index("time_map"), events.index("begin"))
        self.assertLess(events.index("begin"), events.index("commit"))
        self.assertEqual(lifecycle.persisted[0][0], "trusted-tenant")
        stored = lifecycle.persisted[0][1]
        quarantined = lifecycle.persisted[0][2]
        self.assertEqual([record["role"] for record in stored], ["user", "developer"])
        self.assertEqual([record["original_role"] for record in stored], ["user", "developer"])
        self.assertEqual([record["sequence"] for record in stored], [0, 1])
        self.assertEqual([record["source_record_locator"]["record_index"] for record in stored], [0, 1])
        self.assertEqual(
            [part["text"] for part in stored[0]["content_parts"]],
            [SENTINEL, "Second ordered synthetic segment."],
        )
        self.assertEqual(stored[1]["content_parts"][1], {
            "type": "image",
            "reference": "synthetic-reference://asset-01",
        })
        self.assertNotIn("content_parts", quarantined[0])
        self.assertEqual(stored[0]["event_time"]["kind"], "date")
        self.assertEqual(stored[1]["event_time"], {
            "kind": "unknown", "start": None, "end": None,
            "precision": "unknown", "source_expression": None,
        })
        self.assertEqual(stored[0]["tenant_id"], "trusted-tenant")
        self.assertEqual(stored[0]["source_import_id"], SOURCE_IMPORT_ID)
        self.assertEqual(stored[0]["source_record_locator"]["parser_version"], adapter.version)
        self.assertNotIn("user_id", stored[0])
        self.assertEqual(len(quarantined), 1)
        self.assertEqual(quarantined[0]["original_role"], "assistant")
        self.assertEqual(quarantined[0]["source_record_index"], 2)
        self.assertNotIn(UNSUPPORTED_SENTINEL, repr(quarantined))

        retry = coordinate_synthetic_import(archive, **ports)
        self.assertEqual(retry, outcome)
        self.assertEqual(len(lifecycle.persisted), 1)

        mismatch = coordinate_synthetic_import(synthetic_archive("changed"), **ports)
        self.assertEqual(mismatch.status, "rejected")
        self.assertEqual(mismatch.error_categories, ("idempotency_conflict",))
        self.assertNotIn(SENTINEL, repr(mismatch))
        self.assertEqual(len(lifecycle.persisted), 1)

        missing_principal = coordinate_synthetic_import(
            archive,
            **{**ports, "principal_resolver": None},
        )
        self.assertEqual(missing_principal.error_categories, ("principal_required",))
        self.assertNotIn(SENTINEL, repr(missing_principal))

        class DeniedConsent:
            contract_version = "synthetic-consent-contract-v1"

            def verify(self, principal, required_scope):
                return None

        denied = coordinate_synthetic_import(
            archive,
            **{**ports, "consent_verifier": DeniedConsent()},
        )
        self.assertEqual(denied.error_categories, ("consent_required",))
        self.assertNotIn(SENTINEL, repr(denied))


if __name__ == "__main__":
    unittest.main()
