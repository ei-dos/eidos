"""Canonical selected-native HLM/PDM/Moonphase orchestration."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from collections.abc import Callable
from uuid import UUID

from sqlalchemy import Engine

from eidos.application.source_policy import (
    _approved_synthetic_manifest,
    is_authorized_native_source,
)
from eidos.application.owner_local_rights import (
    OwnerLocalGrant,
    owner_local_operation_allowed,
)
from eidos.hlm.embedding import MODEL_REVISION, EmbeddingModel
from eidos.hlm.resolver import EvidenceContext, resolve_catalog_statement
from eidos.moonphase import Snapshot
from eidos.moonphase.aggregate import aggregate_approved
from eidos.paths import ONTOLOGY_CATALOG_ROOT
from eidos.pdm.approved_bridge import ApprovedMeaningHit
from eidos.pdm.catalog_matching import (
    CATALOG_CROSSWALK_VERSION, CATALOG_OBSERVATION_VERSION,
    CATALOG_SELECTION_VERSION, project_catalog,
)
from eidos.pdm.domain import observation_from_evidence
from eidos.pdm.meaning_catalog import load_approved_catalog
from eidos.storage import PostgresRepository
from eidos.storage.evidence import (
    StoredProjectionUnavailable,
    _rehydrate_stored_evidence,
    _validate_native_selection,
)
from eidos.storage.meaning_vectors import search_approved_meaning_vectors

@dataclass(frozen=True)
class NativeProjectionResult:
    """Persisted, read-back snapshot for the current visible native selection."""

    stored_snapshot_id: str
    replayed: bool
    snapshot: Snapshot

def _search_approved_meanings(meaning_vector_engine: Engine, query_vector):
    """Search the existing approved Qwen/pgvector catalog without rescaling scores."""
    return search_approved_meaning_vectors(meaning_vector_engine, query_vector, top_k=100)


def _project_verified_native_import(
    repository: PostgresRepository,
    *,
    tenant_id: str,
    request_id: str,
    item_order: int,
    selected_import_id: str,
    selected_item: dict,
    source_id: str,
    source_revision: str,
    source_sha256: str,
    catalog,
    meanings_by_id: dict,
    embedding: EmbeddingModel,
    meaning_vector_engine: Engine,
    rights_are_current: Callable[[], bool],
):
    """Rebuild one verified import's HLM/PDM projection using stored evidence."""
    if not rights_are_current():
        raise LookupError("approved current native selection is unavailable")
    stored = repository.get_request_import(tenant_id, request_id, item_order)
    provenance = stored.get("request_provenance") if stored is not None else None
    if not isinstance(provenance, dict):
        raise LookupError("approved current native selection is unavailable")
    try:
        imported = _validate_native_selection(
            repository, tenant_id=tenant_id, request_id=request_id,
            item_order=item_order, selected_item=selected_item, stored_import=stored,
        )
    except StoredProjectionUnavailable as error:
        raise LookupError("approved current native selection is unavailable") from error
    if (str(imported.get("import_id")) != selected_import_id
            or (imported.get("source_id"), imported.get("source_revision"))
            != (source_id, source_revision)
            or selected_item.get("source_sha256") != source_sha256
            or provenance.get("source_sha256") != source_sha256
            or not rights_are_current()):
        raise LookupError("approved current native selection is unavailable")

    messages, spans = _rehydrate_stored_evidence(stored)
    observations = []
    candidates: dict[str, tuple[ApprovedMeaningHit, ...]] = {}
    evidence_texts: dict[str, str] = {}
    for evidence_id, span in sorted(spans.items()):
        message = messages[span.source_message_id]
        if message.role != "user" or not evidence_id.startswith("native-evidence:"):
            continue
        resolution = resolve_catalog_statement(
            evidence_id, span.text,
            EvidenceContext(speaker=message.role, observation_type="direct_user",
                            source_time_utc=message.source_time_utc),
        )
        observation = observation_from_evidence(
            message, span,
            observation_id=f"pdm-observation:approved-catalog-v1:{evidence_id}",
            observation_type="direct_user", observation_version=CATALOG_OBSERVATION_VERSION,
            source_id=source_id, source_revision=source_revision, resolver=None,
            precomputed_resolution=resolution,
        )
        if observation is None:
            continue
        observations.append(observation)
        evidence_texts[evidence_id] = span.text
        if resolution.decision not in {"mapped", "broader"}:
            continue
        hits = _search_approved_meanings(meaning_vector_engine, embedding.embed(span.text))
        candidates[observation.observation_id] = tuple(
            ApprovedMeaningHit(
                observation.observation_id, evidence_id, hit.meaning_id,
                meanings_by_id[hit.meaning_id].definition_sha256, catalog.map_version,
                MODEL_REVISION, hit.cosine_similarity, "candidate",
            ) for hit in hits if hit.meaning_id in meanings_by_id
        )
    projected = project_catalog(
        observations, catalog, candidates=candidates, evidence_texts=evidence_texts,
    )
    return imported, projected

