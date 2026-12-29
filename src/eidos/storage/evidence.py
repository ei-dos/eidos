"""Shared read-side source identity and exact evidence reconstruction.

All decisions operate on tenant-scoped repository rows. This module never
authorizes source rights or interprets content; callers enforce those gates.
"""
from __future__ import annotations

from datetime import datetime
from hashlib import sha256
from typing import TYPE_CHECKING, Any, Mapping

from eidos.ingestion.parser import EvidenceSpan, IngestedMessage, validate_evidence_span

if TYPE_CHECKING:
    from eidos.storage.repository import PostgresRepository


class StoredProjectionUnavailable(LookupError):
    """The selected request, import, or canonical stored PDM is not active."""


def _utc_text(value: object) -> str | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.isoformat().replace("+00:00", "Z")
    if isinstance(value, str):
        return value
    raise ValueError("stored source time has an unsupported type")


def _rehydrate_stored_evidence(
    stored: dict[str, object],
) -> tuple[dict[str, IngestedMessage], dict[str, EvidenceSpan]]:
    messages: dict[str, dict[str, object]] = {}
    for row in stored["messages"]:
        message_id = row["source_message_id"]
        message = messages.setdefault(
            message_id,
            {
                "source_message_id": message_id,
                "order": row["message_order"],
                "role": row["role"],
                "content_parts": [],
                "locator": row["locator"],
                "source_time_original": row["source_time_original"],
                "source_time_zone": row["source_time_zone"],
                "source_time_utc": _utc_text(row["source_time_utc"]),
            },
        )
        part_id = row["content_part_id"]
        if part_id is not None:
            part_data = row["part_data"]
            part = dict(part_data) if isinstance(part_data, Mapping) else {}
            part.update(
                {
                    "type": row["part_type"],
                    "content_part_id": part_id,
                    "text": row["text_content"],
                }
            )
            message["content_parts"].append(part)

    ingested_messages = {
        message_id: IngestedMessage(
            source_message_id=message["source_message_id"],
            order=message["order"],
            role=message["role"],
            content_parts=tuple(message["content_parts"]),
            locator=message["locator"],
            source_time_original=message["source_time_original"],
            source_time_zone=message["source_time_zone"],
            source_time_utc=message["source_time_utc"],
        )
        for message_id, message in messages.items()
    }

    spans: dict[str, EvidenceSpan] = {}
    for row in stored["evidence"]:
        span = EvidenceSpan(
            evidence_id=row["evidence_id"],
            source_message_id=row["source_message_id"],
            content_part_id=row["content_part_id"],
            start=row["start_offset"],
            end=row["end_offset"],
            text=row["exact_text"],
            sha256_utf8=row["text_sha256"],
        )
        message = ingested_messages.get(span.source_message_id)
        if message is None or row["source_role"] != message.role:
            raise ValueError("stored evidence role or source message does not match")
        part = next(
            (item for item in message.content_parts if item["content_part_id"] == span.content_part_id),
            None,
        )
        if (part is None or part.get("type") != "text"
                or not validate_evidence_span(part["text"], span, role=message.role)):
            raise ValueError(f"stored evidence failed slice/digest validation: {span.evidence_id}")
        if span.evidence_id in spans:
            raise ValueError("stored request contains duplicate evidence identifiers")
        spans[span.evidence_id] = span
    return ingested_messages, spans


def _validate_native_selection(
    repository: PostgresRepository,
    *,
    tenant_id: str,
    request_id: str,
    item_order: int,
    selected_item: Mapping[str, object] | None,
    stored_import: Mapping[str, object] | None,
    require_selected: bool = True,
) -> Mapping[str, object]:
    """Validate the active native alias and its exact request-file provenance.

    Native source namespace is identity metadata only. It is not used as a
    rights or approval signal; this check binds the selected request item to
    the active stored import and its verified native evidence.
    """
    unavailable = StoredProjectionUnavailable("active stored projection was not found")
    if selected_item is None or stored_import is None:
        raise unavailable
    status = repository.get_request_item_status(tenant_id, request_id, item_order)
    imported = stored_import.get("import")
    request_provenance = stored_import.get("request_provenance")
    if (
        status is None
        or (require_selected and not status.selected)
        or status.item_outcome not in {"accepted", "duplicate"}
        or selected_item.get("item_status") != "accepted"
        or selected_item.get("native_disposition") not in {"accepted", "duplicate"}
        or selected_item.get("import_id") is None
        or (require_selected and str(selected_item.get("import_id")) != str(status.import_id))
        or not isinstance(imported, Mapping)
        or imported.get("status") != "accepted"
        or imported.get("source_kind") != "person_provided"
        or imported.get("source_id") != selected_item.get("source_id")
        or imported.get("source_revision") != selected_item.get("source_revision")
        or imported.get("identity_sha256") != selected_item.get("identity_sha256")
        or not isinstance(imported.get("conversation_id"), str)
        or not imported.get("conversation_id")
        or not isinstance(request_provenance, Mapping)
        or request_provenance.get("source_sha256") != selected_item.get("source_sha256")
        or request_provenance.get("source_locator") != selected_item.get("source_locator")
    ):
        raise unavailable
    if not isinstance(imported.get("source_id"), str) or not imported["source_id"].startswith("chatgpt-native:"):
        raise unavailable
    return imported


def _exact_evidence_slice_matches(row: Mapping[str, Any]) -> bool:
    start, end = row["start_offset"], row["end_offset"]
    exact_text, content = row["exact_text"], row["text_content"]
    return (
        not isinstance(start, bool) and isinstance(start, int)
        and not isinstance(end, bool) and isinstance(end, int)
        and start >= 0 and end > start and isinstance(content, str)
        and end <= len(content) and isinstance(exact_text, str)
        and content[start:end] == exact_text
        and sha256(exact_text.encode("utf-8")).hexdigest() == row["text_sha256"]
    )
