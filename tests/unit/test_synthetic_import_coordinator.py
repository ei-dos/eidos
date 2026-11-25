from __future__ import annotations

from io import BytesIO
import json
import unittest
from unittest.mock import patch
from zipfile import ZIP_DEFLATED, ZipFile

from eidos.ingestion import synthetic_import_coordinator as coordinator_module
from eidos.ingestion.chatgpt_export_metadata import audit_chatgpt_export_metadata
from eidos.ingestion.import_outcomes import ImportOutcome
from eidos.ingestion.synthetic_import_coordinator import (
    AdaptedBatch,
    ConsentGrant,
    LifecycleStart,
    TrustedPrincipal,
    coordinate_synthetic_import,
)
from eidos.ingestion.upload_preflight import UploadPreflightLimits


SENTINEL = "SYNTHETIC_PRIVATE_TEXT_MUST_NOT_LEAK"
LIMITS = UploadPreflightLimits(20_000, 8, 8_000, 12_000, 100)


def synthetic_archive(extra_value: str = "stable") -> bytes:
    payload = json.dumps(
        {
            "fixture_marker": "synthetic_only",
            "create_time": "2026-01-02T03:04:05Z",
            "content": {"parts": [SENTINEL]},
            "irrelevant_synthetic_value": extra_value,
        }
    ).encode("utf-8")
    buffer = BytesIO()
    with ZipFile(buffer, "w", ZIP_DEFLATED) as archive:
        archive.writestr("conversations.json", payload)
        archive.writestr("fixture-note.txt", "synthetic auxiliary member")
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


class FakeSyntheticAdapter:
    synthetic_fixture_only = True
    version = "fixture-adapter-v1"

    def __init__(self, events: list[str]) -> None:
        self.events = events
        self.calls = 0

    def adapt(self, archive_bytes: bytes) -> AdaptedBatch:
        self.events.append("adapter")
        self.calls += 1
        return AdaptedBatch(
            accepted_records=({"tenant_id": "client-controlled", "text": SENTINEL},),
            rejected_count=1,
            error_categories=("adapter_rejected",),
        )


class FakeSourceTimeMapper:
    def __init__(self, events: list[str]) -> None:
        self.events = events

    def map_times(self, records, *, source_digest: str):
        self.events.append("time_map")
        return tuple({**record, "source_time_provenance": "synthetic_fixture"} for record in records)


class FakeLifecycle:
    def __init__(self, events: list[str]) -> None:
        self.events = events
        self.entries: dict[tuple[str, str], tuple[str, object, ImportOutcome | None]] = {}
        self.persisted: list[tuple[str, tuple[dict, ...]]] = []

    def begin_import(self, *, tenant_id, idempotency_key, source_digest, **kwargs):
        self.events.append("begin")
        key = (tenant_id, idempotency_key)
        prior = self.entries.get(key)
        if prior:
            if prior[0] != source_digest:
                return LifecycleStart("conflict")
            return LifecycleStart("replay", prior[1], prior[2])
        handle = object()
        self.entries[key] = (source_digest, handle, None)
        return LifecycleStart("new", handle)

    def commit_import(self, handle, *, tenant_id, records, outcome):
        self.events.append("commit")
        for key, (digest, existing_handle, _) in self.entries.items():
            if existing_handle is handle:
                committed_records = tuple(dict(record) for record in records)
                self.persisted.append((tenant_id, committed_records))
                self.entries[key] = (digest, handle, outcome)
                return
        raise AssertionError("unknown lifecycle handle")

    def fail_import(self, handle, outcome):
        self.events.append("fail")


class SyntheticImportCoordinatorTests(unittest.TestCase):
    def test_ordering_retry_mismatch_partial_summary_and_non_disclosure(self):
        archive = synthetic_archive()
        events: list[str] = []
        principal = FakePrincipalResolver(events)
        consent = FakeConsentVerifier(events)
        adapter = FakeSyntheticAdapter(events)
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

        with (
            patch("eidos.ingestion.chatgpt_export_metadata.json.loads", side_effect=observe_loads),
            patch.object(coordinator_module, "preflight_zip_upload", side_effect=observe_preflight),
        ):
            audit = audit_chatgpt_export_metadata(
                archive,
                preflight_limits=LIMITS,
                synthetic_fixture_only=True,
            )
            outcome = coordinate_synthetic_import(archive, **ports)

        self.assertNotIn(SENTINEL, repr(audit))
        self.assertNotIn(SENTINEL, repr(outcome))
        self.assertTrue(all(SENTINEL not in value for value in decoded_strings))
        self.assertNotIn("conversations.json", repr(audit))
        self.assertEqual(audit["conversation_member_count"], 1)
        self.assertEqual(outcome.status, "partial_success")
        self.assertEqual((outcome.accepted_count, outcome.rejected_count, outcome.unsupported_count), (1, 1, 0))
        self.assertEqual(outcome.error_categories, ("adapter_rejected",))
        self.assertLess(events.index("consent"), events.index("adapter"))
        self.assertLess(events.index("principal"), events.index("consent"))
        self.assertLess(events.index("consent"), events.index("preflight"))
        self.assertLess(events.index("preflight"), events.index("adapter"))
        self.assertLess(events.index("adapter"), events.index("time_map"))
        self.assertLess(events.index("time_map"), events.index("begin"))
        self.assertLess(events.index("begin"), events.index("commit"))
        self.assertEqual(lifecycle.persisted[0][0], "trusted-tenant")
        self.assertEqual(lifecycle.persisted[0][1][0]["tenant_id"], "trusted-tenant")
        self.assertNotIn("user_id", lifecycle.persisted[0][1][0])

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
