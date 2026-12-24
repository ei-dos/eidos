"""Test-only construction of pre-existing historical snapshot states for storage/read/deletion assertions. Never imported by EIDOS runtime or exposed as a validation entry point."""
from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import date
from hashlib import sha256
from typing import Sequence

from eidos.application.source_policy import E92_SOURCE_SHA256
from eidos.hlm import (
    CATALOG_VERSION,
    RESOLVER_VERSION,
    HLMResolution,
    resolve_fixture_candidate,
)
from eidos.hlm.resolver import resolve_native_catalog_utterance
from eidos.ingestion.parser import EvidenceSpan, IngestedMessage
from eidos.moonphase import Snapshot, aggregate_fixture, utc_bounds_for_local_dates
from eidos.pdm import Membership, Observation, Unassigned, observation_from_evidence
from eidos.pdm.crosswalk import (
    ALTERNATE_CROSSWALK_VERSION,
    ALTERNATE_MAP_VERSION,
    CROSSWALK_VERSION,
    MAP_VERSION,
    OBSERVATION_RULE_VERSION,
    CrosswalkProjection,
    project_fixture_crosswalk,
)
from eidos.storage import PostgresRepository
from eidos.storage.evidence import (
    StoredProjectionUnavailable,
    _rehydrate_stored_evidence,
)

_FIXTURE_SOURCE_ID = "synthetic:canonical-conversation"

_FIXTURE_SOURCE_DIGESTS = {
    "1": "cf931440ba044d7246b10a726f3fbad6ec98e092528e50f1ee5f4eb372242cc2",
    "2": "a23c5bccc02aadca70d751880e3307348ac8c30948f19747535c0528fb410f06",
}

_FIXTURE_SOURCE_KIND = "synthetic_fixture"

_SELECTION_VERSION = "pdm-selection:m2-fixture:v0.1.0"

_FIXTURE_EVIDENCE = {
    "E1": ("M1", "M1-P1", 0, 8, "1d28ff0ae2e57bbb181e1dd1157cf41d1c82ec17403d6a1e9bcf752d8eb46350"),
    "E2": ("M1", "M1-P1", 9, 25, "5f7a81bdbc1f31a58159d87f91b4071e792753e147412502614cdb90e944248b"),
    "E3": ("M2", "M2-P1", 0, 8, "1d28ff0ae2e57bbb181e1dd1157cf41d1c82ec17403d6a1e9bcf752d8eb46350"),
    "E4": ("M3", "M3-P1", 0, 3, "efd74d1b23b20a8832dbc931758efb4767593923e34eb9fd31d67a80736c91de"),
    "E5": ("M4", "M4-P1", 0, 8, "1d28ff0ae2e57bbb181e1dd1157cf41d1c82ec17403d6a1e9bcf752d8eb46350"),
}

@dataclass(frozen=True)
class StoredProjectionResult:
    """Raw-content-free result of the stored-source M4 projection."""

    request_id: str
    item_order: int
    import_id: str
    stored_snapshot_id: str
    content_snapshot_id: str
    project_replayed: bool
    snapshot_replayed: bool
    observation_count: int
    membership_count: int
    unassigned_count: int
    snapshot: Snapshot

@dataclass(frozen=True)
class StoredPdmSnapshotResult:
    """A date-range snapshot computed from the existing stored PDM projection."""

    request_id: str
    item_order: int
    import_id: str
    stored_snapshot_id: str
    replayed: bool
    snapshot: Snapshot

@dataclass(frozen=True)
class ActivePdmSnapshotResult:
    """Stored snapshot bound to one active alias set and selection generation."""

    aliases: tuple[tuple[str, int, str], ...]
    generation: int
    stored_snapshot_id: str
    replayed: bool
    observation_count: int
    membership_count: int
    unassigned_count: int
    snapshot: Snapshot

class InvalidSnapshotSelection(ValueError):
    """The requested inclusive local date range cannot form a valid UTC interval."""

