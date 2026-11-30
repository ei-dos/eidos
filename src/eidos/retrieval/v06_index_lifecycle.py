"""Pure lifecycle preparation for conditional synthetic index generations.

This module models deterministic create/rebuild/delete-fence transitions in
memory. It is not PostgreSQL persistence, a query service, or an acceptance
implementation. Every returned state remains PREPARATION_ONLY and non-runnable.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
import hashlib
import json
from typing import Literal

from eidos.retrieval.v06_corpus import CORPUS_RECORD_SCHEMA_VERSION, CorpusRecord
from eidos.retrieval.v06_corpus_manifest import build_synthetic_corpus_manifest
from eidos.retrieval.v06_index_lineage import (
    IndexLineageSpec,
    build_index_lineage_manifest,
)
from eidos.retrieval.v06_synthetic_index import (
    SYNTHETIC_INDEX_SCHEMA_VERSION,
    SyntheticIndexBuild,
    _validate_previous_index,
    build_synthetic_index,
)


INDEX_LIFECYCLE_SCHEMA_VERSION = "eidos.v06.index-lifecycle.v1"
LifecycleStatus = Literal["PREPARATION_ONLY"]


class IndexLifecycleError(ValueError):
    """Content-free error for synthetic index lifecycle transitions."""

    def __init__(self, code: str) -> None:
        self.code = code
        super().__init__(code)


@dataclass(frozen=True, slots=True)
class SyntheticIndexLifecycleState:
    """Deterministic in-memory snapshot; no database or source text is stored."""

    schema_version: str
    preparation_status: LifecycleStatus
    runnable: Literal[False]
    active_index: SyntheticIndexBuild | None
    tombstoned_source_record_ids: tuple[str, ...]
    invalidated_index_identity_ids: tuple[str, ...]
    canonical_bytes: bytes
    manifest_sha256: str


@dataclass(frozen=True, slots=True)
class SyntheticIndexLifecycleTransition:
    """Transition summary suitable for deterministic synthetic checks only."""

    state: SyntheticIndexLifecycleState
    changed: bool
    removed_source_record_ids: tuple[str, ...]
    invalidated_index_identity_ids: tuple[str, ...]


def _canonical_bytes(value: object) -> bytes:
    return json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    ).encode("utf-8")


def _source_record_ids(index: SyntheticIndexBuild | None) -> set[str]:
    if index is None:
        return set()
    return {
        source.source_record_id
        for posting in index.postings
        for source in posting.sources
    }


def _state_payload(
    *,
    active_index: SyntheticIndexBuild | None,
    tombstones: tuple[str, ...],
    invalidated_ids: tuple[str, ...],
) -> dict[str, object]:
    return {
        "active_index_identity_id": (
            active_index.index_identity_id if active_index is not None else None
        ),
        "active_index_manifest_sha256": (
            active_index.manifest_sha256 if active_index is not None else None
        ),
        "candidate_status": "synthetic_conditional",
        "invalidated_index_identity_ids": list(invalidated_ids),
        "schema_version": INDEX_LIFECYCLE_SCHEMA_VERSION,
        "tombstoned_source_record_ids": list(tombstones),
    }


def _make_state(
    *,
    active_index: SyntheticIndexBuild | None,
    tombstones: tuple[str, ...],
    invalidated_ids: tuple[str, ...],
) -> SyntheticIndexLifecycleState:
    canonical_bytes = _canonical_bytes(
        _state_payload(
            active_index=active_index,
            tombstones=tombstones,
            invalidated_ids=invalidated_ids,
        )
    )
    return SyntheticIndexLifecycleState(
        schema_version=INDEX_LIFECYCLE_SCHEMA_VERSION,
        preparation_status="PREPARATION_ONLY",
        runnable=False,
        active_index=active_index,
        tombstoned_source_record_ids=tombstones,
        invalidated_index_identity_ids=invalidated_ids,
        canonical_bytes=canonical_bytes,
        manifest_sha256=hashlib.sha256(canonical_bytes).hexdigest(),
    )


def empty_synthetic_index_lifecycle() -> SyntheticIndexLifecycleState:
    """Return the deterministic empty preparation snapshot."""
    return _make_state(active_index=None, tombstones=(), invalidated_ids=())


def _validate_state(state: SyntheticIndexLifecycleState) -> None:
    if not isinstance(state, SyntheticIndexLifecycleState):
        raise IndexLifecycleError("PREVIOUS_LIFECYCLE_STATE_INVALID")
    if (
        state.schema_version != INDEX_LIFECYCLE_SCHEMA_VERSION
        or state.preparation_status != "PREPARATION_ONLY"
        or state.runnable is not False
        or tuple(sorted(set(state.tombstoned_source_record_ids)))
        != state.tombstoned_source_record_ids
        or tuple(sorted(set(state.invalidated_index_identity_ids)))
        != state.invalidated_index_identity_ids
    ):
        raise IndexLifecycleError("PREVIOUS_LIFECYCLE_STATE_INVALID")
    expected = _canonical_bytes(
        _state_payload(
            active_index=state.active_index,
            tombstones=state.tombstoned_source_record_ids,
            invalidated_ids=state.invalidated_index_identity_ids,
        )
    )
    if (
        state.canonical_bytes != expected
        or hashlib.sha256(expected).hexdigest() != state.manifest_sha256
        or (
            state.active_index is not None
            and (
                state.active_index.schema_version != SYNTHETIC_INDEX_SCHEMA_VERSION
                or state.active_index.preparation_status != "PREPARATION_ONLY"
                or state.active_index.runnable is not False
                or state.active_index.candidate_status != "synthetic_conditional"
                or hashlib.sha256(state.active_index.canonical_bytes).hexdigest()
                != state.active_index.manifest_sha256
            )
        )
    ):
        raise IndexLifecycleError("PREVIOUS_LIFECYCLE_STATE_INVALID")
    if state.active_index is not None:
        try:
            _validate_previous_index(state.active_index)
        except (AttributeError, TypeError, ValueError):
            raise IndexLifecycleError("PREVIOUS_LIFECYCLE_STATE_INVALID") from None


def advance_synthetic_index_lifecycle(
    previous: SyntheticIndexLifecycleState | None,
    records: tuple[CorpusRecord, ...],
    lineage_spec: IndexLineageSpec,
    *,
    delete_source_record_ids: tuple[str, ...] = (),
) -> SyntheticIndexLifecycleTransition:
    """Create/rebuild a synthetic index snapshot while enforcing deletion fences.

    Deleted source IDs are permanent tombstones in this in-memory model. A
    replay containing stale records is filtered before the corpus and lineage
    manifests are rebuilt, so it cannot restore those postings. An empty
    surviving corpus produces an empty active snapshot. This function does
    not persist state or demonstrate PostgreSQL transaction behavior.
    """
    if not isinstance(lineage_spec, IndexLineageSpec):
        raise IndexLifecycleError("INDEX_LINEAGE_SPEC_REQUIRED")
    try:
        records_value = tuple(records)
    except TypeError:
        raise IndexLifecycleError("CORPUS_RECORDS_INVALID") from None
    if any(
        not isinstance(record, CorpusRecord)
        or record.schema_version != CORPUS_RECORD_SCHEMA_VERSION
        or record.candidate_status != "synthetic_conditional"
        for record in records_value
    ):
        raise IndexLifecycleError("CORPUS_RECORDS_INVALID")
    if any(
        not isinstance(source_id, str) or not source_id
        for source_id in delete_source_record_ids
    ):
        raise IndexLifecycleError("DELETE_SOURCE_RECORD_IDS_INVALID")

    previous_state = previous if previous is not None else empty_synthetic_index_lifecycle()
    _validate_state(previous_state)
    tombstones = tuple(
        sorted(
            set(previous_state.tombstoned_source_record_ids)
            | set(delete_source_record_ids)
        )
    )
    tombstone_set = set(tombstones)
    surviving_records = tuple(
        record
        for record in records_value
        if record.source_locator.source_record_id not in tombstone_set
    )

    active_index: SyntheticIndexBuild | None = None
    if surviving_records:
        try:
            corpus_manifest = build_synthetic_corpus_manifest(surviving_records)
            updated_spec = replace(
                lineage_spec,
                corpus_manifest_sha256=corpus_manifest.sha256,
            )
            lineage = build_index_lineage_manifest(surviving_records, updated_spec)
            active_index = build_synthetic_index(
                surviving_records,
                corpus_manifest,
                lineage,
            )
        except (TypeError, ValueError):
            raise IndexLifecycleError("SYNTHETIC_INDEX_LIFECYCLE_INPUT_INVALID") from None

    invalidated = set(previous_state.invalidated_index_identity_ids)
    previous_active = previous_state.active_index
    if (
        previous_active is not None
        and (
            active_index is None
            or active_index.index_identity_id != previous_active.index_identity_id
        )
    ):
        invalidated.add(previous_active.index_identity_id)
    invalidated_ids = tuple(sorted(invalidated))
    next_state = _make_state(
        active_index=active_index,
        tombstones=tombstones,
        invalidated_ids=invalidated_ids,
    )
    previous_source_ids = _source_record_ids(previous_active)
    active_source_ids = _source_record_ids(active_index)
    return SyntheticIndexLifecycleTransition(
        state=next_state,
        changed=next_state.canonical_bytes != previous_state.canonical_bytes,
        removed_source_record_ids=tuple(sorted(previous_source_ids - active_source_ids)),
        invalidated_index_identity_ids=tuple(
            sorted(
                set(next_state.invalidated_index_identity_ids)
                - set(previous_state.invalidated_index_identity_ids)
            )
        ),
    )
