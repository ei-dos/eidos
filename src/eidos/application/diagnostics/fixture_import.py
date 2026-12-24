"""Validated fixture ingestion for explicit historical diagnostic runs."""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from hashlib import sha256
from typing import Iterable, Mapping, Sequence

from eidos.ingestion.parser import M2_CONTRACT_VERSION, M2_PARSER_VERSION, PARSER_VERSION, parse_documents
from eidos.storage import ImportResult, PostgresRepository, QuarantineResult


@dataclass(frozen=True)
class PipelineResult:
    """The imports and invalid records produced by one input batch."""

    imports: tuple[ImportResult, ...]
    quarantined: tuple[QuarantineResult, ...]
    import_validation: Mapping[str, "ValidationOutcome"] = field(default_factory=dict)
    quarantine_validation: Mapping[str, "ValidationOutcome"] = field(default_factory=dict)

@dataclass(frozen=True)
class ValidationOutcome:
    """Contract/version verdict associated with a CLI import or quarantine."""

    decision: str
    contract_version: str | None
    parser_version: str | None
    reason: str | None = None

def import_fixture_documents(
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
    import_validation: dict[str, ValidationOutcome] = {}
    quarantine_validation: dict[str, ValidationOutcome] = {}
    grouped: dict[str, list[bytes]] = {}
    for payload, intent in zip(inputs, intents, strict=True):
        grouped.setdefault(intent, []).append(payload)
    # Parse each intent independently so replay collapse never crosses an
    # approved import-intent boundary.
    for intent, intent_payloads in grouped.items():
        accepted, parser_quarantines = parse_documents(intent_payloads, import_intent=intent)
        for item in accepted:
            import_result = repository.import_conversation(tenant_id, item)
            imports_list.append(import_result)
            if item.provenance.contract_version == M2_CONTRACT_VERSION:
                import_validation[str(import_result.import_id)] = ValidationOutcome(
                    "quarantined" if import_result.status == "quarantined" else "valid",
                    M2_CONTRACT_VERSION,
                    M2_PARSER_VERSION,
                    import_result.quarantine_reason,
                )
        if parser_quarantines:
            persisted = repository.persist_parser_quarantines(tenant_id, parser_quarantines)
            quarantined_list.extend(persisted)
            selectors_by_digest = _contract_selectors_by_digest(
                intent_payloads, (record.source_sha256_utf8 for record in parser_quarantines)
            )
            for record, outcome in zip(parser_quarantines, persisted, strict=True):
                selector = selectors_by_digest[record.source_sha256_utf8]
                if selector == "m1":
                    continue
                contract_version, parser_version = _versions_for_selector(selector)
                quarantine_validation[str(outcome.record_id)] = ValidationOutcome(
                    "quarantined", contract_version, parser_version, record.reason
                )
    imports, quarantined = tuple(imports_list), tuple(quarantined_list)
    return PipelineResult(
        imports=imports,
        quarantined=quarantined,
        import_validation=import_validation,
        quarantine_validation=quarantine_validation,
    )

def _contract_selectors_by_digest(
    payloads: Sequence[bytes], source_digests: Iterable[str]
) -> dict[str, str | None]:
    """Resolve contract selectors once per quarantined payload digest."""
    needed = set(source_digests)
    selectors: dict[str, str | None] = {}
    for payload in payloads:
        if not isinstance(payload, bytes):
            continue
        digest = sha256(payload).hexdigest()
        if digest not in needed or digest in selectors:
            continue
        try:
            document = json.loads(payload.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            selectors[digest] = None
            continue
        selectors[digest] = document.get("contract_version") if isinstance(document, dict) else None
    return {digest: selectors.get(digest) for digest in needed}

def _versions_for_selector(selector: str | None) -> tuple[str | None, str | None]:
    if selector == M2_CONTRACT_VERSION:
        return M2_CONTRACT_VERSION, M2_PARSER_VERSION
    if selector == "m1":
        return "m1", PARSER_VERSION
    return None, None