def _matches_fixture_evidence(
    evidence_id: str, span: EvidenceSpan, message: IngestedMessage, source_is_fixture: bool
) -> bool:
    expected = _FIXTURE_EVIDENCE.get(evidence_id)
    return bool(
        source_is_fixture
        and expected
        == (
            span.source_message_id,
            span.content_part_id,
            span.start,
            span.end,
            span.sha256_utf8,
        )
        and message.role == "user"
    )

def _is_pinned_fixture_source(source_id: str, source_revision: str, source_digest: str) -> bool:
    return (
        isinstance(source_id, str)
        and isinstance(source_revision, str)
        and isinstance(source_digest, str)
        and source_id == _FIXTURE_SOURCE_ID
        and _FIXTURE_SOURCE_DIGESTS.get(source_revision) == source_digest
    )

def _unsupported_resolution(
    evidence_id: str, source_id: str, source_revision: str, source_digest: str, span: EvidenceSpan
) -> HLMResolution:
    identity = "\0".join(
        (
            source_id,
            source_revision,
            source_digest,
            evidence_id,
            span.source_message_id,
            span.content_part_id,
            str(span.start),
            str(span.end),
            span.sha256_utf8,
        )
    )
    identity_digest = sha256(identity.encode("utf-8")).hexdigest()
    return HLMResolution(
        resolution_id=f"hlm-resolution:{RESOLVER_VERSION}:unsupported:{identity_digest}",
        evidence_id=evidence_id,
        catalog_version=CATALOG_VERSION,
        resolver_version=RESOLVER_VERSION,
        decision="abstain",
        concept_id=None,
        candidate_ids=(),
        reason_code="unsupported",
        confidence=None,
    )

def seed_historical_snapshot(
    repository: PostgresRepository,
    *,
    tenant_id: str,
    request_id: str,
    item_order: int,
    start_date: date,
    end_date: date,
    timezone_name: str,
) -> StoredProjectionResult:
    """Construct historical synthetic rows solely to test stored snapshot access and deletion."""
    request = repository.get_request(tenant_id, request_id)
    if request is None or request["request"]["status"] != "completed":
        raise ValueError("projection requires an active completed request")
    item = next((row for row in request["items"] if row["item_order"] == item_order), None)
    if item is None or item["item_status"] != "accepted" or item["import_id"] is None:
        raise ValueError("projection requires an accepted request item")

    stored = repository.get_request_import(tenant_id, request_id, item_order)
    if stored is None:
        raise ValueError("completed request item has no active stored import")
    imported = stored["import"]
    source_id = imported["source_id"]
    source_revision = imported["source_revision"]
    source_digest = imported["source_sha256"]
    import_id = imported["import_id"]
    if source_digest == E92_SOURCE_SHA256 or item.get("source_sha256") == E92_SOURCE_SHA256:
        raise StoredProjectionUnavailable("use current native selection projection")
    if (
        item["import_id"] != import_id
        or item["source_id"] != source_id
        or item["source_revision"] != source_revision
        or item["source_sha256"] != source_digest
    ):
        raise ValueError("stored request item identity conflicts with its active import")

    if source_id == _FIXTURE_SOURCE_ID and not _is_pinned_fixture_source(source_id, source_revision, source_digest):
        raise ValueError("synthetic fixture source revision is not pinned")
    source_is_fixture = (
        imported["source_kind"] == _FIXTURE_SOURCE_KIND
        and _is_pinned_fixture_source(source_id, source_revision, source_digest)
    )
    source_is_native = imported["source_kind"] == "person_provided"
    messages, spans = _rehydrate_stored_evidence(stored)
    observations: list[Observation] = []
    for evidence_id, span in sorted(spans.items()):
        message = messages[span.source_message_id]
        if message.role != "user" or (source_is_fixture and evidence_id == "E6"):
            continue
        is_fixture_evidence = _matches_fixture_evidence(
            evidence_id, span, message, source_is_fixture
        )
        is_native_evidence = source_is_native and evidence_id.startswith("native-evidence:")

        def resolver(candidate_id: str, role: str) -> HLMResolution:
            if candidate_id == evidence_id and is_fixture_evidence:
                result = resolve_fixture_candidate(candidate_id, role)
                if isinstance(result, HLMResolution):
                    return result
            if candidate_id == evidence_id and is_native_evidence:
                result = resolve_native_catalog_utterance(candidate_id, role, span.text)
                if isinstance(result, HLMResolution):
                    return result
            return _unsupported_resolution(
                candidate_id, source_id, source_revision, source_digest, span
            )

        observation = observation_from_evidence(
            message,
            span,
            observation_id=f"pdm-observation:{evidence_id}",
            observation_type="direct_user",
            observation_version=OBSERVATION_RULE_VERSION,
            source_id=source_id,
            source_revision=source_revision,
            resolver=resolver,
        )
        if observation is not None:
            observations.append(observation)

    projection = project_fixture_crosswalk(observations)
    start_utc, end_utc = utc_bounds_for_local_dates(start_date, end_date, timezone_name)
    snapshot = aggregate_fixture(
        projection.observations,
        projection.memberships,
        projection.unassigned,
        selection_version=_SELECTION_VERSION,
        start_utc=start_utc,
        end_utc=end_utc,
        timezone_name=timezone_name,
    )
    persisted = repository.persist_pdm_projection(
        tenant_id,
        import_id,
        projection,
        map_version=MAP_VERSION,
        crosswalk_version=CROSSWALK_VERSION,
    )
    saved = repository.persist_moonphase_snapshot(
        tenant_id, snapshot, [(request_id, item_order)]
    )
    readback = repository.get_moonphase_snapshot(
        tenant_id, saved.stored_snapshot_id, request_id, item_order
    )
    if readback != snapshot:
        raise RuntimeError("persisted snapshot failed active readback")
    return StoredProjectionResult(
        request_id=request_id,
        item_order=item_order,
        import_id=str(import_id),
        stored_snapshot_id=saved.stored_snapshot_id,
        content_snapshot_id=snapshot.snapshot_id,
        project_replayed=persisted.replayed,
        snapshot_replayed=saved.replayed,
        observation_count=len(projection.observations),
        membership_count=len(projection.memberships),
        unassigned_count=len(projection.unassigned),
        snapshot=readback,
    )

