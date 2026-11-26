"""Tenant-scoped import selection and cumulative Moonphase API contract."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import datetime, timezone
from typing import Any, Protocol

from eidos.api.imports import ApplicationResponse
from eidos.ingestion.synthetic_import_coordinator import TrustedPrincipal
from eidos.retrieval.multi_import import MultiImportSelectionContext, answer_selected_imports
from eidos.storage.repositories import RecordConflict, RecordNotFound, StorageValidationError


IMPORT_LIST_ROUTE = "/v1/imports"
MOONPHASE_ROUTE = "/v1/moon"
IMPORT_SELECTION_ROUTE = "/v1/moon/import-selection"
MOONPHASE_ANSWER_ROUTE = "/v1/moon/answer"
_IMPORT_STATUSES = frozenset({
    "created", "validating", "processing", "completed", "completed_with_errors",
    "failed", "cancelled", "deletion_pending", "deleted",
})
_MOONPHASE_STATES = frozenset({"updating", "completed", "failed"})
_COUNT_KEYS = ("accepted", "rejected", "unsupported", "quarantined")
_ERROR_CATEGORIES = frozenset({
    "input_validation", "unsupported_content", "schema_validation", "consent",
    "storage", "transient_infrastructure", "permanent_processing",
})


class MoonphaseStorage(Protocol):
    """Tenant-scoped persistence operations implemented by canonical storage."""

    def list_imports(self, user_id: str, *, cursor: str | None, limit: int) -> Mapping[str, Any]: ...

    def get_import_selection(self, user_id: str) -> Mapping[str, Any] | None: ...

    def replace_import_selection(
        self, user_id: str, selected_import_ids: Sequence[str], *, expected_version: int,
        idempotency_key: str, route: str,
    ) -> Mapping[str, Any]: ...

    def get_moonphase_snapshot(self, user_id: str) -> Mapping[str, Any] | None: ...

    def get_import_lifecycle(self, user_id: str, source_import_id: str) -> Mapping[str, Any] | None: ...


def _principal_ok(principal: TrustedPrincipal) -> bool:
    return (
        isinstance(principal, TrustedPrincipal)
        and principal.authenticated
        and isinstance(principal.tenant_id, str)
        and bool(principal.tenant_id)
    )


def _timestamp(value: Any) -> str:
    if isinstance(value, datetime):
        if value.utcoffset() is None:
            raise ValueError("INVALID_TIMESTAMP")
        return value.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")
    if isinstance(value, str) and value:
        try:
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError as error:
            raise ValueError("INVALID_TIMESTAMP") from error
        if parsed.utcoffset() is None:
            raise ValueError("INVALID_TIMESTAMP")
        return parsed.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")
    raise ValueError("INVALID_TIMESTAMP")


def _nonnegative_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


def _safe_import(item: Mapping[str, Any], selection_version: int) -> dict[str, Any]:
    source_import_id = item.get("source_import_id")
    status = item.get("status")
    counts = item.get("counts")
    errors = item.get("safe_error_categories")
    included = item.get("included")
    item_version = item.get("selection_version", selection_version)
    if (
        not isinstance(source_import_id, str) or not source_import_id
        or status not in _IMPORT_STATUSES
        or not isinstance(counts, Mapping)
        or not isinstance(errors, Sequence) or isinstance(errors, (str, bytes))
        or not isinstance(included, bool)
        or not _nonnegative_int(item_version)
    ):
        raise ValueError("INVALID_IMPORT_LIST_RECORD")
    safe_counts = {key: counts.get(key) for key in _COUNT_KEYS}
    if any(not _nonnegative_int(value) for value in safe_counts.values()):
        raise ValueError("INVALID_IMPORT_LIST_RECORD")
    if any(not isinstance(value, str) for value in errors):
        raise ValueError("INVALID_IMPORT_LIST_RECORD")
    return {
        "source_import_id": source_import_id,
        "accepted_at": _timestamp(item.get("accepted_at")),
        "retention_due_at": _timestamp(item.get("retention_due_at")),
        "status": status,
        "counts": safe_counts,
        "safe_error_categories": sorted(set(errors) & _ERROR_CATEGORIES),
        "included": included,
        "selection_version": item_version,
    }


def _selection_result(value: Mapping[str, Any]) -> dict[str, Any]:
    state = value.get("status")
    selection_version = value.get("selection_version")
    snapshot_version = value.get("snapshot_version")
    if (
        state not in _MOONPHASE_STATES
        or not _nonnegative_int(selection_version)
        or not _nonnegative_int(snapshot_version)
    ):
        raise ValueError("INVALID_SELECTION_RESULT")
    return {
        "status": state,
        "selection_version": selection_version,
        "snapshot_version": snapshot_version,
    }


class MoonphaseApplication:
    """Validate selection commands and project safe, tenant-scoped responses."""

    def __init__(self, *, storage: MoonphaseStorage) -> None:
        self.storage = storage

    def list_imports(
        self, *, principal: TrustedPrincipal, cursor: str | None = None, limit: int = 50,
    ) -> ApplicationResponse:
        if not _principal_ok(principal):
            return ApplicationResponse(401, {"error": "principal_required"})
        if cursor is not None and (not isinstance(cursor, str) or not cursor or len(cursor) > 512):
            return ApplicationResponse(400, {"error": "input_validation"})
        if not isinstance(limit, int) or isinstance(limit, bool) or not 1 <= limit <= 100:
            return ApplicationResponse(400, {"error": "input_validation"})
        try:
            result = self.storage.list_imports(principal.tenant_id, cursor=cursor, limit=limit)
            selection = self.storage.get_import_selection(principal.tenant_id)
            if not isinstance(result, Mapping) or not isinstance(selection, Mapping):
                return ApplicationResponse(404, {"error": "not_found"})
            items = result.get("items")
            next_cursor = result.get("next_cursor")
            selection_version = selection.get("selection_version")
            if (
                not isinstance(items, Sequence) or isinstance(items, (str, bytes))
                or not _nonnegative_int(selection_version)
                or (next_cursor is not None and (not isinstance(next_cursor, str) or not next_cursor))
                or any(not isinstance(item, Mapping) for item in items)
            ):
                raise ValueError("INVALID_IMPORT_LIST")
            return ApplicationResponse(200, {
                "items": [_safe_import(item, selection_version) for item in items],
                "next_cursor": next_cursor,
                "selection_version": selection_version,
            })
        except (RecordConflict, RecordNotFound, StorageValidationError):
            return ApplicationResponse(404, {"error": "not_found"})
        except (ValueError, TypeError):
            return ApplicationResponse(500, {"error": "storage_response_invalid"})

    def replace_selection(
        self, body: Mapping[str, Any], *, principal: TrustedPrincipal, idempotency_key: str,
    ) -> ApplicationResponse:
        if not _principal_ok(principal):
            return ApplicationResponse(401, {"error": "principal_required"})
        if not isinstance(idempotency_key, str) or not idempotency_key.strip() or len(idempotency_key) > 256:
            return ApplicationResponse(400, {"error": "input_validation"})
        if not isinstance(body, Mapping) or set(body) != {"selected_import_ids", "expected_selection_version"}:
            return ApplicationResponse(400, {"error": "input_validation"})
        selected_ids = body.get("selected_import_ids")
        expected_version = body.get("expected_selection_version")
        if (
            not isinstance(selected_ids, list)
            or any(not isinstance(value, str) or not value for value in selected_ids)
            or len(selected_ids) > 1000
            or len(set(selected_ids)) != len(selected_ids)
            or not _nonnegative_int(expected_version)
        ):
            return ApplicationResponse(400, {"error": "input_validation"})
        try:
            result = self.storage.replace_import_selection(
                principal.tenant_id,
                selected_ids,
                expected_version=expected_version,
                idempotency_key=idempotency_key,
                route=IMPORT_SELECTION_ROUTE,
            )
            if not isinstance(result, Mapping):
                return ApplicationResponse(500, {"error": "storage_response_invalid"})
            response = _selection_result(result)
            return ApplicationResponse(202 if response["status"] == "updating" else 200, response)
        except RecordConflict as error:
            code = str(error)
            if "IDEMPOTENCY" in code:
                return ApplicationResponse(409, {"error": "idempotency_conflict"})
            if "VERSION" in code or "SELECTION" in code:
                return ApplicationResponse(409, {"error": "selection_conflict"})
            return ApplicationResponse(409, {"error": "selection_conflict"})
        except RecordNotFound:
            return ApplicationResponse(404, {"error": "not_found"})
        except StorageValidationError:
            return ApplicationResponse(422, {"error": "selection_invalid"})
        except (ValueError, TypeError):
            return ApplicationResponse(500, {"error": "storage_response_invalid"})

    def get_moonphase(self, *, principal: TrustedPrincipal) -> ApplicationResponse:
        if not _principal_ok(principal):
            return ApplicationResponse(401, {"error": "principal_required"})
        try:
            result = self.storage.get_moonphase_snapshot(principal.tenant_id)
            if not isinstance(result, Mapping):
                return ApplicationResponse(404, {"error": "not_found"})
            metadata = _selection_result(result)
            selected_ids = result.get("selected_import_ids")
            if (
                not isinstance(selected_ids, list)
                or any(not isinstance(value, str) or not value for value in selected_ids)
                or len(set(selected_ids)) != len(selected_ids)
            ):
                return ApplicationResponse(500, {"error": "storage_response_invalid"})
            if metadata["status"] != "completed":
                return ApplicationResponse(200, metadata | {"selected_import_ids": selected_ids, "observations": []})
            observations = result.get("observations")
            lineage = result.get("lineage")
            if (
                not isinstance(observations, list)
                or not isinstance(lineage, Mapping)
                or not _nonnegative_int(result.get("snapshot_selection_version"))
                or result["snapshot_selection_version"] != metadata["selection_version"]
                or lineage.get("selection_version") != metadata["selection_version"]
                or lineage.get("snapshot_version") != metadata["snapshot_version"]
                or lineage.get("selected_source_import_ids") != selected_ids
            ):
                return ApplicationResponse(200, {
                    **metadata, "status": "updating", "selected_import_ids": selected_ids, "observations": [],
                })
            return ApplicationResponse(200, {
                **metadata,
                "selected_import_ids": selected_ids,
                "observations": observations,
                "lineage": dict(lineage),
            })
        except (RecordConflict, RecordNotFound, StorageValidationError):
            return ApplicationResponse(404, {"error": "not_found"})
        except (ValueError, TypeError):
            return ApplicationResponse(500, {"error": "storage_response_invalid"})

    def answer(self, body: Mapping[str, Any], *, principal: TrustedPrincipal) -> ApplicationResponse:
        """Answer only from the latest selected snapshot and its exact evidence."""
        if not _principal_ok(principal):
            return ApplicationResponse(401, {"error": "principal_required"})
        if not isinstance(body, Mapping) or set(body) != {"question"}:
            return ApplicationResponse(400, {"error": "input_validation"})
        question = body.get("question")
        if not isinstance(question, str) or not question.strip() or len(question) > 1000:
            return ApplicationResponse(400, {"error": "input_validation"})
        try:
            stored = self.storage.get_moonphase_snapshot(principal.tenant_id)
            if not isinstance(stored, Mapping):
                return ApplicationResponse(404, {"error": "not_found"})
            metadata = _selection_result(stored)
            selected_ids = stored.get("selected_import_ids")
            if (
                not isinstance(selected_ids, list)
                or any(not isinstance(value, str) or not value for value in selected_ids)
                or len(set(selected_ids)) != len(selected_ids)
            ):
                return ApplicationResponse(500, {"error": "storage_response_invalid"})
            lifecycle: dict[str, Mapping[str, Any]] = {}
            source_messages: list[Mapping[str, Any]] = []
            for import_id in selected_ids:
                item = self.storage.get_import_lifecycle(principal.tenant_id, import_id)
                if isinstance(item, Mapping):
                    lifecycle[import_id] = {
                        "source_import_id": import_id,
                        "user_id": principal.tenant_id,
                        **item,
                    }
                messages = self.storage.list_messages(principal.tenant_id, import_id)
                if not isinstance(messages, list) or any(not isinstance(message, Mapping) for message in messages):
                    return ApplicationResponse(500, {"error": "storage_response_invalid"})
                source_messages.extend(messages)
            lineage = stored.get("lineage")
            if not isinstance(lineage, Mapping):
                lineage = {}
            observations = stored.get("observations")
            snapshot = {
                "status": "ready" if metadata["status"] == "completed" and observations else "empty",
                "observations": observations if isinstance(observations, list) else [],
                "lineage": dict(lineage),
            }
            context = MultiImportSelectionContext(
                tenant_id=principal.tenant_id,
                selected_source_import_ids=tuple(selected_ids),
                selection_version=metadata["selection_version"],
                snapshot_version=metadata["snapshot_version"],
                snapshot_selection_version=stored.get("snapshot_selection_version", -1),
                snapshot_status=metadata["status"],
                source_imports=lifecycle,
            )
            return ApplicationResponse(
                200, answer_selected_imports(question, context, snapshot, source_messages)
            )
        except (RecordConflict, RecordNotFound, StorageValidationError):
            return ApplicationResponse(404, {"error": "not_found"})
        except (ValueError, TypeError):
            return ApplicationResponse(400, {"error": "input_validation"})