def project_selected_native(
    repository: PostgresRepository,
    *,
    tenant_id: str,
    conversation_choice: int,
    selection_generation: int,
    start_utc: datetime,
    end_utc: datetime,
    timezone_name: str,
    embedding: EmbeddingModel,
    meaning_vector_engine: Engine,
    rights_manifest_bytes: bytes | None,
    owner_local_rights_provider: Callable[[], OwnerLocalGrant | None] | None = None,
) -> NativeProjectionResult:
    """Canonical selected-native application service (not a new demo pipeline).

    Resolve selection and authorization first, then run the one approved
    HLM/PDM/Moonphase flow with exact stored evidence and the pinned catalog.
    Source authorization is local-synthetic-only until a real-user policy is
    approved. The complete catalog is eligible for retrieval; the conservative
    explicit-evidence policy retains unsupported language as unassigned.
    """
    if (isinstance(conversation_choice, bool) or not isinstance(conversation_choice, int)
            or conversation_choice < 1 or isinstance(selection_generation, bool)
            or not isinstance(selection_generation, int) or selection_generation < 1):
        raise ValueError("visible selection is invalid")
    if (start_utc.utcoffset() is None or end_utc.utcoffset() is None or end_utc <= start_utc):
        raise ValueError("UTC bounds are invalid")
    # Only metadata is inspected before the exact source grant has been checked.
    synthetic_manifest_valid = False
    if rights_manifest_bytes is not None:
        try:
            _approved_synthetic_manifest(rights_manifest_bytes)
            synthetic_manifest_valid = True
        except LookupError:
            if owner_local_rights_provider is None:
                raise
    if not synthetic_manifest_valid and owner_local_rights_provider is None:
        raise LookupError("approved local rights are unavailable")

    selection = repository.get_active_import_selection(tenant_id)
    if (selection is None or selection.generation != selection_generation
            or conversation_choice > len(selection.aliases)):
        raise LookupError("current visible selection is unavailable")
    request_id, item_order, selected_import_id = selection.aliases[conversation_choice - 1]
    request = repository.get_request(tenant_id, request_id)
    selected_item = next((item for item in request["items"] if item["item_order"] == item_order), None) \
        if request is not None else None
    if (request is None or request["request"]["status"] not in {"completed", "completed_with_errors"}
            or selected_item is None
            or str(selected_item.get("import_id")) != str(selected_import_id)):
        raise LookupError("approved current native selection is unavailable")
    source_id = selected_item.get("source_id")
    source_revision = selected_item.get("source_revision")
    source_sha256 = selected_item.get("source_sha256")
    source_locator = selected_item.get("source_locator")
    if not all(isinstance(value, str) and value for value in (
        source_id, source_revision, source_sha256, source_locator,
    )):
        raise LookupError("approved current native selection is unavailable")
    synthetic_authorized = is_authorized_native_source(
        rights_manifest_bytes,
        {"source_sha256": source_sha256, "source_locator": source_locator},
    )
    owner_grant_sha256: str | None = None
    owner_local_authorized = False
    if not synthetic_authorized and owner_local_rights_provider is not None:
        current_grant = owner_local_rights_provider()
        owner_grant_sha256 = (
            current_grant.manifest_sha256 if current_grant is not None else None
        )
        owner_local_authorized = owner_local_operation_allowed(
            current_grant,
            tenant_id=tenant_id,
            source_id=source_id,
            source_sha256=source_sha256,
            operation="project",
            request_id=request_id,
            source_locator=source_locator,
            current_grant_sha256=owner_grant_sha256,
        )
    if not synthetic_authorized and not owner_local_authorized:
        raise LookupError("approved current native selection is unavailable")

    def owner_project_rights_are_current() -> bool:
        if not owner_local_authorized:
            return True
        if owner_local_rights_provider is None:
            return False
        current_grant = owner_local_rights_provider()
        return owner_local_operation_allowed(
            current_grant,
            tenant_id=tenant_id,
            source_id=source_id,
            source_sha256=source_sha256,
            operation="project",
            request_id=request_id,
            source_locator=source_locator,
            current_grant_sha256=owner_grant_sha256,
        )

    catalog = load_approved_catalog(ONTOLOGY_CATALOG_ROOT)
    by_id = {meaning.production_id: meaning for meaning in catalog.meanings}
    imported, projection = _project_verified_native_import(
        repository, tenant_id=tenant_id, request_id=request_id, item_order=item_order,
        selected_import_id=str(selected_import_id), selected_item=selected_item,
        source_id=source_id, source_revision=source_revision, source_sha256=source_sha256,
        catalog=catalog, meanings_by_id=by_id, embedding=embedding,
        meaning_vector_engine=meaning_vector_engine,
        rights_are_current=owner_project_rights_are_current,
    )

    def recheck_owner_project_rights() -> bool:
        return owner_project_rights_are_current()

    if not recheck_owner_project_rights():
        raise LookupError("approved current native selection is unavailable")
    try:
        repository.persist_pdm_projection(
            tenant_id, imported["import_id"], projection,
            map_version=catalog.map_version, crosswalk_version=CATALOG_CROSSWALK_VERSION,
        )
        snapshot = aggregate_approved(
            projection.observations, projection.memberships, projection.unassigned,
            selection_version=CATALOG_SELECTION_VERSION,
            crosswalk_version=CATALOG_CROSSWALK_VERSION,
            start_utc=start_utc, end_utc=end_utc, timezone_name=timezone_name,
        )
        if not recheck_owner_project_rights():
            raise LookupError("approved current native selection is unavailable")
        saved = repository.persist_moonphase_snapshot(
            tenant_id, snapshot, [(request_id, item_order)],
        )
    except ValueError as error:
        current_selection = repository.get_active_import_selection(tenant_id)
        current_import = repository.get_request_import(tenant_id, request_id, item_order)
        if (current_selection is None or current_selection.generation != selection_generation
                or current_import is None):
            raise LookupError("current visible selection changed during projection") from error
        raise
    current = repository.get_active_import_selection(tenant_id)
    if (current is None or current.generation != selection_generation
            or current.aliases[conversation_choice - 1] != (request_id, item_order, selected_import_id)):
        raise LookupError("current visible selection changed during projection")
    readback = repository.get_moonphase_snapshot(
        tenant_id, saved.stored_snapshot_id, request_id, item_order,
    )
    if readback is None or readback != snapshot or not recheck_owner_project_rights():
        raise LookupError("persisted current snapshot is unavailable")
    return NativeProjectionResult(saved.stored_snapshot_id, saved.replayed, readback)


