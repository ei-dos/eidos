"""Bounded application use case joining validated evidence, HLM and PDM."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable

from eidos.hlm.embedding import EMBEDDING_VERSION, EmbeddingModel, cosine_similarity
from eidos.hlm.resolver import EvidenceContext, HLMResolution, resolve_contextual_candidate
from eidos.ingestion.native import NativeItemOutcome, parse_native_exports
from eidos.ingestion.parser import EvidenceSpan, IngestedMessage, IngestedConversation, PARSER_VERSION
from eidos.pdm.crosswalk import (
    CAREER_DATA_ENGINEERING_SLOT, MUSIC_PREFERENCE_SLOT,
    PDM_CANDIDATE_MIN_MARGIN, PDM_CANDIDATE_MIN_SIMILARITY,
    CrosswalkProjection, MeaningCandidate, project_fixture_crosswalk,
)
from eidos.pdm.domain import observation_from_evidence, validated_user_evidence_text
from eidos.storage import NativeRequestItem, PostgresRepository
from eidos.storage.repository import RequestResult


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
