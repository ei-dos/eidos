"""Visible evidence selection and current search."""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from datetime import time as datetime_time

from fastapi import Depends, FastAPI, HTTPException, Query, Request

from eidos import application
from eidos.application.owner_local_rights import (
    current_owner_local_operation_allowed,
    owner_local_grant_provider as _owner_local_grant_provider,
)
from eidos.api.auth import Principal, current_principal
from eidos.api.dependencies import _repository
from eidos.api.schemas import (
    EvidenceOptionsResponse,
    EvidenceSearchResponse,
    EvidenceSearchSpanResponse,
    EvidenceTimeOption,
    VisibleEvidenceConversation,
    VisibleFusionMatchResponse,
    VisibleFusionSearchRequest,
    VisibleFusionSearchResponse,
)
from eidos.pdm.crosswalk import MUSIC_PREFERENCE_SLOT
from eidos.hlm.embedding import EMBEDDING_VERSION
from eidos.storage import PostgresRepository
from eidos.storage.repositories.common import native_span_source_allowed


def register_search_routes(app: FastAPI, demo_embedding_version: str) -> None:
    def current_owner_local_provider():
        return _owner_local_grant_provider(
            getattr(app.state, "owner_local_rights_config", None),
        )

    @app.get("/v1/evidence/options", response_model=EvidenceOptionsResponse)
    def read_evidence_options(
        principal: Principal = Depends(current_principal),
        repository: PostgresRepository = Depends(_repository),
    ) -> EvidenceOptionsResponse:
        if not principal.synthetic_demo:
            raise HTTPException(403, "synthetic demo session required")
        selection = repository.get_active_import_selection(principal.tenant_id)
        if selection is None:
            return EvidenceOptionsResponse(selection_generation=0, conversations=())

        conversations: list[VisibleEvidenceConversation] = []
        owner_provider = current_owner_local_provider()
        rights_bytes = getattr(app.state, "synthetic_rights_manifest", None)
        for choice, (request_id, item_order, selected_import_id) in enumerate(selection.aliases, start=1):
            request_meta = repository.get_request(principal.tenant_id, request_id)
            item = next((row for row in request_meta["items"] if row["item_order"] == item_order), None) \
                if request_meta is not None else None
            if (request_meta is None or item is None
                    or str(item.get("import_id")) != str(selected_import_id)):
                continue
            source_id, source_revision = item.get("source_id"), item.get("source_revision")
            source_sha256, source_locator = item.get("source_sha256"), item.get("source_locator")
            if not all(isinstance(value, str) and value for value in (
                source_id, source_revision, source_sha256, source_locator,
            )):
                continue
            synthetic_allowed = application.is_authorized_native_source(
                rights_bytes, {"source_sha256": source_sha256, "source_locator": source_locator},
            )
            owner_allowed = current_owner_local_operation_allowed(
                owner_provider, tenant_id=principal.tenant_id, source_id=source_id,
                source_sha256=source_sha256, operation="read", request_id=request_id,
                source_locator=source_locator,
            )
            if not synthetic_allowed and not owner_allowed:
                continue
            stored = repository.get_request_import(principal.tenant_id, request_id, item_order)
            if (stored is None or str(stored["import"]["import_id"]) != str(selected_import_id)
                    or stored.get("request_provenance", {}).get("source_sha256") != source_sha256
                    or stored.get("request_provenance", {}).get("source_locator") != source_locator):
                continue
            if not synthetic_allowed:
                if not current_owner_local_operation_allowed(
                    owner_provider, tenant_id=principal.tenant_id, source_id=source_id,
                    source_sha256=source_sha256, operation="read", request_id=request_id,
                    source_locator=source_locator,
                ):
                    continue
                permitted = repository.search_music_preference_evidence(
                    principal.tenant_id, request_id, item_order,
                    source_id=source_id, source_revision=source_revision, source_sha256=source_sha256,
                    embedding_version=demo_embedding_version if source_id.startswith("chatgpt-native:") else None,
                    owner_local_rights_provider=owner_provider,
                )
                if permitted is None:
                    continue

            known_days: set[date] = set()
            messages = stored.get("messages")
            for message_time in messages if isinstance(messages, list) else []:
                value = message_time.get("source_time_utc") if isinstance(message_time, dict) else None
                if value is None:
                    continue
                if isinstance(value, datetime):
                    parsed = value
                elif isinstance(value, str):
                    try:
                        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
                    except ValueError:
                        continue
                else:
                    continue
                if parsed.tzinfo is not None and parsed.utcoffset() is not None:
                    known_days.add(parsed.astimezone(timezone.utc).date())
            time_options = [
                EvidenceTimeOption(
                    label=f"{day.isoformat()} UTC",
                    start_utc=datetime.combine(day, datetime_time.min, timezone.utc),
                    end_utc=datetime.combine(day + timedelta(days=1), datetime_time.min, timezone.utc),
                )
                for day in sorted(known_days)
            ]
            time_options.append(EvidenceTimeOption(label="Any time", start_utc=None, end_utc=None))
            conversations.append(VisibleEvidenceConversation(
                choice=choice, label=f"Conversation {choice}", time_options=tuple(time_options),
            ))
        return EvidenceOptionsResponse(
            selection_generation=selection.generation, conversations=tuple(conversations),
        )

    @app.get(
        "/v1/evidence/music-preference",
        response_model=EvidenceSearchResponse,
    )
    def search_music_preference(
        request: Request,
        request_id: str | None = Query(default=None, min_length=1, max_length=256),
        item_order: int | None = Query(default=None, ge=0),
        source_id: str | None = Query(default=None, min_length=1, max_length=256),
        source_revision: str | None = Query(default=None, min_length=1, max_length=128),
        source_sha256: str | None = Query(default=None, pattern=r"^[0-9a-f]{64}$"),
        embedding_version: str | None = Query(default=None, min_length=1, max_length=128),
        result_id: str | None = Query(default=None, pattern=r"^esr_[0-9a-f]{64}$"),
        conversation_choice: int | None = Query(default=None, ge=1),
        selection_generation: int | None = Query(default=None, ge=1),
        query_text: str | None = Query(default=None, min_length=1, max_length=512),
        start_utc: datetime | None = Query(default=None),
        end_utc: datetime | None = Query(default=None),
        principal: Principal = Depends(current_principal),
        repository: PostgresRepository = Depends(_repository),
    ) -> EvidenceSearchResponse:
        request.state.search_metrics_eligible = principal.synthetic_demo
        visible_selection = conversation_choice is not None or selection_generation is not None
        if visible_selection:
            if not principal.synthetic_demo:
                raise HTTPException(403, "synthetic demo session required")
            if (
                conversation_choice is None or selection_generation is None or query_text is None
                or any(value is not None for value in (
                    request_id, item_order, source_id, source_revision, source_sha256,
                    embedding_version, result_id,
                ))
            ):
                raise HTTPException(422, "visible selection is incomplete or contains storage identifiers")
            if (start_utc is None) != (end_utc is None):
                raise HTTPException(422, "invalid UTC bounds")
            if start_utc is not None and (
                start_utc.utcoffset() is None or end_utc is None or end_utc.utcoffset() is None
                or end_utc <= start_utc
            ):
                raise HTTPException(422, "invalid UTC bounds")
            selection = repository.get_active_import_selection(principal.tenant_id)
            if selection is None or selection.generation != selection_generation:
                raise HTTPException(404, "visible selection is stale or unavailable")
            if conversation_choice > len(selection.aliases):
                raise HTTPException(404, "visible conversation is unavailable")
            request_id, item_order, selected_import_id = selection.aliases[conversation_choice - 1]
            request_meta = repository.get_request(principal.tenant_id, request_id)
            item = next((row for row in request_meta["items"] if row["item_order"] == item_order), None) \
                if request_meta is not None else None
            if (request_meta is None or item is None
                    or str(item.get("import_id")) != str(selected_import_id)):
                raise HTTPException(404, "visible conversation is unavailable")
            source_id, source_revision = item.get("source_id"), item.get("source_revision")
            source_sha256, source_locator = item.get("source_sha256"), item.get("source_locator")
            if not all(isinstance(value, str) and value for value in (
                source_id, source_revision, source_sha256, source_locator,
            )):
                raise HTTPException(404, "visible conversation is unavailable")
            owner_provider = current_owner_local_provider()
            synthetic_allowed = application.is_authorized_native_source(
                getattr(app.state, "synthetic_rights_manifest", None),
                {"source_sha256": source_sha256, "source_locator": source_locator},
            )
            owner_allowed = current_owner_local_operation_allowed(
                owner_provider, tenant_id=principal.tenant_id, source_id=source_id,
                source_sha256=source_sha256, operation="read", request_id=request_id,
                source_locator=source_locator,
            )
            if not synthetic_allowed and not owner_allowed:
                raise HTTPException(404, "visible evidence is stale or unavailable")
            stored = repository.get_request_import(principal.tenant_id, request_id, item_order)
            if (stored is None or str(stored["import"]["import_id"]) != str(selected_import_id)
                    or stored.get("request_provenance", {}).get("source_sha256") != source_sha256
                    or stored.get("request_provenance", {}).get("source_locator") != source_locator
                    or (not synthetic_allowed and not current_owner_local_operation_allowed(
                        owner_provider, tenant_id=principal.tenant_id, source_id=source_id,
                        source_sha256=source_sha256, operation="read", request_id=request_id,
                        source_locator=source_locator,
                    ))):
                raise HTTPException(404, "visible evidence is stale or unavailable")
            result = repository.search_music_preference_evidence(
                principal.tenant_id, request_id, item_order,
                source_id=source_id, source_revision=source_revision, source_sha256=source_sha256,
                embedding_version=demo_embedding_version if source_id.startswith("chatgpt-native:") else None,
                start_utc=start_utc, end_utc=end_utc,
                owner_local_rights_provider=owner_provider,
            )
            if result is None:
                raise HTTPException(404, "visible evidence is stale or unavailable")
            if query_text.strip().casefold() != "do i enjoy music?":
                request.state.search_metric_outcome = "abstain"
                return EvidenceSearchResponse(
                    result_id=None, decision="abstain", claim=None,
                    evidence=(), unknown_time_evidence=(), reason="unsupported",
                )
            request.state.search_metric_outcome = (
                "direct" if result.decision == "supported" else "abstain"
            )
            return EvidenceSearchResponse(
                result_id=result.result_id, decision=result.decision, claim=result.claim,
                evidence=tuple(EvidenceSearchSpanResponse(**span) for span in result.evidence),
                unknown_time_evidence=tuple(
                    EvidenceSearchSpanResponse(**span) for span in result.unknown_time_evidence
                ), reason=result.reason,
            )

        if not all(value is not None for value in (request_id, item_order, source_id, source_revision, source_sha256)):
            raise HTTPException(422, "request identity is incomplete")
        if (start_utc is None) != (end_utc is None):
            raise HTTPException(422, "invalid UTC bounds")
        assert request_id is not None and item_order is not None and source_id is not None
        assert source_revision is not None and source_sha256 is not None
        if source_id.startswith("chatgpt-native:") and (
            embedding_version is None or not embedding_version.strip()
        ):
            raise HTTPException(422, "embedding_version is required for native evidence")
        if start_utc is not None and (
            start_utc.utcoffset() is None
            or end_utc is None
            or end_utc.utcoffset() is None
            or end_utc <= start_utc
        ):
            raise HTTPException(422, "invalid UTC bounds")
        result = repository.search_music_preference_evidence(
            principal.tenant_id,
            request_id,
            item_order,
            source_id=source_id,
            source_revision=source_revision,
            source_sha256=source_sha256,
            slot_id=MUSIC_PREFERENCE_SLOT,
            embedding_version=embedding_version,
            expected_result_id=result_id,
            start_utc=start_utc,
            end_utc=end_utc,
            owner_local_rights_provider=current_owner_local_provider(),
        )
        if result is None:
            raise HTTPException(404, "evidence search source not found")
        request.state.search_metric_outcome = "direct" if result.decision == "supported" else "abstain"
        return EvidenceSearchResponse(
            result_id=result.result_id,
            decision=result.decision,
            claim=result.claim,
            evidence=tuple(EvidenceSearchSpanResponse(**span) for span in result.evidence),
            unknown_time_evidence=tuple(
                EvidenceSearchSpanResponse(**span) for span in result.unknown_time_evidence
            ),
            reason=result.reason,
        )

    @app.post("/v1/evidence/search", response_model=VisibleFusionSearchResponse)
    def search_visible_synthetic_evidence(
        request: Request,
        request_body: VisibleFusionSearchRequest,
        principal: Principal = Depends(current_principal),
        repository: PostgresRepository = Depends(_repository),
    ) -> VisibleFusionSearchResponse:
        request.state.search_metrics_eligible = principal.synthetic_demo
        if not principal.synthetic_demo:
            raise HTTPException(403, "synthetic demo session required")
        rights_bytes = getattr(app.state, "synthetic_rights_manifest", None)
        owner_provider = current_owner_local_provider()
        if rights_bytes is None and owner_provider is None:
            raise HTTPException(503, "synthetic evidence search is not configured")
        if request_body.conversation_choice < 1 or request_body.selection_generation < 1:
            raise HTTPException(422, "visible selection is invalid")
        start_utc, end_utc = request_body.start_utc, request_body.end_utc
        if (start_utc is None) != (end_utc is None):
            raise HTTPException(422, "invalid UTC bounds")
        if start_utc is not None and (
            start_utc.utcoffset() is None or end_utc is None or end_utc.utcoffset() is None
            or end_utc <= start_utc
        ):
            raise HTTPException(422, "invalid UTC bounds")
        selection = repository.get_active_import_selection(principal.tenant_id)
        if selection is None or selection.generation != request_body.selection_generation:
            raise HTTPException(404, "visible selection is stale or unavailable")
        if request_body.conversation_choice > len(selection.aliases):
            raise HTTPException(404, "visible conversation is unavailable")
        request_id, item_order, selected_import_id = selection.aliases[request_body.conversation_choice - 1]
        request_meta = repository.get_request(principal.tenant_id, request_id)
        item = next((row for row in request_meta["items"] if row["item_order"] == item_order), None) \
            if request_meta is not None else None
        if (request_meta is None or item is None
                or str(item.get("import_id")) != str(selected_import_id)):
            raise HTTPException(404, "visible conversation is unavailable")
        source_id, source_revision = item.get("source_id"), item.get("source_revision")
        source_sha256, source_locator = item.get("source_sha256"), item.get("source_locator")
        if (not isinstance(source_id, str) or not source_id.startswith("chatgpt-native:")
                or not isinstance(source_revision, str) or not isinstance(source_sha256, str)
                or not isinstance(source_locator, str)):
            raise HTTPException(404, "visible synthetic source is unavailable")
        synthetic_allowed = (
            native_span_source_allowed(rights_bytes, "index", source_sha256)
            and native_span_source_allowed(rights_bytes, "query", source_sha256)
        )
        owner_read_allowed = current_owner_local_operation_allowed(
            owner_provider, tenant_id=principal.tenant_id, source_id=source_id,
            source_sha256=source_sha256, operation="read", request_id=request_id,
            source_locator=source_locator,
        )
        owner_index_allowed = current_owner_local_operation_allowed(
            owner_provider, tenant_id=principal.tenant_id, source_id=source_id,
            source_sha256=source_sha256, operation="index", request_id=request_id,
            source_locator=source_locator,
        )
        if not synthetic_allowed and not (owner_read_allowed and owner_index_allowed):
            raise HTTPException(404, "visible evidence is unavailable")
        stored = repository.get_request_import(principal.tenant_id, request_id, item_order)
        if (stored is None or str(stored["import"]["import_id"]) != str(selected_import_id)
                or stored.get("request_provenance", {}).get("source_sha256") != source_sha256
                or stored.get("request_provenance", {}).get("source_locator") != source_locator):
            raise HTTPException(404, "visible conversation is unavailable")
        if not synthetic_allowed and not (
            current_owner_local_operation_allowed(
                owner_provider, tenant_id=principal.tenant_id, source_id=source_id,
                source_sha256=source_sha256, operation="read", request_id=request_id,
                source_locator=source_locator,
            )
            and current_owner_local_operation_allowed(
                owner_provider, tenant_id=principal.tenant_id, source_id=source_id,
                source_sha256=source_sha256, operation="index", request_id=request_id,
                source_locator=source_locator,
            )
        ):
            raise HTTPException(404, "visible evidence is unavailable")
        embedding = getattr(app.state, "qwen_embedder", None)
        if embedding is None:
            raise HTTPException(503, "local synthetic search is not configured")
        try:
            query_vector = embedding.embed(request_body.query_text)
        except ValueError as error:
            raise HTTPException(422, "query cannot be embedded") from error
        evidence_rows = repository.get_request_evidence(principal.tenant_id, request_id, item_order)
        if evidence_rows is None:
            raise HTTPException(404, "visible evidence is stale or unavailable")
        try:
            for evidence_row in evidence_rows:
                if evidence_row.get("source_role") != "user":
                    continue
                repository.index_evidence_span(
                    principal.tenant_id, request_id, item_order,
                    evidence_row["evidence_id"], embedding_version=EMBEDDING_VERSION,
                    vector=lambda text=evidence_row["exact_text"]: embedding.embed(text),
                    rights_manifest_bytes=rights_bytes if synthetic_allowed else None,
                    owner_local_rights_provider=(None if synthetic_allowed else owner_provider),
                )
        except ValueError as error:
            raise HTTPException(404, "visible evidence is stale or unavailable") from error
        result = repository.search_keyword_vector_fusion(
            principal.tenant_id, request_id, item_order,
            source_id=source_id, source_revision=source_revision, source_sha256=source_sha256,
            query_text=request_body.query_text, query_vector=query_vector,
            embedding_version=EMBEDDING_VERSION,
            rights_manifest_bytes=rights_bytes if synthetic_allowed else None,
            owner_local_rights_provider=(None if synthetic_allowed else owner_provider),
            start_utc=start_utc, end_utc=end_utc,
        )
        if not result.matches:
            request.state.search_metric_outcome = "abstain"
            return VisibleFusionSearchResponse(
                decision="abstain", source="approved_synthetic", reason=result.decision,
                matches=(),
            )
        request.state.search_metric_outcome = result.decision
        matches = tuple(VisibleFusionMatchResponse(
            match_number=index, slot_id=hit.slot_id, exact_text=hit.exact_text, source_role="user",
            start_offset=hit.start_offset, end_offset=hit.end_offset,
            direct_match=hit.direct_match, similarity=hit.similarity,
            brightness=hit.brightness, reason="approved_synthetic_evidence",
        ) for index, hit in enumerate(result.matches, start=1))
        return VisibleFusionSearchResponse(
            decision=result.decision, source="approved_synthetic", reason=None, matches=matches,
        )