def _merge_shared_stored_projections(
    projections: Sequence[CrosswalkProjection],
) -> tuple[tuple[Observation, ...], tuple[Membership, ...], tuple[Unassigned, ...]]:
    """Merge repeated source lineage, failing closed on any identity conflict."""
    observations_by_lineage = {}
    lineage_by_observation_id = {}
    memberships_by_observation: dict[str, set[Membership]] = {}
    unassigned_by_observation: dict[str, set[str]] = {}

    for projection in projections:
        local_ids = {item.observation_id for item in projection.observations}
        if len(local_ids) != len(projection.observations):
            raise StoredProjectionUnavailable("conflicting shared stored projection")
        for item in projection.observations:
            lineage = (
                item.source_id,
                item.evidence_id,
                item.source_message_id,
                item.content_part_id,
                item.evidence_start,
                item.evidence_end,
                item.evidence_sha256_utf8,
            )
            previous = observations_by_lineage.get(lineage)
            if previous is not None and replace(previous, source_revision=item.source_revision) != item:
                raise StoredProjectionUnavailable("conflicting shared stored projection")
            previous_lineage = lineage_by_observation_id.get(item.observation_id)
            if previous_lineage is not None and previous_lineage != lineage:
                raise StoredProjectionUnavailable("conflicting shared stored projection")
            observations_by_lineage[lineage] = item
            lineage_by_observation_id[item.observation_id] = lineage

        for item in projection.memberships:
            memberships_by_observation.setdefault(item.observation_id, set()).add(item)
        for item in projection.unassigned:
            unassigned_by_observation.setdefault(item.observation_id, set()).add(item.reason)

    if any(len(reasons) != 1 for reasons in unassigned_by_observation.values()):
        raise StoredProjectionUnavailable("conflicting shared stored projection")
    if set(memberships_by_observation) & set(unassigned_by_observation):
        raise StoredProjectionUnavailable("conflicting shared stored projection")
    if any(len(rows) > 1 for rows in memberships_by_observation.values()):
        raise StoredProjectionUnavailable("conflicting shared stored projection")

    observations = tuple(sorted(observations_by_lineage.values(), key=lambda item: item.evidence_id))
    memberships = tuple(sorted(
        (item for rows in memberships_by_observation.values() for item in rows),
        key=lambda item: (item.observation_id, item.slot_id),
    ))
    unassigned = tuple(sorted((
        Unassigned(observation_id=observation_id, reason=next(iter(reasons)))
        for observation_id, reasons in unassigned_by_observation.items()
    ), key=lambda item: item.observation_id))
    return observations, memberships, unassigned