def project_selected_native_batch(
    repository: PostgresRepository,
    *,
    tenant_id: str,
    selection_generation: int,
    start_utc: datetime,
    end_utc: datetime,
    timezone_name: str,
    embedding: EmbeddingModel,
    meaning_vector_engine: Engine,
    rights_manifest_bytes: bytes | None,
    owner_local_rights_provider: Callable[[], OwnerLocalGrant | None] | None = None,
) -> NativeProjectionResult:
    """Project every alias in the current import selection into one snapshot."""
    if (isinstance(selection_generation, bool) or not isinstance(selection_generation, int)
            or selection_generation < 1):
        raise ValueError("visible selection is invalid")
    if start_utc.utcoffset() is None or end_utc.utcoffset() is None or end_utc <= start_utc:
        raise ValueError("UTC bounds are invalid")
    manifest_valid = False
    if rights_manifest_bytes is not None:
        try:
            _approved_synthetic_manifest(rights_manifest_bytes)
            manifest_valid = True
        except LookupError:
            if owner_local_rights_provider is None:
                raise
    if not manifest_valid and owner_local_rights_provider is None:
        raise LookupError("approved local rights are unavailable")

    selection = repository.get_active_import_selection(tenant_id)
    if selection is None or selection.generation != selection_generation or not selection.aliases:
        raise LookupError("current visible selection is unavailable")

    # Verify every source identity and grant before reading any stored payload.
    authorized: list[tuple[str, int, str, str, str, str, str, str | None]] = []
    for request_id, item_order, import_id in selection.aliases:
        request = repository.get_request(tenant_id, request_id)
        item = next((row for row in request["items"] if row["item_order"] == item_order), None) \
            if request is not None else None
        if (request is None or request["request"]["status"] not in {"completed", "completed_with_errors"}
                or item is None or str(item.get("import_id")) != str(import_id)):
            raise LookupError("approved current native selection is unavailable")
        source_id, revision = item.get("source_id"), item.get("source_revision")
        digest, locator = item.get("source_sha256"), item.get("source_locator")
        if not all(isinstance(value, str) and value for value in (source_id, revision, digest, locator)):
            raise LookupError("approved current native selection is unavailable")
        synthetic_allowed = is_authorized_native_source(
            rights_manifest_bytes, {"source_sha256": digest, "source_locator": locator},
        )
        grant_digest = None
        owner_allowed = False
        if not synthetic_allowed and owner_local_rights_provider is not None:
            grant = owner_local_rights_provider()
            grant_digest = grant.manifest_sha256 if grant is not None else None
            owner_allowed = owner_local_operation_allowed(
                grant, tenant_id=tenant_id, source_id=source_id, source_sha256=digest,
                operation="project", request_id=request_id, source_locator=locator,
                current_grant_sha256=grant_digest,
            )
        if not synthetic_allowed and not owner_allowed:
            raise LookupError("approved current native selection is unavailable")
        authorized.append((request_id, item_order, str(import_id), source_id, revision,
                           digest, locator, grant_digest))

    def rights_are_current() -> bool:
        current = repository.get_active_import_selection(tenant_id)
        if current is None or current.generation != selection_generation or current.aliases != selection.aliases:
            return False
        for (request_id, item_order, import_id, source_id, revision, digest,
             locator, grant_digest) in authorized:
            request = repository.get_request(tenant_id, request_id)
            item = next((row for row in request["items"] if row["item_order"] == item_order), None) \
                if request is not None else None
            if (item is None or str(item.get("import_id")) != import_id
                    or (item.get("source_id"), item.get("source_revision")) != (source_id, revision)
                    or item.get("source_sha256") != digest or item.get("source_locator") != locator):
                return False
            if is_authorized_native_source(
                rights_manifest_bytes, {"source_sha256": digest, "source_locator": locator},
            ):
                continue
            if owner_local_rights_provider is None or not owner_local_operation_allowed(
                owner_local_rights_provider(), tenant_id=tenant_id, source_id=source_id,
                source_sha256=digest, operation="project", request_id=request_id,
                source_locator=locator, current_grant_sha256=grant_digest,
            ):
                return False
        return True

    if not rights_are_current():
        raise LookupError("approved current native selection is unavailable")
    catalog = load_approved_catalog(ONTOLOGY_CATALOG_ROOT)
    meanings_by_id = {meaning.production_id: meaning for meaning in catalog.meanings}
    all_observations = []
    all_memberships = []
    all_unassigned = []
    for (request_id, item_order, import_id_text, source_id, revision, digest,
         _locator, _grant_digest) in authorized:
        import_id = UUID(import_id_text)
        request = repository.get_request(tenant_id, request_id)
        item = next((row for row in request["items"] if row["item_order"] == item_order), None) \
            if request is not None else None
        if item is None or not rights_are_current():
            raise LookupError("approved current native selection is unavailable")
        _imported, projected = _project_verified_native_import(
            repository, tenant_id=tenant_id, request_id=request_id, item_order=item_order,
            selected_import_id=import_id_text, selected_item=item,
            source_id=source_id, source_revision=revision, source_sha256=digest,
            catalog=catalog, meanings_by_id=meanings_by_id, embedding=embedding,
            meaning_vector_engine=meaning_vector_engine, rights_are_current=rights_are_current,
        )
        repository.persist_pdm_projection(
            tenant_id, import_id, projected, map_version=catalog.map_version,
            crosswalk_version=CATALOG_CROSSWALK_VERSION,
        )
        all_observations.extend(projected.observations)
        all_memberships.extend(projected.memberships)
        all_unassigned.extend(projected.unassigned)

    if not rights_are_current():
        raise LookupError("approved current native selection is unavailable")
    snapshot = aggregate_approved(
        all_observations, all_memberships, all_unassigned,
        selection_version=CATALOG_SELECTION_VERSION,
        crosswalk_version=CATALOG_CROSSWALK_VERSION,
        start_utc=start_utc, end_utc=end_utc, timezone_name=timezone_name,
    )
    aliases = [(request_id, item_order) for request_id, item_order, *_ in authorized]
    saved = repository.persist_moonphase_snapshot(tenant_id, snapshot, aliases)
    first_request, first_order = aliases[0]
    readback = repository.get_moonphase_snapshot(
        tenant_id, saved.stored_snapshot_id, first_request, first_order,
    )
    if readback is None or readback != snapshot or not rights_are_current():
        raise LookupError("persisted current snapshot is unavailable")
    return NativeProjectionResult(saved.stored_snapshot_id, saved.replayed, readback)
