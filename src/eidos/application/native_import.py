"""Native export import, lifecycle, aliases and deletion."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable

from eidos.ingestion.native import NativeItemOutcome, parse_native_exports
from eidos.ingestion.parser import PARSER_VERSION, IngestedConversation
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

def prepare_native_export_items(
    exports: Iterable[tuple[str, bytes]], *, export_namespace: str, import_intent: str = "native-export",
):
    """Parse actual native exports into the same durable request item contract."""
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

    return batch, tuple(native_items)


def import_native_exports(
    exports: Iterable[tuple[str, bytes]], *, export_namespace: str,
    tenant_id: str, request_id: str, repository: PostgresRepository,
    import_intent: str = "native-export",
) -> NativeImportResult:
    """Run native parsing through the durable request, job and outbox lifecycle."""
    batch, native_items = prepare_native_export_items(
        exports, export_namespace=export_namespace, import_intent=import_intent)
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


def import_native_prepared_item(
    item: NativeRequestItem, parser_outcome: NativeItemOutcome, *,
    tenant_id: str, request_id: str, repository: PostgresRepository,
) -> NativeImportResult:
    """Persist one already-parsed conversation through the same Native lifecycle."""
    if not isinstance(item, NativeRequestItem):
        raise TypeError("prepared Native item is required")
    single_item = NativeRequestItem(
        item_order=0,
        disposition=item.disposition,
        source_id=item.source_id,
        source_revision=item.source_revision,
        source_sha256=item.source_sha256,
        source_locator=item.source_locator,
        import_intent=item.import_intent,
        parser_version=item.parser_version,
        contract_version=item.contract_version,
        conversation=item.conversation,
        quarantine_reason=item.quarantine_reason,
    )
    repository.prepare_native_request(tenant_id, request_id, (single_item,))
    request = repository.process_native_request(tenant_id, request_id, (single_item,))
    status = repository.get_request_item_status(tenant_id, request_id, 0)
    if status is None:
        raise RuntimeError("processed Native item is missing")
    outcome = NativeRequestItemOutcome(
        item_order=item.item_order,
        conversation_id=(item.conversation.conversation_id if item.conversation else None),
        source_id=item.source_id,
        source_revision=item.source_revision,
        source_sha256=item.source_sha256,
        source_locator=item.source_locator,
        disposition=item.disposition,
        item_outcome=status.item_outcome,
        reason_code=(item.quarantine_reason or status.reason_code or parser_outcome.reason_code),
    )
    return NativeImportResult(request, (outcome,), (parser_outcome,))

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
