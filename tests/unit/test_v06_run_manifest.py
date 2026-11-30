from __future__ import annotations

from dataclasses import replace
import unittest

from eidos.retrieval.v06_run_manifest import (
    RUN_MANIFEST_SCHEMA_VERSION,
    RunManifestSpec,
    V06RunManifestError,
    build_run_manifest,
    rebuild_run_manifest,
)


def _pinned_version_refs() -> dict[str, str]:
    return {
        "source_release_ref": "source-release-v1",
        "index_version_ref": "index-v1",
        "model_version_ref": "model-v1",
        "config_version_ref": "config-v1",
        "evaluator_version_ref": "evaluator-v1",
    }


class V06RunManifestTests(unittest.TestCase):
    def test_same_metadata_has_stable_identity_and_canonical_manifest(self) -> None:
        spec = RunManifestSpec(
            config_sha256="a" * 64,
            **_pinned_version_refs(),
            source_refs=("source-ref-01",),
            source_time_refs=("time-ref-01",),
            frozen_m6_query_refs=("query-ref-01",),
            frozen_m6_evidence_refs=("evidence-ref-01",),
        )

        first = build_run_manifest(spec)
        second = build_run_manifest(spec)
        rebuild = rebuild_run_manifest(first, spec)

        self.assertEqual(first.schema_version, RUN_MANIFEST_SCHEMA_VERSION)
        self.assertEqual(first.run_identity_sha256, second.run_identity_sha256)
        self.assertEqual(first.manifest_sha256, second.manifest_sha256)
        self.assertEqual(first.canonical_bytes, second.canonical_bytes)
        self.assertFalse(rebuild.changed)
        self.assertEqual(rebuild.manifest, first)

    def test_changed_configuration_gets_a_distinct_identity(self) -> None:
        original_spec = RunManifestSpec(
            config_sha256="a" * 64,
            **_pinned_version_refs(),
            source_refs=("source-ref-01",),
            source_time_refs=("time-ref-01",),
            frozen_m6_query_refs=("query-ref-01",),
            frozen_m6_evidence_refs=("evidence-ref-01",),
        )
        original = build_run_manifest(original_spec)
        changed_spec = replace(original_spec, config_sha256="b" * 64)
        rebuild = rebuild_run_manifest(original, changed_spec)

        self.assertTrue(rebuild.changed)
        self.assertNotEqual(original.run_identity_sha256, rebuild.manifest.run_identity_sha256)
        self.assertNotEqual(original.manifest_sha256, rebuild.manifest.manifest_sha256)

    def test_reference_namespaces_remain_distinct_opaque_values(self) -> None:
        manifest = build_run_manifest(RunManifestSpec(
            config_sha256="c" * 64,
            **_pinned_version_refs(),
            source_refs=("same-opaque-id",),
            source_time_refs=("same-opaque-id",),
            frozen_m6_query_refs=("query-opaque-id",),
            frozen_m6_evidence_refs=("same-opaque-id",),
        ))

        self.assertEqual(manifest.source_refs, ("same-opaque-id",))
        self.assertEqual(manifest.source_time_refs, ("same-opaque-id",))
        self.assertEqual(manifest.frozen_m6_evidence_refs, ("same-opaque-id",))
        self.assertEqual(manifest.frozen_m6_query_refs, ("query-opaque-id",))
        self.assertEqual(manifest.source_release_ref, "source-release-v1")
        self.assertEqual(manifest.index_version_ref, "index-v1")
        self.assertEqual(manifest.model_version_ref, "model-v1")
        self.assertEqual(manifest.config_version_ref, "config-v1")
        self.assertEqual(manifest.evaluator_version_ref, "evaluator-v1")
        self.assertIn(b'"source_refs":["same-opaque-id"]', manifest.canonical_bytes)
        self.assertIn(b'"source_time_refs":["same-opaque-id"]', manifest.canonical_bytes)
        self.assertIn(b'"frozen_m6_evidence_refs":["same-opaque-id"]', manifest.canonical_bytes)
        for field, value in _pinned_version_refs().items():
            self.assertIn(f'"{field}":"{value}"'.encode(), manifest.canonical_bytes)

    def test_config_digest_does_not_substitute_for_named_config_version(self) -> None:
        manifest = build_run_manifest(RunManifestSpec(config_sha256="c" * 64))

        self.assertEqual(manifest.config_sha256, "c" * 64)
        self.assertIsNone(manifest.config_version_ref)
        self.assertIn("config_version_ref", manifest.missing_version_reference_kinds)

    def test_each_named_version_reference_contributes_to_identity(self) -> None:
        spec = RunManifestSpec(
            config_sha256="c" * 64,
            **_pinned_version_refs(),
        )
        original = build_run_manifest(spec)

        for field in _pinned_version_refs():
            with self.subTest(field=field):
                changed = build_run_manifest(replace(spec, **{field: f"{field}-next"}))
                self.assertNotEqual(original.run_identity_sha256, changed.run_identity_sha256)

    def test_absent_source_index_model_config_and_evaluator_refs_are_explicit(self) -> None:
        manifest = build_run_manifest(RunManifestSpec(config_sha256="c" * 64))

        self.assertEqual(
            manifest.missing_version_reference_kinds,
            (
                "source_release_ref",
                "index_version_ref",
                "model_version_ref",
                "config_version_ref",
                "evaluator_version_ref",
            ),
        )

    def test_invalid_named_version_reference_fails_closed(self) -> None:
        with self.assertRaisesRegex(V06RunManifestError, "RUN_VERSION_REFERENCE_INVALID"):
            RunManifestSpec(config_sha256="f" * 64, index_version_ref=" ")

    def test_missing_frozen_m6_refs_are_preparation_only_and_non_runnable(self) -> None:
        manifest = build_run_manifest(RunManifestSpec(
            config_sha256="d" * 64,
            **_pinned_version_refs(),
            source_refs=("source-ref-01",),
            source_time_refs=("time-ref-01",),
        ))

        self.assertEqual(manifest.preparation_status, "PREPARATION_ONLY")
        self.assertFalse(manifest.runnable)
        self.assertEqual(
            manifest.missing_m6_reference_kinds,
            ("frozen_m6_query_refs", "frozen_m6_evidence_refs"),
        )

    def test_complete_reference_metadata_still_does_not_enable_execution(self) -> None:
        manifest = build_run_manifest(RunManifestSpec(
            config_sha256="e" * 64,
            **_pinned_version_refs(),
            frozen_m6_query_refs=("query-ref-01",),
            frozen_m6_evidence_refs=("evidence-ref-01",),
        ))

        self.assertEqual(manifest.preparation_status, "PREPARATION_ONLY")
        self.assertFalse(manifest.runnable)
        self.assertEqual(manifest.missing_m6_reference_kinds, ())

    def test_invalid_config_digest_and_reference_values_fail_without_echo(self) -> None:
        with self.assertRaisesRegex(V06RunManifestError, "RUN_CONFIG_CHECKSUM_INVALID"):
            RunManifestSpec(config_sha256="not-a-digest")
        with self.assertRaisesRegex(V06RunManifestError, "RUN_REFERENCE_INVALID"):
            RunManifestSpec(config_sha256="f" * 64, source_refs=("  ",))
        with self.assertRaisesRegex(V06RunManifestError, "RUN_REFERENCE_LIST_INVALID"):
            RunManifestSpec(config_sha256="f" * 64, source_refs="source-ref")  # type: ignore[arg-type]

    def test_invalid_previous_manifest_cannot_be_used_for_rebuild(self) -> None:
        original = build_run_manifest(RunManifestSpec(
            config_sha256="a" * 64,
            **_pinned_version_refs(),
        ))
        tampered = replace(original, run_identity_sha256="0" * 64)

        with self.assertRaisesRegex(V06RunManifestError, "PREVIOUS_RUN_MANIFEST_INVALID"):
            rebuild_run_manifest(tampered, RunManifestSpec(
                config_sha256="a" * 64,
                **_pinned_version_refs(),
            ))


if __name__ == "__main__":
    unittest.main()