def seed_historical_selection(repository, *, tenant_id, start_date, end_date, timezone_name, fixture_mode="v0.1.0"):
    selection = repository.get_active_import_selection(tenant_id)
    if selection is None or not selection.aliases:
        raise StoredProjectionUnavailable("no stored test selection")
    aliases = tuple(sorted((request_id, order, str(import_id)) for request_id, order, import_id in selection.aliases))
    projections = []
    for request_id, order, import_id in selection.aliases:
        projection = repository.get_pdm_projection(tenant_id, import_id)
        if projection is None:
            raise StoredProjectionUnavailable("missing test fixture projection")
        if fixture_mode == "v0.2.0":
            projection = project_fixture_crosswalk(projection.observations, fixture_mode=fixture_mode)
            repository.persist_pdm_projection(tenant_id, import_id, projection,
                map_version=ALTERNATE_MAP_VERSION, crosswalk_version=ALTERNATE_CROSSWALK_VERSION)
        projections.append(projection)
    observations, memberships, unassigned = _merge_shared_stored_projections(projections)
    start_utc, end_utc = utc_bounds_for_local_dates(start_date, end_date, timezone_name)
    snapshot = aggregate_fixture(observations, memberships, unassigned,
        selection_version=_SELECTION_VERSION, start_utc=start_utc, end_utc=end_utc,
        timezone_name=timezone_name, fixture_mode=fixture_mode)
    saved = repository.persist_moonphase_snapshot(tenant_id, snapshot, [(r, o) for r, o, _ in aliases])
    readback = repository.get_moonphase_snapshot(tenant_id, saved.stored_snapshot_id, aliases[0][0], aliases[0][1])
    assert readback == snapshot
    return ActivePdmSnapshotResult(aliases, selection.generation, saved.stored_snapshot_id, saved.replayed,
        len(observations), len(memberships), len(unassigned), readback)


def seed_historical_period(repository, *, tenant_id, request_id, item_order, start_date, end_date, timezone_name):
    stored = repository.get_request_import(tenant_id, request_id, item_order)
    if stored is None or stored["import"]["source_kind"] != _FIXTURE_SOURCE_KIND:
        raise StoredProjectionUnavailable("missing stored fixture")
    imported = stored["import"]
    projection = repository.get_pdm_projection(tenant_id, imported["import_id"])
    assert projection is not None
    start_utc, end_utc = utc_bounds_for_local_dates(start_date, end_date, timezone_name)
    snapshot = aggregate_fixture(projection.observations, projection.memberships, projection.unassigned,
        selection_version=_SELECTION_VERSION, start_utc=start_utc, end_utc=end_utc, timezone_name=timezone_name)
    result = repository.persist_moonphase_snapshot(tenant_id, snapshot, [(request_id, item_order)])
    readback = repository.get_moonphase_snapshot(tenant_id, result.stored_snapshot_id, request_id, item_order)
    assert readback == snapshot
    return StoredPdmSnapshotResult(request_id, item_order, str(imported["import_id"]),
        result.stored_snapshot_id, result.replayed, readback)
