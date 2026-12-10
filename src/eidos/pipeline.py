"""The single M1 ingestion-to-storage pipeline."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable, Sequence

from eidos.ingestion.parser import parse_documents
from eidos.storage import ImportResult, PostgresRepository, QuarantineResult


@dataclass(frozen=True)
class PipelineResult:
    """The imports and invalid records produced by one input batch."""

    imports: tuple[ImportResult, ...]
    quarantined: tuple[QuarantineResult, ...]


def run_pipeline(
    payloads: Iterable[bytes], *, tenant_id: str, repository: PostgresRepository,
    import_intents: Sequence[str] | None = None,
) -> PipelineResult:
    """Parse, persist accepted conversations, and persist parser quarantines.

    Quarantine records are persisted without requiring an accepted import, so
    malformed inputs never need fabricated message, conversation, or source IDs.
    """
    inputs = list(payloads)
    intents = list(import_intents) if import_intents is not None else ["development"] * len(inputs)
    if len(intents) != len(inputs):
        raise ValueError("import_intents must have exactly one value per input")
    imports_list: list[ImportResult] = []
    quarantined_list: list[QuarantineResult] = []
    grouped: dict[str, list[bytes]] = {}
    for payload, intent in zip(inputs, intents, strict=True):
        grouped.setdefault(intent, []).append(payload)
    # Parse each intent independently so replay collapse never crosses an
    # approved import-intent boundary.
    for intent, intent_payloads in grouped.items():
        accepted, parser_quarantines = parse_documents(intent_payloads, import_intent=intent)
        imports_list.extend(repository.import_conversation(tenant_id, item) for item in accepted)
        if parser_quarantines:
            quarantined_list.extend(repository.persist_parser_quarantines(tenant_id, parser_quarantines))
    imports, quarantined = tuple(imports_list), tuple(quarantined_list)
    return PipelineResult(imports=imports, quarantined=quarantined)


def serialize_result(result: PipelineResult) -> dict[str, object]:
    """Return a compact, raw-content-free JSON-compatible summary."""
    return {
        "imports": [
            {
                "import_id": str(item.import_id),
                "status": item.status,
                "replayed": item.replayed,
                "quarantine_reason": item.quarantine_reason,
            }
            for item in result.imports
        ],
        "quarantined": [
            {
                "record_id": str(item.record_id),
                "status": item.status,
                "replayed": item.replayed,
            }
            for item in result.quarantined
        ],
    }


def serialize_request_result(result) -> dict[str, object]:
    return {"request_id": result.request_id, "fingerprint": result.fingerprint,
            "status": result.status, "replayed": result.replayed}


def serialize_request_summary(summary: dict[str, object] | None) -> dict[str, object] | None:
    if summary is None:
        return None
    request = dict(summary["request"])
    for key in ("created_at", "updated_at"):
        if request.get(key) is not None:
            request[key] = request[key].isoformat()
    items = []
    for raw in summary["items"]:
        item = dict(raw)
        for key in ("import_id", "quarantine_record_id"):
            if item.get(key) is not None:
                item[key] = str(item[key])
        items.append(item)
    return {"request": request, "items": items}
