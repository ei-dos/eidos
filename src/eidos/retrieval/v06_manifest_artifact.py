"""Canonical in-memory encoding for non-runnable v0.6 RunManifest values."""

from __future__ import annotations

from collections.abc import Mapping
import json
from typing import Any

from eidos.retrieval.v06_run_manifest import (
    RUN_MANIFEST_SCHEMA_VERSION,
    RunManifest,
    RunManifestSpec,
    V06RunManifestError,
    build_run_manifest,
)


_ARTIFACT_FIELDS = frozenset({
    "schema_version",
    "config_sha256",
    "source_release_ref",
    "index_version_ref",
    "model_version_ref",
    "config_version_ref",
    "evaluator_version_ref",
    "source_refs",
    "source_time_refs",
    "frozen_m6_query_refs",
    "frozen_m6_evidence_refs",
    "run_identity_sha256",
    "preparation_status",
    "runnable",
    "missing_version_reference_kinds",
    "missing_m6_reference_kinds",
})


class V06ManifestArtifactError(ValueError):
    """Content-free artifact encoding or decoding failure."""

    def __init__(self, code: str) -> None:
        self.code = code
        super().__init__(code)


def encode_run_manifest_artifact(manifest: RunManifest) -> bytes:
    """Return canonical bytes after verifying a preparation-only manifest."""
    expected = _rebuild_expected(manifest)
    if manifest != expected:
        raise V06ManifestArtifactError("RUN_MANIFEST_ARTIFACT_INVALID")
    return expected.canonical_bytes


def decode_run_manifest_artifact(payload: bytes) -> RunManifest:
    """Decode canonical metadata bytes; reject malformed or runnable payloads."""
    if not isinstance(payload, bytes):
        raise V06ManifestArtifactError("RUN_MANIFEST_ARTIFACT_BYTES_REQUIRED")
    try:
        decoded = json.loads(
            payload.decode("utf-8"),
            object_pairs_hook=_unique_object,
            parse_constant=_reject_constant,
        )
    except (UnicodeError, json.JSONDecodeError, ValueError):
        raise V06ManifestArtifactError("RUN_MANIFEST_ARTIFACT_INVALID") from None
    if not isinstance(decoded, dict) or set(decoded) != _ARTIFACT_FIELDS:
        raise V06ManifestArtifactError("RUN_MANIFEST_ARTIFACT_SCHEMA_INVALID")
    if (
        decoded.get("schema_version") != RUN_MANIFEST_SCHEMA_VERSION
        or decoded.get("preparation_status") != "PREPARATION_ONLY"
        or decoded.get("runnable") is not False
    ):
        raise V06ManifestArtifactError("RUN_MANIFEST_ARTIFACT_NOT_PREPARATION_ONLY")
    if _canonical_bytes(decoded) != payload:
        raise V06ManifestArtifactError("RUN_MANIFEST_ARTIFACT_NOT_CANONICAL")

    try:
        spec = RunManifestSpec(
            config_sha256=decoded["config_sha256"],
            source_release_ref=decoded["source_release_ref"],
            index_version_ref=decoded["index_version_ref"],
            model_version_ref=decoded["model_version_ref"],
            config_version_ref=decoded["config_version_ref"],
            evaluator_version_ref=decoded["evaluator_version_ref"],
            source_refs=tuple(_string_list(decoded["source_refs"])),
            source_time_refs=tuple(_string_list(decoded["source_time_refs"])),
            frozen_m6_query_refs=tuple(_string_list(decoded["frozen_m6_query_refs"])),
            frozen_m6_evidence_refs=tuple(_string_list(decoded["frozen_m6_evidence_refs"])),
        )
        manifest = build_run_manifest(spec)
    except (TypeError, V06RunManifestError):
        raise V06ManifestArtifactError("RUN_MANIFEST_ARTIFACT_INVALID") from None
    if manifest.canonical_bytes != payload:
        raise V06ManifestArtifactError("RUN_MANIFEST_ARTIFACT_TAMPERED")
    return manifest


def _rebuild_expected(manifest: RunManifest) -> RunManifest:
    if not isinstance(manifest, RunManifest):
        raise V06ManifestArtifactError("RUN_MANIFEST_REQUIRED")
    try:
        spec = RunManifestSpec(
            config_sha256=manifest.config_sha256,
            source_release_ref=manifest.source_release_ref,
            index_version_ref=manifest.index_version_ref,
            model_version_ref=manifest.model_version_ref,
            config_version_ref=manifest.config_version_ref,
            evaluator_version_ref=manifest.evaluator_version_ref,
            source_refs=manifest.source_refs,
            source_time_refs=manifest.source_time_refs,
            frozen_m6_query_refs=manifest.frozen_m6_query_refs,
            frozen_m6_evidence_refs=manifest.frozen_m6_evidence_refs,
        )
        return build_run_manifest(spec)
    except (TypeError, V06RunManifestError):
        raise V06ManifestArtifactError("RUN_MANIFEST_ARTIFACT_INVALID") from None


def _string_list(value: Any) -> list[str]:
    if not isinstance(value, list) or any(not isinstance(item, str) for item in value):
        raise TypeError("REFERENCE_LIST_INVALID")
    return value


def _unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("DUPLICATE_ARTIFACT_KEY")
        result[key] = value
    return result


def _reject_constant(_value: str) -> None:
    raise ValueError("ARTIFACT_CONSTANT_INVALID")


def _canonical_bytes(value: Mapping[str, Any]) -> bytes:
    return json.dumps(
        value,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=True,
        allow_nan=False,
    ).encode("utf-8")
