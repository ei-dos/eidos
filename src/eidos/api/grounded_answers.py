"""Framework-neutral application adapter for synthetic grounded answers."""

from __future__ import annotations

from typing import Any, Protocol

from eidos.api.imports import ApplicationResponse
from eidos.ingestion.synthetic_import_coordinator import TrustedPrincipal
from eidos.retrieval import answer_synthetic_fixture


class GroundedAnswerRepository(Protocol):
    """Tenant-scoped candidate exploration records used by retrieval."""

    def list_candidate_exploration_records_for_import(
        self, user_id: str, source_import_id: str
    ) -> list[dict[str, Any]]: ...


class GroundedAnswerApplication:
    """Expose deterministic answers over one authenticated synthetic import."""

    def __init__(self, *, repository: GroundedAnswerRepository) -> None:
        self.repository = repository

    def answer(
        self,
        question: str,
        *,
        principal: TrustedPrincipal,
        source_import_id: str,
        dimension_id: str | None = None,
        source_message_id: str | None = None,
        time_from: str | None = None,
        time_to: str | None = None,
    ) -> ApplicationResponse:
        """Return a grounded answer or stable abstention without side effects."""
        if (
            not isinstance(principal, TrustedPrincipal)
            or not principal.authenticated
            or not isinstance(principal.tenant_id, str)
            or not principal.tenant_id
        ):
            return ApplicationResponse(401, {"error": "principal_required"})
        if not isinstance(source_import_id, str) or not source_import_id:
            return ApplicationResponse(400, {"error": "input_validation"})
        if not isinstance(question, str) or not question.strip():
            return ApplicationResponse(400, {"error": "input_validation"})
        if any(
            value is not None and (not isinstance(value, str) or not value)
            for value in (dimension_id, source_message_id, time_from, time_to)
        ):
            return ApplicationResponse(400, {"error": "input_validation"})

        try:
            result = answer_synthetic_fixture(
                self.repository,
                principal.tenant_id,
                source_import_id,
                question,
                dimension_id=dimension_id,
                source_message_id=source_message_id,
                time_from=time_from,
                time_to=time_to,
            )
        except ValueError:
            return ApplicationResponse(400, {"error": "input_validation"})

        return ApplicationResponse(200, result)
