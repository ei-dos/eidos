"""The versioned ingestion-to-storage pipeline."""

from __future__ import annotations

import json
from dataclasses import dataclass, field, replace
from datetime import date, datetime
from hashlib import sha256
from typing import Iterable, Mapping, Sequence

from eidos.hlm import CATALOG_VERSION, RESOLVER_VERSION, HLMResolution, resolve_fixture_candidate
from eidos.hlm.resolver import CAREER_DATA_ENGINEERING, MUSIC_PREFERENCE
from eidos.hlm.resolver import resolve_native_catalog_utterance
from eidos.ingestion.parser import (
    EvidenceSpan,
    IngestedMessage,
    M2_CONTRACT_VERSION,
    M2_PARSER_VERSION,
    PARSER_VERSION,
    IngestedConversation,
    parse_documents,
    validate_evidence_span,
)
from eidos.ingestion.native import NativeItemOutcome, parse_native_exports
from eidos.moonphase import Snapshot, aggregate_fixture, utc_bounds_for_local_dates
from eidos.pdm import Membership, Observation, Unassigned, observation_from_evidence
from eidos.pdm.crosswalk import (
    ALTERNATE_CROSSWALK_VERSION,
    ALTERNATE_MAP_VERSION,
    CROSSWALK_VERSION,
    MAP_VERSION,
    OBSERVATION_RULE_VERSION,
    CrosswalkProjection,
    project_fixture_crosswalk,
)
from eidos.storage import ImportResult, NativeRequestItem, PostgresRepository, QuarantineResult
from eidos.storage.repository import RequestResult


_FIXTURE_SOURCE_ID = "synthetic:canonical-conversation"
_FIXTURE_SOURCE_DIGESTS = {
    "1": "cf931440ba044d7246b10a726f3fbad6ec98e092528e50f1ee5f4eb372242cc2",
    "2": "a23c5bccc02aadca70d751880e3307348ac8c30948f19747535c0528fb410f06",
}
_FIXTURE_SOURCE_KIND = "synthetic_fixture"
_SELECTION_VERSION = "pdm-selection:m2-fixture:v0.1.0"
_FIXTURE_EVIDENCE = {
    "E1": ("M1", "M1-P1", 0, 8, "1d28ff0ae2e57bbb181e1dd1157cf41d1c82ec17403d6a1e9bcf752d8eb46350"),
    "E2": ("M1", "M1-P1", 9, 25, "5f7a81bdbc1f31a58159d87f91b4071e792753e147412502614cdb90e944248b"),
    "E3": ("M2", "M2-P1", 0, 8, "1d28ff0ae2e57bbb181e1dd1157cf41d1c82ec17403d6a1e9bcf752d8eb46350"),
    "E4": ("M3", "M3-P1", 0, 3, "efd74d1b23b20a8832dbc931758efb4767593923e34eb9fd31d67a80736c91de"),
    "E5": ("M4", "M4-P1", 0, 8, "1d28ff0ae2e57bbb181e1dd1157cf41d1c82ec17403d6a1e9bcf752d8eb46350"),
}


@dataclass(frozen=True)
class StoredProjectionResult:
    """Raw-content-free result of the stored-source M4 projection."""

    request_id: str
    item_order: int
    import_id: str
    stored_snapshot_id: str
    content_snapshot_id: str
    project_replayed: bool
    snapshot_replayed: bool
    observation_count: int
    membership_count: int
    unassigned_count: int
    snapshot: Snapshot


@dataclass(frozen=True)
class StoredPdmSnapshotResult:
    """A date-range snapshot computed from the existing stored PDM projection."""

    request_id: str
    item_order: int
    import_id: str
    stored_snapshot_id: str
    replayed: bool
    snapshot: Snapshot


@dataclass(frozen=True)
class ActivePdmSnapshotResult:
    """Stored snapshot bound to one active alias set and selection generation."""

    aliases: tuple[tuple[str, int, str], ...]
    generation: int
    stored_snapshot_id: str
    replayed: bool
    observation_count: int
    membership_count: int
    unassigned_count: int
    snapshot: Snapshot


class StoredProjectionUnavailable(LookupError):
    """The selected request, import, or canonical stored PDM is not active."""


class InvalidSnapshotSelection(ValueError):
    """The requested inclusive local date range cannot form a valid UTC interval."""


@dataclass(frozen=True)
class PipelineResult:
    """The imports and invalid records produced by one input batch."""

    imports: tuple[ImportResult, ...]
    quarantined: tuple[QuarantineResult, ...]
    import_validation: Mapping[str, "ValidationOutcome"] = field(default_factory=dict)
    quarantine_validation: Mapping[str, "ValidationOutcome"] = field(default_factory=dict)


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
class NativePipelineResult:
    """Durable request result plus item outcomes for the accepted native items."""

    request: RequestResult
    outcomes: tuple[NativeRequestItemOutcome, ...]
    native_outcomes: tuple[NativeItemOutcome, ...]


@dataclass(frozen=True)
class ValidationOutcome:
    """Contract/version verdict associated with a CLI import or quarantine."""

    decision: str
    contract_version: str | None
    parser_version: str | None
    reason: str | None = None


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


