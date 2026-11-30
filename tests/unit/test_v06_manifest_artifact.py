from __future__ import annotations

from dataclasses import replace
import hashlib
import json
import unittest

from eidos.retrieval.v06_manifest_artifact import (
    V06ManifestArtifactError,
    decode_run_manifest_artifact,
    encode_run_manifest_artifact,
)
from eidos.retrieval.v06_run_manifest import RunManifestSpec, build_run_manifest


def _manifest(config_sha256: str = "a" * 64):
    return build_run_manifest(RunManifestSpec(
        config_sha256=config_sha256,
        source_release_ref="synthetic-release-ref-01",
        index_version_ref="synthetic-index-ref-01",
        model_version_ref="synthetic-model-ref-01",
        config_version_ref="synthetic-config-ref-01",
        evaluator_version_ref="synthetic-evaluator-ref-01",
        source_refs=("synthetic-source-ref-01",),
        source_time_refs=("synthetic-time-ref-01",),
        frozen_m6_query_refs=(),
        frozen_m6_evidence_refs=(),
    ))


def _canonical_bytes(payload: dict[str, object]) -> bytes:
    return json.dumps(
        payload,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=True,
        allow_nan=False,
    ).encode("utf-8")


class V06ManifestArtifactTests(unittest.TestCase):
    def test_round_trip_bytes_are_deterministic_and_idempotent(self) -> None:
        manifest = _manifest()

        first = encode_run_manifest_artifact(manifest)
        second = encode_run_manifest_artifact(manifest)
        decoded = decode_run_manifest_artifact(first)

        self.assertEqual(first, second)
        self.assertEqual(decoded, manifest)
        self.assertEqual(encode_run_manifest_artifact(decoded), first)
        self.assertEqual(decoded.manifest_sha256, hashlib.sha256(first).hexdigest())

    def test_changed_config_produces_distinct_identity_and_artifact(self) -> None:
        first = _manifest("a" * 64)
        second = _manifest("b" * 64)

        first_bytes = encode_run_manifest_artifact(first)
        second_bytes = encode_run_manifest_artifact(second)

        self.assertNotEqual(first.run_identity_sha256, second.run_identity_sha256)
        self.assertNotEqual(first_bytes, second_bytes)
        self.assertEqual(decode_run_manifest_artifact(second_bytes), second)

    def test_tampered_digest_is_rejected_without_echoing_payload(self) -> None:
        payload = json.loads(encode_run_manifest_artifact(_manifest()).decode("utf-8"))
        payload["run_identity_sha256"] = "0" * 64
        tampered = _canonical_bytes(payload)

        with self.assertRaisesRegex(V06ManifestArtifactError, "RUN_MANIFEST_ARTIFACT_TAMPERED") as error:
            decode_run_manifest_artifact(tampered)
        self.assertNotIn(tampered.decode("utf-8"), str(error.exception))

    def test_non_preparation_or_runnable_artifacts_are_rejected(self) -> None:
        original = json.loads(encode_run_manifest_artifact(_manifest()).decode("utf-8"))
        for field, value in (("runnable", True), ("preparation_status", "RUNNABLE")):
            with self.subTest(field=field):
                payload = dict(original)
                payload[field] = value
                with self.assertRaisesRegex(
                    V06ManifestArtifactError,
                    "RUN_MANIFEST_ARTIFACT_NOT_PREPARATION_ONLY",
                ):
                    decode_run_manifest_artifact(_canonical_bytes(payload))

    def test_missing_m6_references_remain_explicit_and_non_runnable(self) -> None:
        encoded = encode_run_manifest_artifact(_manifest())
        decoded = decode_run_manifest_artifact(encoded)

        self.assertEqual(decoded.preparation_status, "PREPARATION_ONLY")
        self.assertFalse(decoded.runnable)
        self.assertEqual(
            decoded.missing_m6_reference_kinds,
            ("frozen_m6_query_refs", "frozen_m6_evidence_refs"),
        )

    def test_unknown_payload_fields_and_duplicate_keys_are_rejected(self) -> None:
        payload = json.loads(encode_run_manifest_artifact(_manifest()).decode("utf-8"))
        payload["unexpected_metadata_ref"] = "synthetic-extra-ref-01"
        with self.assertRaisesRegex(V06ManifestArtifactError, "RUN_MANIFEST_ARTIFACT_SCHEMA_INVALID"):
            decode_run_manifest_artifact(_canonical_bytes(payload))

        duplicate_key = b'{"config_sha256":"a","config_sha256":"b"}'
        with self.assertRaisesRegex(V06ManifestArtifactError, "RUN_MANIFEST_ARTIFACT_INVALID"):
            decode_run_manifest_artifact(duplicate_key)

    def test_tampered_manifest_object_cannot_be_encoded(self) -> None:
        manifest = replace(_manifest(), runnable=True)

        with self.assertRaisesRegex(V06ManifestArtifactError, "RUN_MANIFEST_ARTIFACT_INVALID"):
            encode_run_manifest_artifact(manifest)


if __name__ == "__main__":
    unittest.main()
