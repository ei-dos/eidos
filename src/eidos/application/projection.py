"""Canonical selected-native HLM/PDM/Moonphase orchestration."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import Engine

from eidos.application.source_policy import (
    _approved_synthetic_manifest,
    is_authorized_native_source,
)
from eidos.hlm.embedding import MODEL_REVISION, EmbeddingModel
from eidos.hlm.resolver import (
    CONTROL_PREFERENCE_CONCEPT,
    EvidenceContext,
    resolve_control_preference,
)
from eidos.moonphase import Snapshot
from eidos.moonphase.aggregate import aggregate_approved
from eidos.paths import ONTOLOGY_CATALOG_ROOT
from eidos.pdm.approved_bridge import (
    APPROVED_DEFINITION_SHA256,
    APPROVED_MEANING_ID,
    BRIDGE_CROSSWALK_VERSION,
    BRIDGE_OBSERVATION_VERSION,
    ApprovedMeaningHit,
    VerifiedEvidenceEligibility,
    project_approved_control_preference,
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

E92_SELECTION_VERSION = "pdm-selection:v0.7-m5-control-preference:v1"

@dataclass(frozen=True)
class NativeProjectionResult:
    """Persisted, read-back snapshot for the current visible native selection."""

    stored_snapshot_id: str
    replayed: bool
    snapshot: Snapshot

def _search_approved_meanings(meaning_vector_engine: Engine, query_vector):
    """Search the existing approved Qwen/pgvector catalog without rescaling scores."""
    return search_approved_meaning_vectors(meaning_vector_engine, query_vector, top_k=100)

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
    rights_manifest_bytes: bytes,
) -> NativeProjectionResult:
    """Canonical selected-native application service (not a new demo pipeline).

    Resolve selection and authorization first, then run the one approved
    HLM/PDM/Moonphase flow with exact stored evidence and the pinned catalog.
    Source authorization is local-synthetic-only until a real-user policy is
    approved. The domain bridge remains bounded to the approved meaning;
    general language coverage is not implied by this common entry point.
    """
    if (isinstance(conversation_choice, bool) or not isinstance(conversation_choice, int)
            or conversation_choice < 1 or isinstance(selection_generation, bool)
            or not isinstance(selection_generation, int) or selection_generation < 1):
        raise ValueError("visible selection is invalid")
    if (start_utc.utcoffset() is None or end_utc.utcoffset() is None or end_utc <= start_utc):
        raise ValueError("UTC bounds are invalid")
    # Reject an unavailable or changed authorization before reading selection state.
    _approved_synthetic_manifest(rights_manifest_bytes)

    selection = repository.get_active_import_selection(tenant_id)
    if (selection is None or selection.generation != selection_generation
            or conversation_choice > len(selection.aliases)):
        raise LookupError("current visible selection is unavailable")
    request_id, item_order, selected_import_id = selection.aliases[conversation_choice - 1]
    request = repository.get_request(tenant_id, request_id)
    selected_item = next((item for item in request["items"] if item["item_order"] == item_order), None) \
        if request is not None else None
    stored = repository.get_request_import(tenant_id, request_id, item_order)
    provenance = stored.get("request_provenance") if stored is not None else None
    if (request is None or request["request"]["status"] not in {"completed", "completed_with_errors"}
            or selected_item is None or stored is None or not isinstance(provenance, dict)):
        raise LookupError("approved current native selection is unavailable")
    try:
        imported = _validate_native_selection(
            repository,
            tenant_id=tenant_id,
            request_id=request_id,
            item_order=item_order,
            selected_item=selected_item,
            stored_import=stored,
        )
    except StoredProjectionUnavailable as error:
        raise LookupError("approved current native selection is unavailable") from error
    if (str(imported.get("import_id")) != str(selected_import_id)
            or not is_authorized_native_source(rights_manifest_bytes, provenance)
            or selected_item.get("source_sha256") != provenance.get("source_sha256")):
        raise LookupError("approved current native selection is unavailable")

    # Reuse the pipeline's single stored-evidence reconstruction contract.
    messages, spans = _rehydrate_stored_evidence(stored)
    catalog = load_approved_catalog(ONTOLOGY_CATALOG_ROOT)
    observations = []
    candidates: dict[str, ApprovedMeaningHit] = {}
    eligibility: dict[str, VerifiedEvidenceEligibility] = {}
    for evidence_id, span in sorted(spans.items()):
        message = messages[span.source_message_id]
        if message.role != "user" or not evidence_id.startswith("native-evidence:"):
            continue
        resolution = resolve_control_preference(
            evidence_id,
            span.text,
            EvidenceContext(speaker=message.role, observation_type="direct_user",
                            source_time_utc=message.source_time_utc),
        )
        observation = observation_from_evidence(
            message, span,
            observation_id=f"pdm-observation:{evidence_id}",
            observation_type="direct_user",
            observation_version=BRIDGE_OBSERVATION_VERSION,
            source_id=imported["source_id"],
            source_revision=imported["source_revision"],
            resolver=None,
            precomputed_resolution=resolution,
        )
        if observation is None:
            continue
        observations.append(observation)
        if resolution.decision != "mapped" or resolution.concept_id != CONTROL_PREFERENCE_CONCEPT:
            continue
        vector = embedding.embed(span.text)
        hits = _search_approved_meanings(meaning_vector_engine, vector)
        matching = next((hit for hit in hits if hit.meaning_id == APPROVED_MEANING_ID), None)
        if matching is not None:
            candidates[observation.observation_id] = ApprovedMeaningHit(
                observation.observation_id, evidence_id, matching.meaning_id,
                APPROVED_DEFINITION_SHA256,
                catalog.map_version,
                MODEL_REVISION, matching.cosine_similarity, "candidate",
            )
        eligibility[observation.observation_id] = VerifiedEvidenceEligibility(
            observation.observation_id, evidence_id, imported["source_id"],
            imported["source_revision"], span.source_message_id, span.content_part_id,
            span.start, span.end, span.sha256_utf8,
            rights_current=True, selection_current=True,
        )

    projection = project_approved_control_preference(
        observations, catalog, candidates=candidates, eligibility=eligibility,
    )
    try:
        repository.persist_pdm_projection(
            tenant_id, imported["import_id"], projection,
            map_version=catalog.map_version, crosswalk_version=BRIDGE_CROSSWALK_VERSION,
        )
        snapshot = aggregate_approved(
            projection.observations, projection.memberships, projection.unassigned,
            selection_version=E92_SELECTION_VERSION,
            start_utc=start_utc, end_utc=end_utc, timezone_name=timezone_name,
        )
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
    if readback is None or readback != snapshot:
        raise LookupError("persisted current snapshot is unavailable")
    return NativeProjectionResult(saved.stored_snapshot_id, saved.replayed, readback)