def run_native_pipeline(
    exports: Iterable[tuple[str, bytes]], *, export_namespace: str,
    tenant_id: str, request_id: str, repository: PostgresRepository,
    import_intent: str = "native-export",
) -> NativePipelineResult:
    """Process native items through the durable request/job/outbox path.

    Accepted items retain exact export-file digests and structural locators.
    They are passed to native request methods directly, without serialization
    into internal payload bytes or a second parse.
    """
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
    for item_order, native_item in enumerate(native_items):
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
            reason_code=(native_item.quarantine_reason or status.reason_code),
        ))
    return NativePipelineResult(request=request, outcomes=tuple(outcomes),
                                native_outcomes=batch.outcomes)


def _contract_selector_for_digest(payloads: Sequence[bytes], source_digest: str) -> str | None:
    for payload in payloads:
        if not isinstance(payload, bytes):
            continue
        if sha256(payload).hexdigest() != source_digest:
            continue
        try:
            document = json.loads(payload.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            return None
        return document.get("contract_version") if isinstance(document, dict) else None
    return None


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


def serialize_result(result: PipelineResult) -> dict[str, object]:
    """Return a compact, raw-content-free JSON-compatible summary."""
    return {
        "imports": [
            {
                "import_id": str(item.import_id),
                "status": item.status,
                "replayed": item.replayed,
                "quarantine_reason": item.quarantine_reason,
                **_serialize_validation(result.import_validation.get(str(item.import_id))),
            }
            for item in result.imports
        ],
        "quarantined": [
            {
                "record_id": str(item.record_id),
                "status": item.status,
                "replayed": item.replayed,
                **_serialize_validation(result.quarantine_validation.get(str(item.record_id))),
            }
            for item in result.quarantined
        ],
    }


def _serialize_validation(outcome: ValidationOutcome | None) -> dict[str, object]:
    if outcome is None:
        return {}
    return {
        "validation_decision": outcome.decision,
        "contract_version": outcome.contract_version,
        "parser_version": outcome.parser_version,
        "validation_reason": outcome.reason,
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
        if part is None or not validate_evidence_span(part["text"], span, role=message.role):
            raise ValueError(f"stored evidence failed slice/digest validation: {span.evidence_id}")
        if span.evidence_id in spans:
            raise ValueError("stored request contains duplicate evidence identifiers")
        spans[span.evidence_id] = span
    return ingested_messages, spans


def _matches_fixture_evidence(
    evidence_id: str, span: EvidenceSpan, message: IngestedMessage, source_is_fixture: bool
) -> bool:
    expected = _FIXTURE_EVIDENCE.get(evidence_id)
    return bool(
        source_is_fixture
        and expected
        == (
            span.source_message_id,
            span.content_part_id,
            span.start,
            span.end,
            span.sha256_utf8,
        )
        and message.role == "user"
    )


def _is_pinned_fixture_source(source_id: str, source_revision: str, source_digest: str) -> bool:
    return (
        isinstance(source_id, str)
        and isinstance(source_revision, str)
        and isinstance(source_digest, str)
        and source_id == _FIXTURE_SOURCE_ID
        and _FIXTURE_SOURCE_DIGESTS.get(source_revision) == source_digest
    )


def _validate_selected_fixture_item(
    selected_item: Mapping[str, object] | None,
    *,
    expected_import_id: str | None = None,
) -> None:
    """Validate the selected alias before retrieving its stored import."""
    unavailable = StoredProjectionUnavailable("active stored projection was not found")
    if selected_item is None:
        raise unavailable
    import_id = selected_item.get("import_id")
    if (
        selected_item.get("item_status") != "accepted"
        or import_id is None
        or (expected_import_id is not None and str(import_id) != expected_import_id)
        or selected_item.get("source_id") != _FIXTURE_SOURCE_ID
        or not _is_pinned_fixture_source(
            selected_item.get("source_id"), selected_item.get("source_revision"),
            selected_item.get("source_sha256"),
        )
    ):
        raise unavailable


def _validate_selected_fixture_import(
    selected_item: Mapping[str, object],
    stored_import: Mapping[str, object] | None,
    *,
    exact_import_id: bool = False,
) -> Mapping[str, object]:
    """Validate stored import metadata against an already validated alias."""
    unavailable = StoredProjectionUnavailable("active stored projection was not found")
    if stored_import is None:
        raise unavailable
    imported = stored_import.get("import")
    if not isinstance(imported, Mapping):
        raise unavailable
    import_id = selected_item.get("import_id")
    if (
        imported.get("status") != "accepted"
        or imported.get("source_kind") != _FIXTURE_SOURCE_KIND
        or (imported.get("import_id") != import_id if exact_import_id
            else str(imported.get("import_id")) != str(import_id))
        or any(imported.get(key) != selected_item.get(key) for key in
               ("source_id", "source_revision", "source_sha256"))
    ):
        raise unavailable
    return imported


def _stored_message_fingerprints(stored: Mapping[str, object]) -> dict[tuple[str, str, str, str], tuple[object, ...]]:
    """Capture the complete persisted identity of each synthetic source message."""
    imported = stored["import"]
    if not isinstance(imported, Mapping):
        raise StoredProjectionUnavailable("canonical stored source is unavailable")
    source_id = imported.get("source_id")
    source_revision = imported.get("source_revision")
    source_digest = imported.get("source_sha256")
    source_namespace = imported.get("source_kind")
    conversation_id = imported.get("conversation_id")
    if (source_namespace != _FIXTURE_SOURCE_KIND or not isinstance(source_id, str)
            or not isinstance(source_revision, str) or not isinstance(source_digest, str)
            or not isinstance(conversation_id, str)
            or not _is_pinned_fixture_source(source_id, source_revision, source_digest)):
        raise StoredProjectionUnavailable("canonical stored source is unavailable")

    messages_by_id: dict[str, list[Mapping[str, object]]] = {}
    for row in stored["messages"]:
        if not isinstance(row, Mapping) or not isinstance(row.get("source_message_id"), str):
            raise StoredProjectionUnavailable("canonical stored source is unavailable")
        messages_by_id.setdefault(row["source_message_id"], []).append(row)
    evidence_by_message: dict[str, list[tuple[object, ...]]] = {}
    for row in stored["evidence"]:
        if not isinstance(row, Mapping) or not isinstance(row.get("source_message_id"), str):
            raise StoredProjectionUnavailable("canonical stored source is unavailable")
        evidence_by_message.setdefault(row["source_message_id"], []).append((
            row.get("evidence_id"), row.get("source_role"), row.get("content_part_id"),
            row.get("start_offset"), row.get("end_offset"), row.get("exact_text"),
            row.get("text_sha256"),
        ))

    fingerprints = {}
    for message_id, rows in messages_by_id.items():
        rows = sorted(rows, key=lambda row: (row.get("part_order") is None, row.get("part_order") or 0))
        first = rows[0]
        parts = tuple((
            row.get("part_order"), row.get("content_part_id"), row.get("part_type"),
            row.get("text_content"),
        ) for row in rows if row.get("content_part_id") is not None)
        repeated_fields = ("message_order", "role", "locator", "source_time_original",
                           "source_time_zone", "source_time_state", "source_time_utc")
        if any(any(row.get(field) != first.get(field) for field in repeated_fields) for row in rows[1:]):
            raise StoredProjectionUnavailable("conflicting stored source message")
        fingerprint = (
            source_namespace, source_id, conversation_id, message_id,
            first.get("message_order"), first.get("locator"), first.get("role"),
            first.get("source_time_original"), first.get("source_time_zone"),
            first.get("source_time_state"), _utc_text(first.get("source_time_utc")), parts,
            tuple(sorted(evidence_by_message.get(message_id, ()))),
        )
        fingerprints[(source_namespace, source_id, conversation_id, message_id)] = fingerprint

    if set(evidence_by_message) - set(messages_by_id):
        raise StoredProjectionUnavailable("canonical stored source evidence is unavailable")
    expected_messages = {"M1", "M2", "M3", "M4", "M5"} if source_revision == "1" else {"M2"}
    expected_evidence = {"E1", "E2", "E3", "E4", "E5"} if source_revision == "1" else {"E3"}
    if set(messages_by_id) != expected_messages or {row[0] for rows in evidence_by_message.values() for row in rows} != expected_evidence:
        raise StoredProjectionUnavailable("canonical stored source shape is unavailable")
    if source_revision == "2":
        expected_m2 = (
            _FIXTURE_SOURCE_KIND, _FIXTURE_SOURCE_ID, "C1", "M2", 1, "C1/M2", "user",
            "2026-01-02T09:00:00Z", "UTC", "known", "2026-01-02T09:00:00Z",
            ((0, "M2-P1", "text", "음악을 좋아해."),),
            (("E3", "user", "M2-P1", 0, 8, "음악을 좋아해.",
              "1d28ff0ae2e57bbb181e1dd1157cf41d1c82ec17403d6a1e9bcf752d8eb46350"),),
        )
        if fingerprints.get((_FIXTURE_SOURCE_KIND, _FIXTURE_SOURCE_ID, "C1", "M2")) != expected_m2:
            raise StoredProjectionUnavailable("canonical partial source message is unavailable")
    return fingerprints


def _validate_shared_source_message_fingerprints(
    fingerprints_by_import: Sequence[Mapping[tuple[str, str, str, str], tuple[object, ...]]],
) -> None:
    shared: dict[tuple[str, str, str, str], tuple[object, ...]] = {}
    for source_fingerprints in fingerprints_by_import:
        for identity, fingerprint in source_fingerprints.items():
            previous = shared.get(identity)
            if previous is not None and previous != fingerprint:
                raise StoredProjectionUnavailable("conflicting shared source message")
            shared[identity] = fingerprint


def _unsupported_resolution(
    evidence_id: str, source_id: str, source_revision: str, source_digest: str, span: EvidenceSpan
) -> HLMResolution:
    identity = "\0".join(
        (
            source_id,
            source_revision,
            source_digest,
            evidence_id,
            span.source_message_id,
            span.content_part_id,
            str(span.start),
            str(span.end),
            span.sha256_utf8,
        )
    )
    identity_digest = sha256(identity.encode("utf-8")).hexdigest()
    return HLMResolution(
        resolution_id=f"hlm-resolution:{RESOLVER_VERSION}:unsupported:{identity_digest}",
        evidence_id=evidence_id,
        catalog_version=CATALOG_VERSION,
        resolver_version=RESOLVER_VERSION,
        decision="abstain",
        concept_id=None,
        candidate_ids=(),
        reason_code="unsupported",
        confidence=None,
    )


def project_stored_request(
    repository: PostgresRepository,
    *,
    tenant_id: str,
    request_id: str,
    item_order: int,
    start_date: date,
    end_date: date,
    timezone_name: str,
) -> StoredProjectionResult:
    """Project one active completed stored import through the M4 fixture path."""
    request = repository.get_request(tenant_id, request_id)
    if request is None or request["request"]["status"] != "completed":
        raise ValueError("projection requires an active completed request")
    item = next((row for row in request["items"] if row["item_order"] == item_order), None)
    if item is None or item["item_status"] != "accepted" or item["import_id"] is None:
        raise ValueError("projection requires an accepted request item")

    stored = repository.get_request_import(tenant_id, request_id, item_order)
    if stored is None:
        raise ValueError("completed request item has no active stored import")
    imported = stored["import"]
    source_id = imported["source_id"]
    source_revision = imported["source_revision"]
    source_digest = imported["source_sha256"]
    import_id = imported["import_id"]
    if (
        item["import_id"] != import_id
        or item["source_id"] != source_id
        or item["source_revision"] != source_revision
        or item["source_sha256"] != source_digest
    ):
        raise ValueError("stored request item identity conflicts with its active import")

    if source_id == _FIXTURE_SOURCE_ID and not _is_pinned_fixture_source(source_id, source_revision, source_digest):
        raise ValueError("synthetic fixture source revision is not pinned")
    source_is_fixture = (
        imported["source_kind"] == _FIXTURE_SOURCE_KIND
        and _is_pinned_fixture_source(source_id, source_revision, source_digest)
    )
    source_is_native = imported["source_kind"] == "person_provided"
    messages, spans = _rehydrate_stored_evidence(stored)
    observations: list[Observation] = []
    for evidence_id, span in sorted(spans.items()):
        message = messages[span.source_message_id]
        if message.role != "user" or (source_is_fixture and evidence_id == "E6"):
            continue
        is_fixture_evidence = _matches_fixture_evidence(
            evidence_id, span, message, source_is_fixture
        )
        is_native_evidence = source_is_native and evidence_id.startswith("native-evidence:")

        def resolver(candidate_id: str, role: str) -> HLMResolution:
            if candidate_id == evidence_id and is_fixture_evidence:
                result = resolve_fixture_candidate(candidate_id, role)
                if isinstance(result, HLMResolution):
                    return result
            if candidate_id == evidence_id and is_native_evidence:
                result = resolve_native_catalog_utterance(candidate_id, role, span.text)
                if isinstance(result, HLMResolution):
                    return result
            return _unsupported_resolution(
                candidate_id, source_id, source_revision, source_digest, span
            )

        observation = observation_from_evidence(
            message,
            span,
            observation_id=f"pdm-observation:{evidence_id}",
            observation_type="direct_user",
            observation_version=OBSERVATION_RULE_VERSION,
            source_id=source_id,
            source_revision=source_revision,
            resolver=resolver,
        )
        if observation is not None:
            observations.append(observation)

    projection = project_fixture_crosswalk(observations)
    start_utc, end_utc = utc_bounds_for_local_dates(start_date, end_date, timezone_name)
    snapshot = aggregate_fixture(
        projection.observations,
        projection.memberships,
        projection.unassigned,
        selection_version=_SELECTION_VERSION,
        start_utc=start_utc,
        end_utc=end_utc,
        timezone_name=timezone_name,
    )
    persisted = repository.persist_pdm_projection(
        tenant_id,
        import_id,
        projection,
        map_version=MAP_VERSION,
        crosswalk_version=CROSSWALK_VERSION,
    )
    saved = repository.persist_moonphase_snapshot(
        tenant_id, snapshot, [(request_id, item_order)]
    )
    readback = repository.get_moonphase_snapshot(
        tenant_id, saved.stored_snapshot_id, request_id, item_order
    )
    if readback != snapshot:
        raise RuntimeError("persisted snapshot failed active readback")
    return StoredProjectionResult(
        request_id=request_id,
        item_order=item_order,
        import_id=str(import_id),
        stored_snapshot_id=saved.stored_snapshot_id,
        content_snapshot_id=snapshot.snapshot_id,
        project_replayed=persisted.replayed,
        snapshot_replayed=saved.replayed,
        observation_count=len(projection.observations),
        membership_count=len(projection.memberships),
        unassigned_count=len(projection.unassigned),
        snapshot=readback,
    )


def _validate_canonical_stored_projection(
    projection, *, import_source_id: str, import_source_revision: str,
    fixture_mode: str = "v0.1.0",
) -> None:
    expected_time = {
        "E1": ("known", "2026-01-01T09:00:00Z", "UTC", "2026-01-01T09:00:00Z"),
        "E2": ("known", "2026-01-01T09:00:00Z", "UTC", "2026-01-01T09:00:00Z"),
        "E3": ("known", "2026-01-02T09:00:00Z", "UTC", "2026-01-02T09:00:00Z"),
        "E4": ("known", "2026-01-02T10:00:00Z", "UTC", "2026-01-02T10:00:00Z"),
        "E5": ("unknown", None, None, None),
    }
    if import_source_revision not in _FIXTURE_SOURCE_DIGESTS:
        raise StoredProjectionUnavailable("canonical stored projection is unavailable")


    expected_evidence = (
        _FIXTURE_EVIDENCE if import_source_revision == "1"
        else {"E3": _FIXTURE_EVIDENCE["E3"]}
    )
    observations = {item.evidence_id: item for item in projection.observations}
    if len(observations) != len(projection.observations) or set(observations) != set(expected_evidence):
        raise StoredProjectionUnavailable("canonical stored projection is unavailable")

    expected_concepts = {
        "E1": MUSIC_PREFERENCE,
        "E2": CAREER_DATA_ENGINEERING,
        "E3": MUSIC_PREFERENCE,
        "E5": MUSIC_PREFERENCE,
    }
    for evidence_id, (message_id, part_id, start, end, digest) in expected_evidence.items():
        item = observations[evidence_id]
        if (
            item.observation_id != f"pdm-observation:{evidence_id}"
            or item.observation_version != OBSERVATION_RULE_VERSION
            or item.observation_type != "direct_user"
            or item.source_id != import_source_id
            or item.source_revision != import_source_revision
            or item.source_message_id != message_id
            or item.source_message_locator != f"C1/{message_id}"
            or item.content_part_id != part_id
            or item.source_role != "user"
            or item.evidence_start != start
            or item.evidence_end != end
            or item.evidence_sha256_utf8 != digest
            or (
                item.source_time_state,
                item.source_time_original,
                item.source_time_zone,
                item.source_time_utc,
            ) != expected_time[evidence_id]
        ):
            raise StoredProjectionUnavailable("canonical stored projection is unavailable")

        resolution = item.hlm_resolution
        if (
            resolution is None
            or resolution.resolution_id != f"hlm-resolution:{RESOLVER_VERSION}:{evidence_id}"
            or resolution.evidence_id != evidence_id
            or resolution.catalog_version != CATALOG_VERSION
            or resolution.resolver_version != RESOLVER_VERSION
            or resolution.confidence is not None
        ):
            raise StoredProjectionUnavailable("canonical stored projection is unavailable")
        if evidence_id == "E4":
            valid_resolution = (
                resolution.decision == "abstain"
                and resolution.concept_id is None
                and resolution.candidate_ids == ()
                and resolution.reason_code == "ambiguous"
            )
        else:
            valid_resolution = (
                resolution.decision == "mapped"
                and resolution.concept_id == expected_concepts[evidence_id]
                and resolution.candidate_ids == (expected_concepts[evidence_id],)
                and resolution.reason_code == "direct_support"
            )
        if not valid_resolution:
            raise StoredProjectionUnavailable("canonical stored projection is unavailable")

    if fixture_mode not in {"v0.1.0", "v0.2.0"}:
        raise StoredProjectionUnavailable("canonical stored projection is unavailable")
    alternate = fixture_mode == "v0.2.0"
    map_version = ALTERNATE_MAP_VERSION if alternate else MAP_VERSION
    crosswalk_version = ALTERNATE_CROSSWALK_VERSION if alternate else CROSSWALK_VERSION
    music_slot = "pdm:slot:fixture:alternate:music" if alternate else "pdm:slot:fixture:preferences:music"
    expected_slots = {
        "E1": music_slot,
        "E2": "pdm:slot:fixture:goals_aspirations:career:data-engineering",
        "E3": music_slot,
        "E5": music_slot,
    }
    expected_slots = {key: value for key, value in expected_slots.items() if key in expected_evidence}
    membership_rows = {
        (
            item.observation_id,
            item.slot_id,
            item.map_version,
            item.crosswalk_version,
            item.reason,
            float(item.weight),
        )
        for item in projection.memberships
    }
    expected_memberships = {
        (
            f"pdm-observation:{evidence_id}",
            slot_id,
            map_version,
            crosswalk_version,
            "fixture_direct_support",
            1.0,
        )
        for evidence_id, slot_id in expected_slots.items()
    }
    if (
        len(membership_rows) != len(projection.memberships)
        or membership_rows != expected_memberships
        or {(item.observation_id, item.reason) for item in projection.unassigned}
        != ({("pdm-observation:E4", "ambiguous")} if import_source_revision == "1" else set())
        or len(projection.unassigned) != (1 if import_source_revision == "1" else 0)
    ):
        raise StoredProjectionUnavailable("canonical stored projection is unavailable")

def _validate_native_selection(
    repository: PostgresRepository,
    *,
    tenant_id: str,
    request_id: str,
    item_order: int,
    selected_item: Mapping[str, object] | None,
    stored_import: Mapping[str, object] | None,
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
        or not status.selected
        or selected_item.get("item_status") != "accepted"
        or selected_item.get("native_disposition") not in {"accepted", "duplicate"}
        or selected_item.get("import_id") is None
        or str(selected_item.get("import_id")) != str(status.import_id)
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


def _native_projection_from_stored_import(
    imported: Mapping[str, object], stored_import: Mapping[str, object]
) -> CrosswalkProjection:
    """Recompute the bounded native HLM/crosswalk result from verified rows."""
    messages, spans = _rehydrate_stored_evidence(dict(stored_import))
    source_id = imported["source_id"]
    source_revision = imported["source_revision"]
    source_digest = imported["source_sha256"]
    observations: list[Observation] = []
    for evidence_id, span in sorted(spans.items()):
        message = messages[span.source_message_id]
        if message.role != "user" or not evidence_id.startswith("native-evidence:"):
            continue
        observation = observation_from_evidence(
            message,
            span,
            observation_id=f"pdm-observation:{evidence_id}",
            observation_type="direct_user",
            observation_version=OBSERVATION_RULE_VERSION,
            source_id=source_id,
            source_revision=source_revision,
            resolver=lambda candidate_id, role: resolve_native_catalog_utterance(
                candidate_id, role, span.text
            ) if candidate_id == evidence_id else _unsupported_resolution(
                candidate_id, source_id, source_revision, source_digest, span
            ),
        )
        if observation is not None:
            observations.append(observation)
    projection = project_fixture_crosswalk(observations)
    # The storage projection intentionally omits confidence; normalize the
    # in-memory result before exact readback comparison.
    normalized = tuple(
        replace(item, hlm_resolution=(replace(item.hlm_resolution, confidence=None)
                                      if item.hlm_resolution is not None else None))
        for item in projection.observations
    )
    return CrosswalkProjection(normalized, projection.memberships, projection.unassigned)


def project_stored_pdm_request(
    repository: PostgresRepository,
    *,
    tenant_id: str,
    request_id: str,
    item_order: int,
    start_date: date,
    end_date: date,
    timezone_name: str,
) -> StoredPdmSnapshotResult:
    """Persist a date-range snapshot from an active canonical stored PDM only.

    This path reads the existing PDM projection and never writes PDM state.
    """
    try:
        start_utc, end_utc = utc_bounds_for_local_dates(start_date, end_date, timezone_name)
    except (TypeError, ValueError) as error:
        raise InvalidSnapshotSelection("invalid local date range or IANA timezone") from error

    request = repository.get_request(tenant_id, request_id)
    if request is None or request["request"]["status"] != "completed":
        raise StoredProjectionUnavailable("active stored projection was not found")
    selected_item = next(
        (item for item in request["items"] if item["item_order"] == item_order), None
    )
    is_native_selection = (
        selected_item is not None
        and selected_item.get("native_disposition") in {"accepted", "duplicate"}
    )
    if not is_native_selection:
        _validate_selected_fixture_item(selected_item)
    stored_import = repository.get_request_import(tenant_id, request_id, item_order)
    if stored_import is None:
        raise StoredProjectionUnavailable("active stored projection was not found")
    if is_native_selection:
        imported = _validate_native_selection(
            repository,
            tenant_id=tenant_id,
            request_id=request_id,
            item_order=item_order,
            selected_item=selected_item,
            stored_import=stored_import,
        )
    else:
        _stored_message_fingerprints(stored_import)
        imported = _validate_selected_fixture_import(selected_item, stored_import, exact_import_id=True)

    projection = repository.get_pdm_projection(tenant_id, imported["import_id"])
    if projection is None:
        raise StoredProjectionUnavailable("active stored projection was not found")
    if is_native_selection:
        try:
            expected_projection = _native_projection_from_stored_import(imported, stored_import)
        except (KeyError, TypeError, ValueError) as error:
            raise StoredProjectionUnavailable("active stored projection was not found") from error
        if projection != expected_projection:
            raise StoredProjectionUnavailable("active stored projection was not found")
    else:
        _validate_canonical_stored_projection(
            projection,
            import_source_id=imported["source_id"],
            import_source_revision=imported["source_revision"],
        )
    snapshot = aggregate_fixture(
        projection.observations,
        projection.memberships,
        projection.unassigned,
        selection_version=_SELECTION_VERSION,
        start_utc=start_utc,
        end_utc=end_utc,
        timezone_name=timezone_name,
    )
    try:
        saved = repository.persist_moonphase_snapshot(
            tenant_id, snapshot, [(request_id, item_order)]
        )
    except ValueError as error:
        # The request/source may have been deleted after the PDM read completed.
        raise StoredProjectionUnavailable("active stored projection was not found") from error

    readback = repository.get_moonphase_snapshot(
        tenant_id, saved.stored_snapshot_id, request_id, item_order
    )
    if readback is None:
        raise StoredProjectionUnavailable("active stored projection was not found")
    if readback != snapshot:
        raise RuntimeError("persisted snapshot failed active readback")
    return StoredPdmSnapshotResult(
        request_id=request_id,
        item_order=item_order,
        import_id=str(selected_item["import_id"]),
        stored_snapshot_id=saved.stored_snapshot_id,
        replayed=saved.replayed,
        snapshot=readback,
    )


def _merge_shared_stored_projections(
    projections: Sequence[CrosswalkProjection],
) -> tuple[tuple[Observation, ...], tuple[Membership, ...], tuple[Unassigned, ...]]:
    """Merge repeated source lineage, failing closed on any identity conflict."""
    observations_by_lineage = {}
    lineage_by_observation_id = {}
    memberships_by_observation: dict[str, set[Membership]] = {}
    unassigned_by_observation: dict[str, set[str]] = {}

    for projection in projections:
        local_ids = {item.observation_id for item in projection.observations}
        if len(local_ids) != len(projection.observations):
            raise StoredProjectionUnavailable("conflicting shared stored projection")
        for item in projection.observations:
            lineage = (
                item.source_id,
                item.evidence_id,
                item.source_message_id,
                item.content_part_id,
                item.evidence_start,
                item.evidence_end,
                item.evidence_sha256_utf8,
            )
            previous = observations_by_lineage.get(lineage)
            if previous is not None and replace(previous, source_revision=item.source_revision) != item:
                raise StoredProjectionUnavailable("conflicting shared stored projection")
            previous_lineage = lineage_by_observation_id.get(item.observation_id)
            if previous_lineage is not None and previous_lineage != lineage:
                raise StoredProjectionUnavailable("conflicting shared stored projection")
            observations_by_lineage[lineage] = item
            lineage_by_observation_id[item.observation_id] = lineage

        for item in projection.memberships:
            memberships_by_observation.setdefault(item.observation_id, set()).add(item)
        for item in projection.unassigned:
            unassigned_by_observation.setdefault(item.observation_id, set()).add(item.reason)

    if any(len(reasons) != 1 for reasons in unassigned_by_observation.values()):
        raise StoredProjectionUnavailable("conflicting shared stored projection")
    if set(memberships_by_observation) & set(unassigned_by_observation):
        raise StoredProjectionUnavailable("conflicting shared stored projection")
    if any(len(rows) > 1 for rows in memberships_by_observation.values()):
        raise StoredProjectionUnavailable("conflicting shared stored projection")

    observations = tuple(sorted(observations_by_lineage.values(), key=lambda item: item.evidence_id))
    memberships = tuple(sorted(
        (item for rows in memberships_by_observation.values() for item in rows),
        key=lambda item: (item.observation_id, item.slot_id),
    ))
    unassigned = tuple(sorted((
        Unassigned(observation_id=observation_id, reason=next(iter(reasons)))
        for observation_id, reasons in unassigned_by_observation.items()
    ), key=lambda item: item.observation_id))
    return observations, memberships, unassigned


def project_active_stored_pdm_selection(
    repository: PostgresRepository,
    *,
    tenant_id: str,
    start_date: date,
    end_date: date,
    timezone_name: str,
    fixture_mode: str = "v0.1.0",
) -> ActivePdmSnapshotResult:
    """Aggregate selected canonical stored PDM, optionally persisting fixture v0.2 remap rows."""
    if fixture_mode not in {"v0.1.0", "v0.2.0"}:
        raise InvalidSnapshotSelection("unsupported fixture mode")
    try:
        start_utc, end_utc = utc_bounds_for_local_dates(start_date, end_date, timezone_name)
    except (TypeError, ValueError) as error:
        raise InvalidSnapshotSelection("invalid local date range or IANA timezone") from error

    selection = repository.get_active_import_selection(tenant_id)
    if selection is None or not 1 <= len(selection.aliases) <= 2:
        raise StoredProjectionUnavailable("active stored projection selection was not found")
    aliases = tuple(sorted((request_id, order, str(import_id)) for request_id, order, import_id in selection.aliases))
    if len({(request_id, order) for request_id, order, _ in aliases}) != len(aliases):
        raise StoredProjectionUnavailable("active stored projection selection was not found")

    projections = []
    alternate_remaps = []
    source_fingerprints = []
    for request_id, item_order, selected_import_id in aliases:
        request = repository.get_request(tenant_id, request_id)
        if request is None or request["request"]["status"] not in {"completed", "completed_with_errors"}:
            raise StoredProjectionUnavailable("active stored projection was not found")
        selected_item = next((
            item for item in request["items"] if item["item_order"] == item_order
        ), None)
        _validate_selected_fixture_item(selected_item, expected_import_id=selected_import_id)
        stored_import = repository.get_request_import(tenant_id, request_id, item_order)
        imported = _validate_selected_fixture_import(selected_item, stored_import)
        source_fingerprints.append(_stored_message_fingerprints(stored_import))
        projection = repository.get_pdm_projection(tenant_id, imported["import_id"])
        if projection is None:
            raise StoredProjectionUnavailable("active stored projection was not found")
        _validate_canonical_stored_projection(
            projection,
            import_source_id=imported["source_id"],
            import_source_revision=imported["source_revision"],
        )
        if fixture_mode == "v0.2.0":
            alternate_projection = project_fixture_crosswalk(
                projection.observations, fixture_mode="v0.2.0"
            )
            _validate_canonical_stored_projection(
                alternate_projection,
                import_source_id=imported["source_id"],
                import_source_revision=imported["source_revision"],
                fixture_mode="v0.2.0",
            )
            alternate_remaps.append((imported, alternate_projection))
        else:
            projections.append(projection)

    _validate_shared_source_message_fingerprints(source_fingerprints)

    # Validate every selected alias before adding any v0.2 membership rows. The
    # observations and per-import source identities remain the existing v0.1 rows.
    for imported, alternate_projection in alternate_remaps:
        repository.persist_pdm_projection(
            tenant_id,
            imported["import_id"],
            alternate_projection,
            map_version=ALTERNATE_MAP_VERSION,
            crosswalk_version=ALTERNATE_CROSSWALK_VERSION,
        )
        projection = repository.get_pdm_projection(
            tenant_id,
            imported["import_id"],
            map_version=ALTERNATE_MAP_VERSION,
            crosswalk_version=ALTERNATE_CROSSWALK_VERSION,
        )
        if projection is None:
            raise StoredProjectionUnavailable("active alternate projection was not found")
        _validate_canonical_stored_projection(
            projection,
            import_source_id=imported["source_id"],
            import_source_revision=imported["source_revision"],
            fixture_mode="v0.2.0",
        )
        projections.append(projection)

    observations, memberships, unassigned = _merge_shared_stored_projections(projections)
    snapshot = aggregate_fixture(
        observations,
        memberships,
        unassigned,
        selection_version=_SELECTION_VERSION,
        start_utc=start_utc,
        end_utc=end_utc,
        timezone_name=timezone_name,
        fixture_mode=fixture_mode,
    )
    try:
        saved = repository.persist_moonphase_snapshot(
            tenant_id, snapshot, [(request_id, order) for request_id, order, _ in aliases]
        )
    except ValueError as error:
        raise StoredProjectionUnavailable("active stored projection selection changed") from error

    current = repository.get_active_import_selection(tenant_id)
    current_aliases = None if current is None else tuple(sorted(
        (request_id, order, str(import_id)) for request_id, order, import_id in current.aliases
    ))
    if current is None or current.generation != selection.generation or current_aliases != aliases:
        raise StoredProjectionUnavailable("active stored projection selection changed")
    readback = repository.get_moonphase_snapshot(
        tenant_id, saved.stored_snapshot_id, aliases[0][0], aliases[0][1]
    )
    if readback is None:
        raise StoredProjectionUnavailable("active stored projection selection is stale")
    if readback != snapshot:
        raise RuntimeError("persisted snapshot failed active readback")
    return ActivePdmSnapshotResult(
        aliases=aliases,
        generation=selection.generation,
        stored_snapshot_id=saved.stored_snapshot_id,
        replayed=saved.replayed,
        observation_count=len(observations),
        membership_count=len(memberships),
        unassigned_count=len(unassigned),
        snapshot=readback,
    )


def serialize_snapshot(snapshot: Snapshot | None) -> dict[str, object]:
    """Serialize stored snapshot state without disclosing source text."""
    if snapshot is None:
        return {"found": False, "snapshot": None}
    return {
        "found": True,
        "snapshot": {
            "snapshot_id": snapshot.snapshot_id,
            "status": snapshot.status,
            "selection_version": snapshot.selection_version,
            "map_version": snapshot.map_version,
            "crosswalk_version": snapshot.crosswalk_version,
            "formula_version": snapshot.formula_version,
            "geometry_version": snapshot.geometry_version,
            "start_utc": snapshot.start_utc.isoformat().replace("+00:00", "Z"),
            "end_utc": snapshot.end_utc.isoformat().replace("+00:00", "Z"),
            "timezone_name": snapshot.timezone_name,
            "active_cell_count": snapshot.active_cell_count,
            "unknown_time_observation_count": snapshot.unknown_time_observation_count,
            "unassigned_count": snapshot.unassigned_count,
            "cell_states": [
                {
                    "slot_id": cell.slot_id,
                    "coordinates": list(cell.coordinates),
                    "frequency": cell.frequency,
                    "brightness": cell.brightness,
                    "observation_count": cell.observation_count,
                    "observation_ids": list(cell.observation_ids),
                }
                for cell in snapshot.cell_states
            ],
            "unassigned": [
                {"observation_id": item.observation_id, "reason": item.reason}
                for item in snapshot.unassigned
            ],
        },
    }


def serialize_stored_projection(result: StoredProjectionResult) -> dict[str, object]:
    """Serialize the M4 completion summary and its verified snapshot readback."""
    return {
        "request_id": result.request_id,
        "item_order": result.item_order,
        "import_id": result.import_id,
        "stored_snapshot_id": result.stored_snapshot_id,
        "content_snapshot_id": result.content_snapshot_id,
        "project_replayed": result.project_replayed,
        "snapshot_replayed": result.snapshot_replayed,
        "observation_count": result.observation_count,
        "membership_count": result.membership_count,
        "unassigned_count": result.unassigned_count,
        "snapshot": serialize_snapshot(result.snapshot)["snapshot"],
    }
