"""Framework-neutral review use case over an injected tenant-scoped store."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from datetime import datetime
from typing import Any, Protocol

REVIEW_ACTIONS = frozenset({"accept", "edit", "hold", "reject"})


class ReviewFlowError(ValueError):
    """Stable, non-sensitive review validation failure."""

    def __init__(self, code: str) -> None:
        self.code = code
        super().__init__(code)


class ReviewRepository(Protocol):
    """Storage port; all methods must scope reads and writes to ``user_id``."""

    def get_observation_candidate(
        self, user_id: str, observation_candidate_id: str
    ) -> Mapping[str, Any] | None:
        """Return a candidate owned by the supplied tenant, if present."""

    def get_evidence_span(self, user_id: str, evidence_span_id: str) -> Mapping[str, Any] | None:
        """Return an evidence span owned by the supplied tenant, if present."""

    def append_review_intent(
        self, user_id: str, intent: Mapping[str, Any]
    ) -> Mapping[str, Any]:
        """Atomically append a canonical v1 annotation and assign revision lineage.

        The implementation must never update earlier annotations. It assigns the
        next revision and supersedes link atomically with the append operation.
        The intent contains ``user_annotation_id``, ``candidate_id``, ``action``,
        ``edited_claim``, ``interpretation``, ``recorded_at``, and
        ``evidence_span_ids``. Revision, supersession, tenant, and schema fields
        are assigned or validated by storage.
        """


class ReviewFlowService:
    """Validate review intent and append it without mutating the candidate."""

    def __init__(
        self,
        repository: ReviewRepository,
        *,
        id_factory: Callable[[], str],
        clock: Callable[[], str],
    ) -> None:
        self._repository = repository
        self._id_factory = id_factory
        self._clock = clock

    def review(
        self,
        user_id: str,
        observation_candidate_id: str,
        action: str,
        *,
        edited_claim: str | None = None,
        interpretation: str | None = None,
        evidence_span_ids: Sequence[str] = (),
    ) -> Mapping[str, Any]:
        """Append an accept/edit/hold/reject annotation for an owned candidate.

        Evidence links are only those explicitly supplied in this request.
        Edits require at least one explicit, validated span for the same
        candidate; existing machine evidence is never inherited automatically.
        """
        if not isinstance(user_id, str) or not user_id.strip():
            raise ReviewFlowError("AUTHENTICATED_USER_REQUIRED")
        if not isinstance(observation_candidate_id, str) or not observation_candidate_id.strip():
            raise ReviewFlowError("OBSERVATION_CANDIDATE_ID_REQUIRED")
        if not isinstance(action, str) or action not in REVIEW_ACTIONS:
            raise ReviewFlowError("INVALID_ANNOTATION_ACTION")
        if interpretation is not None and not isinstance(interpretation, str):
            raise ReviewFlowError("INVALID_ANNOTATION_INTERPRETATION")

        if action == "edit":
            if not isinstance(edited_claim, str) or not edited_claim.strip():
                raise ReviewFlowError("EDIT_REQUIRES_CLAIM")
            if not evidence_span_ids:
                raise ReviewFlowError("EDIT_REQUIRES_EXPLICIT_EVIDENCE")
        elif edited_claim is not None:
            raise ReviewFlowError("EDITED_CLAIM_REQUIRES_EDIT_ACTION")

        if isinstance(evidence_span_ids, (str, bytes)) or not isinstance(evidence_span_ids, Sequence):
            raise ReviewFlowError("INVALID_ANNOTATION_EVIDENCE_IDS")
        if any(not isinstance(item, str) or not item.strip() for item in evidence_span_ids):
            raise ReviewFlowError("INVALID_ANNOTATION_EVIDENCE_IDS")
        if len(set(evidence_span_ids)) != len(evidence_span_ids):
            raise ReviewFlowError("INVALID_ANNOTATION_EVIDENCE_IDS")

        candidate = self._repository.get_observation_candidate(user_id, observation_candidate_id)
        if candidate is None or candidate.get("user_id") != user_id:
            raise ReviewFlowError("OBSERVATION_CANDIDATE_NOT_FOUND")

        for evidence_span_id in evidence_span_ids:
            evidence = self._repository.get_evidence_span(user_id, evidence_span_id)
            if evidence is None or evidence.get("user_id") != user_id:
                raise ReviewFlowError("EVIDENCE_SPAN_NOT_FOUND")
            if evidence.get("observation_candidate_id") != observation_candidate_id:
                raise ReviewFlowError("ANNOTATION_EVIDENCE_CANDIDATE_MISMATCH")
            if evidence.get("validation_status") != "valid":
                raise ReviewFlowError("ANNOTATION_EVIDENCE_NOT_VALIDATED")

        annotation_id = self._id_factory()
        if not isinstance(annotation_id, str) or not annotation_id.strip():
            raise ReviewFlowError("INVALID_ANNOTATION_ID")
        recorded_at = self._clock()
        if not _is_timezone_aware_datetime(recorded_at):
            raise ReviewFlowError("INVALID_ANNOTATION_TIMESTAMP")

        intent = {
            "user_annotation_id": annotation_id,
            "candidate_id": observation_candidate_id,
            "action": action,
            "edited_claim": edited_claim,
            "interpretation": interpretation,
            "recorded_at": recorded_at,
            "evidence_span_ids": list(evidence_span_ids),
        }
        return self._repository.append_review_intent(user_id, intent)


def _is_timezone_aware_datetime(value: Any) -> bool:
    if not isinstance(value, str):
        return False
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return False
    return parsed.tzinfo is not None and parsed.utcoffset() is not None
