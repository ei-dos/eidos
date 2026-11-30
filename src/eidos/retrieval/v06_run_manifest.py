"""Deterministic, metadata-only identity for v0.6 harness preparation.

This contract records opaque references and a configuration digest only. It
does not load a corpus, execute queries, produce judgments, or evaluate M6.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
import hashlib
import json
import re
from typing import Literal


RUN_MANIFEST_SCHEMA_VERSION = "eidos.v06.run-manifest.v1"
PreparationStatus = Literal["PREPARATION_ONLY"]
_SHA256_PATTERN = re.compile(r"[0-9a-f]{64}\Z")


class V06RunManifestError(ValueError):
    """Content-free validation error for preparation metadata."""

    def __init__(self, code: str) -> None:
        self.code = code
        super().__init__(code)


@dataclass(frozen=True, slots=True)
class RunManifestSpec:
    """Immutable input metadata; reference IDs remain opaque and separate."""

    config_sha256: str
    source_release_ref: str | None = None
    index_version_ref: str | None = None
    model_version_ref: str | None = None
    config_version_ref: str | None = None
    evaluator_version_ref: str | None = None
    source_refs: tuple[str, ...] = ()
    source_time_refs: tuple[str, ...] = ()
    frozen_m6_query_refs: tuple[str, ...] = ()
    frozen_m6_evidence_refs: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if not isinstance(self.config_sha256, str) or not _SHA256_PATTERN.fullmatch(self.config_sha256):
            raise V06RunManifestError("RUN_CONFIG_CHECKSUM_INVALID")
        for field in (
            "source_release_ref", "index_version_ref", "model_version_ref",
            "config_version_ref", "evaluator_version_ref",
        ):
            value = getattr(self, field)
            if value is not None and (not isinstance(value, str) or not value.strip()):
                raise V06RunManifestError("RUN_VERSION_REFERENCE_INVALID")
        for field in (
            "source_refs", "source_time_refs", "frozen_m6_query_refs",
            "frozen_m6_evidence_refs",
        ):
            value = getattr(self, field)
            if not isinstance(value, tuple):
                raise V06RunManifestError("RUN_REFERENCE_LIST_INVALID")
            _reference_tuple(value)


@dataclass(frozen=True, slots=True)
class RunManifest:
    """Canonical non-runnable identity, with reference namespaces preserved."""

    schema_version: str
    preparation_status: PreparationStatus
    runnable: bool
    run_identity_sha256: str
    config_sha256: str
    source_release_ref: str | None
    index_version_ref: str | None
    model_version_ref: str | None
    config_version_ref: str | None
    evaluator_version_ref: str | None
    source_refs: tuple[str, ...]
    source_time_refs: tuple[str, ...]
    frozen_m6_query_refs: tuple[str, ...]
    frozen_m6_evidence_refs: tuple[str, ...]
    missing_version_reference_kinds: tuple[str, ...]
    missing_m6_reference_kinds: tuple[str, ...]
    canonical_bytes: bytes
    manifest_sha256: str


@dataclass(frozen=True, slots=True)
class RunManifestRebuild:
    """In-memory rebuild comparison; it does not persist or execute a run."""

    manifest: RunManifest
    changed: bool
    previous_run_identity_sha256: str


def build_run_manifest(spec: RunManifestSpec) -> RunManifest:
    """Build a stable preparation identity from digests and opaque IDs.

    Query/evidence reference absence is represented as a preparation blocker.
    Even complete reference metadata remains non-runnable in this module.
    """
    if not isinstance(spec, RunManifestSpec):
        raise V06RunManifestError("RUN_MANIFEST_SPEC_REQUIRED")

    config_sha256 = spec.config_sha256
    source_refs_value = _reference_tuple(spec.source_refs)
    source_time_refs_value = _reference_tuple(spec.source_time_refs)
    query_refs_value = _reference_tuple(spec.frozen_m6_query_refs)
    evidence_refs_value = _reference_tuple(spec.frozen_m6_evidence_refs)

    identity_payload = {
        "schema_version": RUN_MANIFEST_SCHEMA_VERSION,
        "config_sha256": config_sha256,
        "source_release_ref": spec.source_release_ref,
        "index_version_ref": spec.index_version_ref,
        "model_version_ref": spec.model_version_ref,
        "config_version_ref": spec.config_version_ref,
        "evaluator_version_ref": spec.evaluator_version_ref,
        "source_refs": list(source_refs_value),
        "source_time_refs": list(source_time_refs_value),
        "frozen_m6_query_refs": list(query_refs_value),
        "frozen_m6_evidence_refs": list(evidence_refs_value),
    }
    identity_bytes = _canonical_bytes(identity_payload)
    identity_sha256 = hashlib.sha256(identity_bytes).hexdigest()
    missing_versions = tuple(
        field for field in (
            "source_release_ref", "index_version_ref", "model_version_ref",
            "config_version_ref", "evaluator_version_ref",
        )
        if getattr(spec, field) is None
    )
    missing = tuple(
        kind for kind, refs in (
            ("frozen_m6_query_refs", query_refs_value),
            ("frozen_m6_evidence_refs", evidence_refs_value),
        )
        if not refs
    )
    manifest_payload = {
        **identity_payload,
        "run_identity_sha256": identity_sha256,
        "preparation_status": "PREPARATION_ONLY",
        "runnable": False,
        "missing_version_reference_kinds": list(missing_versions),
        "missing_m6_reference_kinds": list(missing),
    }
    canonical_bytes = _canonical_bytes(manifest_payload)
    return RunManifest(
        schema_version=RUN_MANIFEST_SCHEMA_VERSION,
        preparation_status="PREPARATION_ONLY",
        runnable=False,
        run_identity_sha256=identity_sha256,
        config_sha256=config_sha256,
        source_release_ref=spec.source_release_ref,
        index_version_ref=spec.index_version_ref,
        model_version_ref=spec.model_version_ref,
        config_version_ref=spec.config_version_ref,
        evaluator_version_ref=spec.evaluator_version_ref,
        source_refs=source_refs_value,
        source_time_refs=source_time_refs_value,
        frozen_m6_query_refs=query_refs_value,
        frozen_m6_evidence_refs=evidence_refs_value,
        missing_version_reference_kinds=missing_versions,
        missing_m6_reference_kinds=missing,
        canonical_bytes=canonical_bytes,
        manifest_sha256=hashlib.sha256(canonical_bytes).hexdigest(),
    )


def rebuild_run_manifest(previous: RunManifest, spec: RunManifestSpec) -> RunManifestRebuild:
    """Rebuild in memory and report whether identity changed from a prior value."""
    if not isinstance(previous, RunManifest):
        raise V06RunManifestError("PREVIOUS_RUN_MANIFEST_INVALID")
    expected_previous = build_run_manifest(RunManifestSpec(
        config_sha256=previous.config_sha256,
        source_release_ref=previous.source_release_ref,
        index_version_ref=previous.index_version_ref,
        model_version_ref=previous.model_version_ref,
        config_version_ref=previous.config_version_ref,
        evaluator_version_ref=previous.evaluator_version_ref,
        source_refs=previous.source_refs,
        source_time_refs=previous.source_time_refs,
        frozen_m6_query_refs=previous.frozen_m6_query_refs,
        frozen_m6_evidence_refs=previous.frozen_m6_evidence_refs,
    ))
    if previous != expected_previous:
        raise V06RunManifestError("PREVIOUS_RUN_MANIFEST_INVALID")
    manifest = build_run_manifest(spec)
    return RunManifestRebuild(
        manifest=manifest,
        changed=manifest.run_identity_sha256 != previous.run_identity_sha256,
        previous_run_identity_sha256=previous.run_identity_sha256,
    )


def _reference_tuple(values: Sequence[str]) -> tuple[str, ...]:
    if not isinstance(values, Sequence) or isinstance(values, (str, bytes, bytearray)):
        raise V06RunManifestError("RUN_REFERENCE_LIST_INVALID")
    references = tuple(values)
    if any(not isinstance(reference, str) or not reference.strip() for reference in references):
        raise V06RunManifestError("RUN_REFERENCE_INVALID")
    return references


def _canonical_bytes(value: object) -> bytes:
    return json.dumps(
        value,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=True,
        allow_nan=False,
    ).encode("utf-8")
