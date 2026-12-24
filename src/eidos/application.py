"""Bounded application use case joining validated evidence, HLM and PDM."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from hashlib import sha256
import json
from pathlib import Path
from typing import Iterable

from sqlalchemy import Engine

from eidos.hlm.embedding import EMBEDDING_VERSION, MODEL_REVISION, EmbeddingModel, cosine_similarity
from eidos.hlm.resolver import (
    CONTROL_PREFERENCE_CONCEPT,
    EvidenceContext,
    HLMResolution,
    resolve_contextual_candidate,
    resolve_control_preference,
)
from eidos.ingestion.native import NativeItemOutcome, parse_native_exports
from eidos.ingestion.parser import EvidenceSpan, IngestedMessage, IngestedConversation, PARSER_VERSION
from eidos.moonphase import Snapshot
from eidos.moonphase.aggregate import aggregate_approved
from eidos.pdm.approved_bridge import (
    APPROVED_DEFINITION_SHA256,
    APPROVED_MEANING_ID,
    BRIDGE_CROSSWALK_VERSION,
    BRIDGE_OBSERVATION_VERSION,
    ApprovedMeaningHit,
    VerifiedEvidenceEligibility,
    project_approved_control_preference,
)
from eidos.pdm.crosswalk import (
    CAREER_DATA_ENGINEERING_SLOT, MUSIC_PREFERENCE_SLOT,
    PDM_CANDIDATE_MIN_MARGIN, PDM_CANDIDATE_MIN_SIMILARITY,
    CrosswalkProjection, MeaningCandidate, project_fixture_crosswalk,
)
from eidos.pdm.domain import observation_from_evidence, validated_user_evidence_text
from eidos.pdm.meaning_catalog import load_approved_catalog
from eidos.storage import NativeRequestItem, PostgresRepository
from eidos.storage.evidence import (
    StoredProjectionUnavailable,
    _rehydrate_stored_evidence,
    _validate_native_selection,
)
from eidos.storage.repository import RequestResult
from eidos.storage.meaning_vectors import search_approved_meaning_vectors


E92_RIGHTS_MANIFEST_SHA256 = "de6580d5e21e5ec4ace365f98a50b46f3b25a5c4db775b3ebeccd8694aefd703"
E92_SOURCE_SHA256 = "76b11d8b7d1c60ff60b754c504e0ad868febcbf0445a606cabe3f92b18cb1279"
E92_SOURCE_FILENAME = "e92-control-preference.json"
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


def _approved_synthetic_manifest(rights_manifest_bytes: bytes | None) -> dict:
    """Validate the current local-only authorization; never accept user input as a grant."""
    if not isinstance(rights_manifest_bytes, bytes) or (
        sha256(rights_manifest_bytes).hexdigest() != E92_RIGHTS_MANIFEST_SHA256
    ):
        raise LookupError("approved local synthetic rights are unavailable")
    try:
        manifest = json.loads(rights_manifest_bytes.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as error:
        raise LookupError("approved local synthetic rights are unavailable") from error
    if (not isinstance(manifest, dict)
            or manifest.get("manifest_version") != "eidos-native-span-rights-e92-v1"
            or manifest.get("source_owner") != "EIDOS"
            or manifest.get("dataset_kind") != "authored_synthetic_nonpersonal"
            or manifest.get("scope") != "local_tests_only"
            or not isinstance(manifest.get("sources"), list)
            or manifest.get("operations") != [
                "local_read", "transform", "embed", "index", "query", "rebuild", "delete",
            ]):
        raise LookupError("approved local synthetic rights are unavailable")

    return manifest


def is_authorized_native_source(
    rights_manifest_bytes: bytes | None,
    provenance: object,
) -> bool:
    """Current source authorization shared by projection, selection and readback.

    Only the pinned synthetic source is authorized today. A future real-user
    authorization policy must be backed by server-side tenant/source rights;
    it must not introduce a second HLM/PDM/Moonphase execution path.
    """
    try:
        manifest = _approved_synthetic_manifest(rights_manifest_bytes)
    except LookupError:
        return False
    if (not isinstance(provenance, dict)
            or provenance.get("source_sha256") != E92_SOURCE_SHA256
            or not isinstance(provenance.get("source_locator"), str)
            or not provenance["source_locator"].startswith(E92_SOURCE_FILENAME + "#/")):
        return False
    return any(
        isinstance(row, dict)
        and row.get("path") == E92_SOURCE_FILENAME
        and row.get("sha256") == E92_SOURCE_SHA256
        for row in manifest["sources"]
    )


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
    catalog = load_approved_catalog(Path(__file__).resolve().parents[2]
                                    / "docs/ontology/base-meanings")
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


# Preserve the predecessor import names without a second implementation.
NativeControlSnapshotResult = NativeProjectionResult
project_selected_native_control_preference = project_selected_native


@dataclass(frozen=True)
class NativeRequestItemOutcome:
    """One native item bound to a durable request item and its final status."""

    item_order: int
    conversation_id: str | None
    source_id: str | None
    source_revision: str | None
    source_sha256: str
    source_locator: str
    disposition: str
    item_outcome: str
    reason_code: str | None


@dataclass(frozen=True)
class NativeImportResult:
    """Durable request result plus per-file outcomes and parser reconciliation."""

    request: RequestResult
    outcomes: tuple[NativeRequestItemOutcome, ...]
    native_outcomes: tuple[NativeItemOutcome, ...]


APPROVED_PREDECESSOR_PROTOTYPES = {
    MUSIC_PREFERENCE_SLOT: "음악을 좋아해.",
    CAREER_DATA_ENGINEERING_SLOT: "데이터 엔지니어가 되고 싶어.",
}


def _match_approved_meaning(
    observation_id: str, text: str, embedding: EmbeddingModel,
) -> MeaningCandidate:
    """Compare only existing approved predecessor slots with the shared embedder."""
    source_vector = embedding.embed(text)
    ranked = sorted(
        (
            (cosine_similarity(source_vector, embedding.embed(prototype)), slot_id)
            for slot_id, prototype in APPROVED_PREDECESSOR_PROTOTYPES.items()
        ),
        reverse=True,
    )
    best_similarity, best_slot = ranked[0]
    runner_up_similarity = ranked[1][0]
    matched = (
        best_similarity >= PDM_CANDIDATE_MIN_SIMILARITY
        and best_similarity - runner_up_similarity >= PDM_CANDIDATE_MIN_MARGIN
    )
    return MeaningCandidate(
        observation_id, best_slot if matched else None,
        best_similarity, "matched" if matched else "abstain", EMBEDDING_VERSION,
        runner_up_similarity,
    )


def project_contextual_evidence(
    message: IngestedMessage,
    span: EvidenceSpan,
    *,
    observation_id: str,
    observation_type: str,
    observation_version: str,
    source_id: str,
    source_revision: str,
    embedding: EmbeddingModel,
    attributed_speaker: str | None = None,
    user_adopted: bool = False,
    adoption_context: str | None = None,
    negated: bool = False,
    uncertain: bool = False,
    conflicting: bool = False,
) -> CrosswalkProjection:
    """Pass precomputed HLM and meaning-candidate decisions into pure PDM.

    The fixed pipeline retains its signature. This explicit local use case
    handles only validated synthetic evidence and the approved predecessor
    catalog; it does not activate a general parser or meaning map.
    """
    empty = CrosswalkProjection((), (), ())
    if message.role != "user":
        return empty
    for value, label in (
        (observation_id, "observation_id"), (observation_type, "observation_type"),
        (observation_version, "observation_version"), (source_id, "source_id"),
        (source_revision, "source_revision"),
    ):
        if not isinstance(value, str) or not value.strip():
            raise ValueError(f"{label} must be a non-empty string")
    if any(not isinstance(flag, bool) for flag in (user_adopted, negated, uncertain, conflicting)):
        raise ValueError("context flags must be boolean")
    text = validated_user_evidence_text(message, span)
    unadopted_quote = attributed_speaker is not None and not user_adopted
    context = EvidenceContext(
        speaker=message.role,
        observation_type="quoted_context" if unadopted_quote else observation_type,
        attributed_speaker=attributed_speaker,
        user_adopted=user_adopted,
        adoption_context=adoption_context,
        negated=negated,
        uncertain=uncertain,
        conflicting=conflicting,
        source_time_utc=message.source_time_utc,
    )
    hlm_result = None if unadopted_quote else resolve_contextual_candidate(
        span.evidence_id, text, context, embedding,
    )
    meaning_candidate = (
        _match_approved_meaning(observation_id, text, embedding)
        if isinstance(hlm_result, HLMResolution) and hlm_result.decision == "mapped"
        else None
    )
    observation = observation_from_evidence(
        message, span, observation_id=observation_id,
        observation_type=observation_type, observation_version=observation_version,
        source_id=source_id, source_revision=source_revision,
        resolver=None, precomputed_resolution=hlm_result,
        attributed_speaker=attributed_speaker, user_adopted=user_adopted,
        adoption_context=adoption_context,
    )
    if observation is None:
        return empty
    return project_fixture_crosswalk(
        (observation,),
        meaning_candidates=({observation_id: meaning_candidate} if meaning_candidate is not None else None),
    )


def import_native_exports(
    exports: Iterable[tuple[str, bytes]], *, export_namespace: str,
    tenant_id: str, request_id: str, repository: PostgresRepository,
    import_intent: str = "native-export",
) -> NativeImportResult:
    """Run native parsing through the durable request, job and outbox lifecycle."""
    batch = parse_native_exports(
        exports, export_namespace=export_namespace, import_intent=import_intent
    )
    if not batch.outcomes:
        raise ValueError("native request contains no source items")

    native_items: list[NativeRequestItem] = []
    for item_order, outcome in enumerate(batch.outcomes):
        locator = outcome.source_locator or outcome.file_id
        if len(outcome.source_sha256_utf8) != 64:
            raise ValueError("native request item has no exact source file SHA-256")
        conversation: IngestedConversation | None = None
        if outcome.status in {"accepted", "duplicate"}:
            if outcome.conversation is None:
                raise ValueError("accepted or duplicate native outcome has no parsed conversation")
            conversation = outcome.conversation
        native_items.append(NativeRequestItem(
            item_order=item_order,
            disposition=outcome.status,
            source_id=outcome.source_id,
            source_revision=outcome.source_revision,
            source_sha256=outcome.source_sha256_utf8,
            source_locator=locator,
            import_intent=import_intent,
            parser_version=(conversation.provenance.parser_version if conversation else PARSER_VERSION),
            contract_version=(conversation.provenance.contract_version if conversation else "m1"),
            conversation=conversation,
            quarantine_reason=(outcome.reason_code if outcome.status == "abstained" else None),
        ))

    repository.prepare_native_request(tenant_id, request_id, native_items)
    request = repository.process_native_request(tenant_id, request_id, native_items)
    outcomes: list[NativeRequestItemOutcome] = []
    for item_order, (native_item, parser_outcome) in enumerate(zip(native_items, batch.outcomes, strict=True)):
        status = repository.get_request_item_status(tenant_id, request_id, item_order)
        if status is None:
            raise RuntimeError("processed native request item is missing")
        outcomes.append(NativeRequestItemOutcome(
            item_order=item_order,
            conversation_id=(native_item.conversation.conversation_id
                             if native_item.conversation is not None else None),
            source_id=native_item.source_id,
            source_revision=native_item.source_revision,
            source_sha256=native_item.source_sha256,
            source_locator=native_item.source_locator,
            disposition=native_item.disposition,
            item_outcome=status.item_outcome,
            reason_code=(native_item.quarantine_reason or status.reason_code or parser_outcome.reason_code),
        ))
    return NativeImportResult(request=request, outcomes=tuple(outcomes),
                              native_outcomes=batch.outcomes)


def delete_import_request_item(
    repository: PostgresRepository, *, tenant_id: str, request_id: str, item_order: int,
) -> bool:
    """Delete one request item through repository lifecycle and native safeguards."""
    request = repository.get_request(tenant_id, request_id)
    item = next(
        (row for row in request["items"] if row["item_order"] == item_order), None
    ) if request is not None else None
    if item is None:
        raise LookupError("request item not found")

    source_id = item.get("source_id")
    source_revision = item.get("source_revision")
    is_accepted_native = (
        isinstance(source_id, str)
        and source_id.startswith("chatgpt-native:")
        and item.get("item_status") == "accepted"
        and item.get("native_disposition") in {"accepted", "duplicate"}
        and item.get("import_id") is not None
    )
    if not is_accepted_native:
        return repository.delete_request_item(tenant_id, request_id, item_order)

    stored = repository.get_request_import(tenant_id, request_id, item_order)
    imported = stored.get("import") if stored is not None else None
    request_provenance = stored.get("request_provenance") if stored is not None else None
    if (
        not isinstance(imported, dict)
        or str(imported.get("import_id")) != str(item.get("import_id"))
        or imported.get("source_id") != source_id
        or imported.get("source_revision") != source_revision
        or imported.get("identity_sha256") != item.get("identity_sha256")
        or not isinstance(imported.get("conversation_id"), str)
        or not imported.get("conversation_id")
        or not isinstance(request_provenance, dict)
        or request_provenance.get("source_sha256") != item.get("source_sha256")
        or request_provenance.get("source_locator") != item.get("source_locator")
    ):
        raise LookupError("request item not found")
    return repository.delete_source(tenant_id, source_id, source_revision)
