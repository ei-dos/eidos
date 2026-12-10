"""The single M1 ingestion-to-storage pipeline."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable

from eidos.ingestion.parser import parse_documents
from eidos.storage import ImportResult, PostgresRepository, QuarantineResult


@dataclass(frozen=True)
class PipelineResult:
    """The imports and invalid records produced by one input batch."""

    imports: tuple[ImportResult, ...]
    quarantined: tuple[QuarantineResult, ...]


def run_pipeline(
    payloads: Iterable[bytes], *, tenant_id: str, repository: PostgresRepository
) -> PipelineResult:
    """Parse, persist accepted conversations, and persist parser quarantines.

    Quarantine records are persisted without requiring an accepted import, so
    malformed inputs never need fabricated message, conversation, or source IDs.
    """
    accepted, parser_quarantines = parse_documents(payloads)
    imports = tuple(repository.import_conversation(tenant_id, item) for item in accepted)
    quarantined = tuple(
        repository.persist_parser_quarantines(tenant_id, parser_quarantines)
    )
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
