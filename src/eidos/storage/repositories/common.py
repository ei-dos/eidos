"""Shared repository value contracts, transaction helpers and identity rules.

These are used by the single PostgresRepository facade. They neither open a
second connection pool nor handle user-facing orchestration.
"""
from __future__ import annotations

import json
import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from hashlib import sha256
from typing import Any, Literal
from uuid import UUID

from sqlalchemy import text

from eidos.hlm import CATALOG_VERSION, RESOLVER_VERSION
from eidos.ingestion.parser import (
    CONTRACT_VERSION,
    PARSER_VERSION,
    IngestedConversation,
    QuarantineRecord,
    parse_documents,
)
from eidos.moonphase import Snapshot
from eidos.moonphase.domain import (
    ALTERNATE_GEOMETRY_VERSION,
    COORDINATES_BY_GEOMETRY,
    GEOMETRY_VERSION,
)
from eidos.moonphase.geometry import APPROVED_GEOMETRY_VERSION, load_approved_geometry
from eidos.paths import ONTOLOGY_CATALOG_ROOT
from eidos.pdm.approved_bridge import BRIDGE_CROSSWALK_VERSION
from eidos.pdm.crosswalk import (
    ALTERNATE_CROSSWALK_VERSION,
    ALTERNATE_MAP_VERSION,
    CROSSWALK_VERSION,
    MAP_VERSION,
    OBSERVATION_RULE_VERSION,
)
from eidos.pdm.meaning_catalog import APPROVED_MAP_VERSION, load_approved_catalog
from eidos.search import EvidenceSearchResult
from eidos.storage.evidence import _exact_evidence_slice_matches


@dataclass(frozen=True)
class ImportResult:
    """Outcome of a tenant-scoped import or replay."""

    import_id: UUID
    status: str
    replayed: bool
    quarantine_reason: str | None = None


@dataclass(frozen=True)
class QuarantineResult:
    """Outcome for a persisted parser-level quarantine record."""

    record_id: UUID
    status: Literal["stored", "replayed"]
    replayed: bool


@dataclass(frozen=True)
class RequestResult:
    request_id: str
    fingerprint: str
    status: str
    replayed: bool


@dataclass(frozen=True)
class NativeRequestItem:
    """One ordered native export item, including aliases and parser abstentions."""

    item_order: int
    disposition: Literal["accepted", "duplicate", "abstained"]
    source_id: str | None
    source_revision: str | None
    source_sha256: str
    source_locator: str
    import_intent: str
    parser_version: str
    contract_version: str
    conversation: IngestedConversation | None = None
    quarantine_reason: str | None = None


@dataclass(frozen=True)
class ImportJobClaim:
    request_id: str
    fingerprint: str
    state: str
    lease_token: UUID | None = None
    lease_expires_at: datetime | None = None
    outcome_status: str | None = None
    result_ids: tuple[dict[str, Any], ...] = ()
    event_id: UUID | None = None


class ImportJobBusyError(RuntimeError):
    """Raised when another process owns a live import lease."""


@dataclass(frozen=True)
class PdmPersistenceResult:
    observation_count: int
    membership_count: int
    unassigned_count: int
    replayed: bool


@dataclass(frozen=True)
class SnapshotPersistenceResult:
    stored_snapshot_id: str
    replayed: bool


@dataclass(frozen=True)
class ActiveImportSelection:
    generation: int
    aliases: tuple[tuple[str, int, UUID], ...]
    replayed: bool = False


@dataclass(frozen=True)
class RequestItemStatus:
    """Sanitized tenant-scoped status for one persisted request item."""

    request_id: str
    item_order: int
    request_phase: Literal[
        "received", "completed", "completed_with_errors", "quarantined", "cancelled"
    ]
    job_phase: Literal[
        "not_started", "not_recorded", "claimed", "retryable",
        "completed", "completed_with_errors", "quarantined", "cancelled",
    ]
    item_outcome: Literal["pending", "accepted", "duplicate", "quarantined", "cancelled"]
    reason_code: Literal["parser_quarantine", "identity_conflict"] | None
    selected: bool
    selection_generation: int | None
    import_id: str | None
    contract_version: str | None
    parser_version: str | None


@dataclass(frozen=True)
class SpanIndexWrite:
    index_id: UUID
    replayed: bool


@dataclass(frozen=True)
class SpanRightsWithdrawal:
    source_sha256: str
    rights_manifest_sha256: str
    withdrawn: bool


SPAN_RIGHTS_MANIFEST_SHA256 = "e6c23c54c561f9dc5122f0ba8e188abf53043775fd3e43ec6ef7f5582f93e8ca"
SPAN_UNICODE_RIGHTS_MANIFEST_SHA256 = "cd3933e08cc040fa220aee7bc022f42d5d0f2110b8730749553639b3816efb72"
# Bind each frozen native source payload to the exact manifest that approved
# it. This lets read paths enforce rights without consulting test fixtures or
# accepting a manifest hash from a different source cohort.
_SPAN_SOURCE_RIGHTS_MANIFEST_BY_SHA256 = {
    "840300de17ddf29ebd42ffa428a5e92c254899a78765dd090a3b26127fe06159": SPAN_RIGHTS_MANIFEST_SHA256,
    "6a6cf84185b50a94d97dfc09108b96d78601dddbb3292ef9d08ab5bf5790b904": SPAN_RIGHTS_MANIFEST_SHA256,
    "a84a2ae90b0b02dfae9b57c7422242f40d34d37df5b6970b342cd4b6b0cde7bd": SPAN_RIGHTS_MANIFEST_SHA256,
    "5030d8f777a9537dab8d5242362ae3d0812f1b2255b0d3ab99255900cc8b1dd3": SPAN_UNICODE_RIGHTS_MANIFEST_SHA256,
}
SPAN_TO_INDEX_TRANSFORM_VERSION = "whole-validated-span-v1"
_SPAN_RIGHTS_OPERATIONS = frozenset({"embed", "index", "query", "rebuild", "delete"})
_SPAN_RIGHTS_ALLOWED_PATHS = frozenset({
    "tests/ingestion/fixtures/native_chatgpt/export-a/conversations.json",
    "tests/ingestion/fixtures/native_chatgpt/export-b/conversations.json",
    "tests/storage/fixtures/native_m1_music.json",
})
_SPAN_UNICODE_RIGHTS_ALLOWED_PATHS = frozenset({
    "tests/storage/fixtures/native_unicode_music.json",
})


def _identified_evidence_search_result(
    *,
    tenant_id: str,
    source_id: str,
    source_revision: str,
    source_sha256: str,
    import_id: UUID,
    selection_generation: int,
    embedding_version: str | None,
    rights_sha: str | None,
    slot_id: str,
    start_utc: datetime | None,
    end_utc: datetime | None,
    decision: Literal["supported", "abstain"],
    claim: str | None,
    evidence: tuple[dict[str, Any], ...],
    unknown_time_evidence: tuple[dict[str, Any], ...],
    reason: Literal["insufficient", "unknown_time_only", "ambiguous", "unsupported"] | None,
    expected_result_id: str | None,
    span_transform_version: str | None = None,
) -> EvidenceSearchResult | None:
    normalized = {
        "contract": "eidos-evidence-search-v1",
        "tenant_id": tenant_id,
        "query": "music-preference",
        "filters": {
            "slot_id": slot_id,
            "start_utc": start_utc.isoformat() if start_utc is not None else None,
            "end_utc": end_utc.isoformat() if end_utc is not None else None,
        },
        "source": {
            "source_id": source_id,
            "source_revision": source_revision,
            "source_sha256": source_sha256,
            "import_id": str(import_id),
        },
        "selection_generation": selection_generation,
        "index": {"embedding_version": embedding_version, "rights_manifest_sha256": rights_sha},
        "policy": {
            "map_version": MAP_VERSION,
            "crosswalk_version": CROSSWALK_VERSION,
            "observation_version": OBSERVATION_RULE_VERSION,
            "catalog_version": CATALOG_VERSION,
            "resolver_version": RESOLVER_VERSION,
        },
        "evidence": [
            {"evidence_id": row["evidence_id"], "text_sha256": row["text_sha256"]}
            for row in (*evidence, *unknown_time_evidence)
        ],
        "decision": decision,
        "reason": reason,
    }
    if span_transform_version is not None:
        normalized["index"]["span_transform_version"] = span_transform_version
    digest = sha256(json.dumps(normalized, sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()
    result_id = f"esr_{digest}"
    if expected_result_id is not None and expected_result_id != result_id:
        return None
    return EvidenceSearchResult(decision, claim, evidence, unknown_time_evidence, reason, result_id)


_SNAPSHOT_PROJECTION_GEOMETRY = {
    (MAP_VERSION, CROSSWALK_VERSION): GEOMETRY_VERSION,
    (ALTERNATE_MAP_VERSION, ALTERNATE_CROSSWALK_VERSION): ALTERNATE_GEOMETRY_VERSION,
    (APPROVED_MAP_VERSION, BRIDGE_CROSSWALK_VERSION): APPROVED_GEOMETRY_VERSION,
}


def _lock_snapshot_request_aliases(connection: Any, tenant_id: str, stored_snapshot_id: str,
                                   request_id: str, item_order: int) -> tuple[list[Any], UUID] | None:
    """Validate the requested alias and lock source identities before active aliases."""
    refs = connection.execute(text(
        "SELECT request_id,item_order,import_id FROM eidos_moonphase_selection_refs "
        "WHERE tenant_id=:tenant AND stored_snapshot_id=:id ORDER BY request_id,item_order"
    ), {"tenant": tenant_id, "id": stored_snapshot_id}).mappings().all()
    ref_keys = {(row["request_id"], row["item_order"]) for row in refs}
    if not refs or (request_id, item_order) not in ref_keys:
        return None
    request_ids = sorted({row["request_id"] for row in refs})
    identities = connection.execute(text(
        "SELECT source_id,source_revision FROM eidos_import_request_items "
        "WHERE tenant_id=:tenant AND request_id=ANY(:requests)"
    ), {"tenant": tenant_id, "requests": request_ids}).mappings().all()
    _lock_identities(connection, [(tenant_id, row["source_id"], row["source_revision"]) for row in identities])
    if not _lock_active_snapshot_aliases(connection, tenant_id, [
        (row["request_id"], row["item_order"], row["import_id"]) for row in refs
    ]):
        return None
    selected_import_id = next(row["import_id"] for row in refs
                              if (row["request_id"], row["item_order"]) == (request_id, item_order))
    return refs, selected_import_id


def _snapshot_native_rights_are_current(connection: Any, tenant_id: str,
                                        stored_snapshot_id: str) -> bool:
    """Fence legacy snapshot reads after any tenant/source native-rights withdrawal."""
    rows = connection.execute(text(
        "SELECT DISTINCT i.source_kind,i.source_id,i.source_sha256,ri.source_sha256 AS item_source_sha256 "
        "FROM eidos_moonphase_selection_refs ref "
        "JOIN eidos_import_request_items ri ON ri.tenant_id=ref.tenant_id "
        "AND ri.request_id=ref.request_id AND ri.item_order=ref.item_order AND ri.import_id=ref.import_id "
        "JOIN eidos_imports i ON i.tenant_id=ref.tenant_id AND i.import_id=ref.import_id "
        "WHERE ref.tenant_id=:tenant AND ref.stored_snapshot_id=:snapshot"
    ), {"tenant": tenant_id, "snapshot": stored_snapshot_id}).mappings().all()
    native_sources = set()
    for row in rows:
        if row["source_id"].startswith("chatgpt-native:"):
            if row["source_kind"] != "person_provided" or not row["item_source_sha256"]:
                return False
            # Rights attach to the exact native export file carried by this
            # request item. A deduplicated import may have originated from a
            # different overlapping export file, so its conversation digest
            # is not required to equal this item's file digest.
            native_sources.add(row["item_source_sha256"])
    if not native_sources:
        return True
    rights = connection.execute(text(
        "SELECT source_sha256,state FROM eidos_native_span_rights "
        "WHERE tenant_id=:tenant AND source_sha256=ANY(:sources) FOR SHARE"
    ), {"tenant": tenant_id, "sources": sorted(native_sources)}).mappings().all()
    return not any(row["state"] == "withdrawn" for row in rights)


def _snapshot_slots(snapshot: Any) -> Mapping[str, tuple[float, float, float]] | None:
    """Return fixed geometry slots only for a recognized map/crosswalk pair."""
    pair = (snapshot["map_version"], snapshot["crosswalk_version"])
    geometry = _SNAPSHOT_PROJECTION_GEOMETRY.get(pair)
    if geometry is None or snapshot["geometry_version"] != geometry:
        return None
    if geometry == APPROVED_GEOMETRY_VERSION:
        catalog = load_approved_catalog(ONTOLOGY_CATALOG_ROOT)
        approved_geometry = load_approved_geometry(catalog)
        return {slot.production_id: slot.coordinates for slot in approved_geometry.slots}
    return COORDINATES_BY_GEOMETRY[geometry]


@dataclass(frozen=True)
class _RequestItem:
    item_order: int
    source_id: str | None
    source_revision: str | None
    source_sha256: str
    identity_sha256: str
    source_locator: str | None
    import_intent: str
    parser_version: str
    contract_version: str
    source_time_metadata: list[dict[str, str | None]]
    conversation: IngestedConversation | None
    quarantine: QuarantineRecord | None
    native_disposition: Literal["accepted", "duplicate", "abstained"] | None = None




def _set_tenant(connection: Any, tenant_id: str) -> None:
    connection.execute(text("SELECT set_config('eidos.tenant_id', :tenant_id, true)"), {"tenant_id": tenant_id})


def _required_tenant(tenant_id: str) -> str:
    if not isinstance(tenant_id, str) or not tenant_id.strip():
        raise ValueError("tenant_id must be a non-empty trusted tenant identifier")
    return tenant_id


def _required_request_id(request_id: str) -> str:
    if not isinstance(request_id, str) or not request_id.strip():
        raise ValueError("request_id must be a non-empty stable identifier")
    return request_id


def _valid_digest(value: str) -> bool:
    return len(value) == 64 and all(char in "0123456789abcdef" for char in value)


def _eligible_selection_evidence(row: Any) -> bool:
    start, end, exact_text, source_text = (
        row["start_offset"], row["end_offset"], row["exact_text"], row["text_content"]
    )
    if (
        row["source_role"] != "user" or row["message_role"] != "user" or row["part_type"] != "text"
        or isinstance(start, bool) or not isinstance(start, int)
        or isinstance(end, bool) or not isinstance(end, int)
        or start < 0 or end <= start or end > len(source_text)
        or exact_text != source_text[start:end]
        or not isinstance(exact_text, str)
        or sha256(exact_text.encode("utf-8")).hexdigest() != row["text_sha256"]
    ):
        return False
    if row["source_time_state"] == "unknown":
        return row["source_time_utc"] is None
    if row["source_time_state"] == "known":
        return row["source_time_utc"] is not None
    return False


def _snapshot_selection_is_current(
    connection: Any, tenant_id: str, snapshot: Any, snapshot_refs: Sequence[Any]
) -> bool:
    active = connection.execute(text(
        "SELECT generation FROM eidos_active_import_selections WHERE tenant_id=:tenant FOR SHARE"
    ), {"tenant": tenant_id}).mappings().one_or_none()
    if active is None:
        return snapshot["active_selection_generation"] is None
    if snapshot["active_selection_generation"] != active["generation"]:
        return False
    active_refs = tuple((row["request_id"], row["item_order"], row["import_id"])
                        for row in connection.execute(text(
                            "SELECT request_id,item_order,import_id FROM eidos_active_import_selection_refs "
                            "WHERE tenant_id=:tenant ORDER BY request_id,item_order FOR SHARE"
                        ), {"tenant": tenant_id}).mappings())
    stored_refs = tuple((row["request_id"], row["item_order"], row["import_id"]) for row in snapshot_refs)
    return active_refs == stored_refs


def _lock_active_snapshot_aliases(
    connection: Any, tenant_id: str, aliases: Sequence[tuple[str, int, UUID]]
) -> bool:
    request_ids = sorted({request_id for request_id, _, _ in aliases})
    request_rows = connection.execute(text(
        "SELECT request_id,status FROM eidos_import_requests WHERE tenant_id=:tenant "
        "AND request_id=ANY(:requests) ORDER BY request_id FOR SHARE"
    ), {"tenant": tenant_id, "requests": request_ids}).mappings().all()
    request_statuses = {row["request_id"]: row["status"] for row in request_rows}
    if len(request_statuses) != len(request_ids):
        return False

    import_ids = sorted({import_id for _, _, import_id in aliases}, key=str)
    import_rows = connection.execute(text(
        "SELECT import_id,status,source_id,source_revision,identity_sha256 FROM eidos_imports "
        "WHERE tenant_id=:tenant AND import_id=ANY(:imports) ORDER BY import_id FOR SHARE"
    ), {"tenant": tenant_id, "imports": import_ids}).mappings().all()
    imports = {row["import_id"]: row for row in import_rows}
    if len(imports) != len(import_ids):
        return False

    for request_id, order, expected_import_id in sorted(aliases, key=lambda alias: (alias[0], alias[1])):
        item = connection.execute(text(
            "SELECT import_id,source_id,source_revision,identity_sha256 FROM eidos_import_request_items "
            "WHERE tenant_id=:tenant AND request_id=:request AND item_order=:order FOR SHARE"
        ), {"tenant": tenant_id, "request": request_id, "order": order}).mappings().one_or_none()
        imported = imports[expected_import_id]
        if (item is None or request_statuses[request_id] not in {"completed", "completed_with_errors"}
                or imported["status"] != "accepted" or item["import_id"] != expected_import_id
                or item["source_id"] != imported["source_id"]
                or item["source_revision"] != imported["source_revision"]
                or item["identity_sha256"] != imported["identity_sha256"]):
            return False
    return True


def _lock_identity(connection: Any, tenant_id: str, source_id: str | None, revision: str | None) -> None:
    if source_id is None or revision is None:
        return
    key = "\x1f".join((tenant_id, source_id, revision))
    connection.execute(text("SELECT pg_advisory_xact_lock(hashtextextended(:key,0))"), {"key": key})


def _lock_identities(connection: Any, identities: Sequence[tuple[str, str | None, str | None]]) -> None:
    for tenant_id, source_id, revision in sorted({item for item in identities if item[1] and item[2]}):
        _lock_identity(connection, tenant_id, source_id, revision)


def _source_time_metadata(conversation: IngestedConversation) -> list[dict[str, str | None]]:
    return [{
        "source_message_id": message.source_message_id,
        "original": message.source_time_original,
        "zone": message.source_time_zone,
        "utc": message.source_time_utc,
    } for message in conversation.messages]


def _prepare_items(payloads: Sequence[bytes], intents: Sequence[str] | None) -> list[_RequestItem]:
    if intents is None:
        intents = ["development"] * len(payloads)
    if len(payloads) != len(intents):
        raise ValueError("import_intents must have exactly one value per input")
    conflicts: dict[str, set[tuple[str, str]]] = {}
    grouped: dict[str, list[bytes]] = {}
    for payload, intent in zip(payloads, intents, strict=True):
        grouped.setdefault(intent, []).append(payload)
    for intent, group in grouped.items():
        _, group_quarantines = parse_documents(group, import_intent=intent)
        conflicts[intent] = {
            (record.source_id, record.source_revision)
            for record in group_quarantines
            if record.source_id is not None and record.source_revision is not None
            and "conflicting payloads for same source ID and revision" in record.reason
        }

    prepared: list[_RequestItem] = []
    for order, (payload, intent) in enumerate(zip(payloads, intents, strict=True)):
        accepted, quarantined = parse_documents([payload], import_intent=intent)
        conversation = accepted[0] if accepted else None
        quarantine = quarantined[0] if quarantined else None
        identity = ((conversation.provenance.source_id, conversation.provenance.source_revision)
                    if conversation else ((quarantine.source_id, quarantine.source_revision) if quarantine else None))
        if identity is not None and identity in conflicts[intent]:
            digest = conversation.provenance.source_sha256_utf8 if conversation else quarantine.source_sha256_utf8
            quarantine = QuarantineRecord(identity[0], identity[1],
                "conflicting payloads for same source ID and revision", digest)
            # Keep valid source-time/version metadata in the fingerprint, but
            # classify the item as parser quarantine for persistence.
            original_conversation = conversation
            conversation = None
        else:
            original_conversation = conversation
        if conversation is not None:
            provenance = conversation.provenance
            source_id, revision, digest = provenance.source_id, provenance.source_revision, provenance.source_sha256_utf8
            contract, parser = provenance.contract_version, provenance.parser_version
            metadata = _source_time_metadata(conversation)
        else:
            assert quarantine is not None
            source_id, revision, digest = quarantine.source_id, quarantine.source_revision, quarantine.source_sha256_utf8
            if original_conversation is not None:
                contract = original_conversation.provenance.contract_version
                parser = original_conversation.provenance.parser_version
                metadata = _source_time_metadata(original_conversation)
            else:
                contract, parser = CONTRACT_VERSION, PARSER_VERSION
                metadata = []
        if not isinstance(intent, str) or not intent.strip():
            raise ValueError("import_intent must be a non-empty string")
        prepared.append(_RequestItem(
            order, source_id, revision, digest, digest,
            None,
            intent, parser, contract, metadata, conversation, quarantine,
        ))
    if not prepared:
        raise ValueError("an import request must contain at least one input")
    return prepared


def _prepare_native_request_items(
    items: Sequence[NativeRequestItem | IngestedConversation],
) -> list[_RequestItem]:
    if not isinstance(items, Sequence) or not items:
        raise ValueError("an import request must contain at least one native item")
    prepared: list[_RequestItem] = []
    identity_digests: dict[tuple[str, str], str] = {}
    for order, value in enumerate(items):
        if isinstance(value, IngestedConversation):
            provenance = value.provenance
            native_item = NativeRequestItem(
                order, "accepted", provenance.source_id, provenance.source_revision,
                provenance.source_sha256_utf8, provenance.source_locator,
                provenance.import_intent, provenance.parser_version, provenance.contract_version,
                conversation=value,
            )
        elif isinstance(value, NativeRequestItem):
            native_item = value
        else:
            raise TypeError("native request items must be parsed conversations or NativeRequestItem values")
        if isinstance(native_item.item_order, bool) or native_item.item_order != order:
            raise ValueError("native request item orders must be contiguous and match input order")
        if native_item.disposition not in {"accepted", "duplicate", "abstained"}:
            raise ValueError("native request item disposition is invalid")
        required = (native_item.source_sha256, native_item.source_locator,
                    native_item.import_intent, native_item.parser_version, native_item.contract_version)
        if any(not isinstance(field, str) or not field.strip() for field in required):
            raise ValueError("native request item provenance is incomplete")
        digest = native_item.source_sha256
        if (not isinstance(digest, str) or len(digest) != 64
                or any(character not in "0123456789abcdef" for character in digest)):
            raise ValueError("native source file digest must be a lowercase SHA-256")
        source_id, source_revision = native_item.source_id, native_item.source_revision
        if (source_id is None) != (source_revision is None):
            raise ValueError("native source identity must include both source_id and source_revision")
        identity = (source_id, source_revision) if source_id is not None else None

        if native_item.disposition == "abstained":
            if native_item.conversation is not None or not isinstance(native_item.quarantine_reason, str) \
                    or not native_item.quarantine_reason.strip():
                raise ValueError("abstained native items require a reason and no conversation")
            prepared.append(_RequestItem(
                order, source_id, source_revision, digest, digest, native_item.source_locator,
                native_item.import_intent, native_item.parser_version, native_item.contract_version,
                [], None, QuarantineRecord(source_id, source_revision,
                                            native_item.quarantine_reason, digest), "abstained",
            ))
            continue

        conversation = native_item.conversation
        if conversation is None or native_item.quarantine_reason is not None or identity is None:
            raise ValueError("accepted and duplicate native items require a conversation and source identity")
        provenance = conversation.provenance
        if (provenance.source_id != source_id or provenance.source_revision != source_revision
                or provenance.source_sha256_utf8 != digest
                or provenance.source_locator != native_item.source_locator
                or provenance.import_intent != native_item.import_intent
                or provenance.parser_version != native_item.parser_version
                or provenance.contract_version != native_item.contract_version):
            raise ValueError("native request item disagrees with parsed conversation provenance")
        identity_digest = _native_conversation_sha256(conversation)
        previous_digest = identity_digests.get(identity)
        if native_item.disposition == "accepted":
            if previous_digest is not None:
                raise ValueError("repeated native source identity must be marked duplicate")
            identity_digests[identity] = identity_digest
        else:
            if previous_digest is None:
                raise ValueError("duplicate native alias must follow an accepted item")
            if previous_digest != identity_digest:
                raise ValueError("duplicate native alias content does not match the accepted item")
        prepared.append(_RequestItem(
            order, source_id, source_revision, digest, identity_digest, native_item.source_locator,
            native_item.import_intent, native_item.parser_version, native_item.contract_version,
            _source_time_metadata(conversation), conversation, None, native_item.disposition,
        ))
    return prepared


def _validate_native_span_rights(raw: bytes, operation: str) -> tuple[str, tuple[str, ...]]:
    if not isinstance(raw, bytes):
        raise ValueError("native span rights manifest is not the frozen approved version")
    manifest_sha256 = sha256(raw).hexdigest()
    if manifest_sha256 == SPAN_RIGHTS_MANIFEST_SHA256:
        expected_version = "eidos-native-span-rights-v2"
        allowed_paths = _SPAN_RIGHTS_ALLOWED_PATHS
    elif manifest_sha256 == SPAN_UNICODE_RIGHTS_MANIFEST_SHA256:
        expected_version = "eidos-native-span-rights-unicode-v1"
        allowed_paths = _SPAN_UNICODE_RIGHTS_ALLOWED_PATHS
    else:
        raise ValueError("native span rights manifest is not the frozen approved version")
    try:
        manifest = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError("native span rights manifest is invalid") from exc
    if not isinstance(manifest, dict):
        raise ValueError("native span rights manifest is invalid")
    operations = manifest.get("operations")
    sources = manifest.get("sources")
    if (manifest.get("manifest_version") != expected_version
            or manifest.get("source_owner") != "EIDOS"
            or manifest.get("dataset_kind") != "authored_synthetic_nonpersonal"
            or manifest.get("scope") != "local_tests_only"
            or not isinstance(operations, list) or operation not in operations
            or any(not isinstance(value, str) for value in operations)
            or not _SPAN_RIGHTS_OPERATIONS.issubset(set(operations))
            or not isinstance(sources, list)):
        raise ValueError("native span rights manifest does not grant the required local operation")
    source_hashes = []
    for source in sources:
        if not isinstance(source, dict):
            raise ValueError("native span rights manifest source binding is invalid")
        digest = source.get("sha256")
        path = source.get("path")
        if (not isinstance(path, str) or path not in allowed_paths
                or not isinstance(digest, str) or len(digest) != 64
                or any(character not in "0123456789abcdef" for character in digest)):
            raise ValueError("native span rights manifest source binding is invalid")
        source_hashes.append(digest)
    if not source_hashes or len(source_hashes) != len(set(source_hashes)):
        raise ValueError("native span rights manifest source bindings must be unique")
    return manifest_sha256, tuple(sorted(source_hashes))


def _validated_span_vector(vector: Sequence[float]) -> tuple[tuple[float, ...], str]:
    if not isinstance(vector, Sequence) or isinstance(vector, (str, bytes)) or not 1 <= len(vector) <= 2000:
        raise ValueError("span vector must have between 1 and 2000 dimensions")
    values: list[float] = []
    for value in vector:
        if isinstance(value, bool) or not isinstance(value, (float, int)) or not math.isfinite(value):
            raise ValueError("span vector values must be finite numbers")
        values.append(float(value))
    if not any(value != 0 for value in values):
        raise ValueError("span vector must be nonzero for cosine indexing")
    normalized = tuple(values)
    return normalized, "[" + ",".join(format(value, ".17g") for value in normalized) + "]"


def _valid_index_evidence(row: Mapping[str, Any]) -> bool:
    return (
        row["source_role"] == "user" and row["message_role"] == "user" and row["part_type"] == "text"
        and _exact_evidence_slice_matches(row)
    )


def _canonical_json(value: Any) -> str:
    """Canonicalize the contract's string/null/list/object envelope (RFC 8785 subset)."""
    if value is None or isinstance(value, (str, bool)):
        return json.dumps(value, ensure_ascii=False, separators=(",", ":"))
    if isinstance(value, list):
        return "[" + ",".join(_canonical_json(item) for item in value) + "]"
    if isinstance(value, dict):
        return "{" + ",".join(
            json.dumps(key, ensure_ascii=False) + ":" + _canonical_json(value[key])
            for key in sorted(value)
        ) + "}"
    raise TypeError("request fingerprint envelope supports only string/null values, arrays, and objects")


def _canonical_sha256(value: Any) -> str:
    return sha256(_canonical_json(value).encode("utf-8")).hexdigest()


def _request_fingerprint(items: Sequence[_RequestItem]) -> str:
    envelope = {
        "contract": "eidos-request/v1",
        "items": [{
            **({"conversation_identity_sha256": item.identity_sha256}
               if item.identity_sha256 != item.source_sha256 else {}),
            **({"native_source_locator": item.source_locator} if item.source_locator else {}),
            **({"native_disposition": item.native_disposition}
               if item.native_disposition is not None else {}),
            "source_id": item.source_id,
            "source_revision": item.source_revision,
            "sha256": item.source_sha256,
            "intent": item.import_intent,
            "time": item.source_time_metadata,
            "parser_version": item.parser_version,
            "contract_version": item.contract_version,
        } for item in items],
    }
    return _canonical_sha256(envelope)


def _native_conversation_sha256(conversation: IngestedConversation) -> str:
    """Hash persisted conversation content without its containing export file."""
    envelope = {
        "conversation_id": conversation.conversation_id,
        "messages": [{
            "source_message_id": message.source_message_id,
            "order": message.order,
            "role": message.role,
            "content_parts": [dict(part) for part in message.content_parts],
            "source_time_original": message.source_time_original,
            "source_time_zone": message.source_time_zone,
            "source_time_utc": message.source_time_utc,
        } for message in conversation.messages],
        "evidence_spans": [{
            "evidence_id": evidence.evidence_id,
            "source_message_id": evidence.source_message_id,
            "content_part_id": evidence.content_part_id,
            "start": evidence.start,
            "end": evidence.end,
            "text": evidence.text,
            "sha256_utf8": evidence.sha256_utf8,
        } for evidence in conversation.evidence_spans],
        "quarantined_evidence": [{
            "evidence_id": evidence.evidence_id,
            "source_message_id": evidence.source_message_id,
            "content_part_id": evidence.content_part_id,
            "reason": evidence.reason,
        } for evidence in conversation.quarantined_evidence],
    }
    canonical = json.dumps(envelope, ensure_ascii=False, sort_keys=True,
                           separators=(",", ":"), allow_nan=False)
    return sha256(canonical.encode("utf-8")).hexdigest()


def _get_import(connection: Any, tenant_id: str, import_id: UUID, imported: Any = None) -> dict[str, Any] | None:
    if imported is None:
        imported = connection.execute(text(
            "SELECT * FROM eidos_imports WHERE tenant_id=:tenant AND import_id=:id"
        ), {"tenant": tenant_id, "id": import_id}).mappings().first()
    if imported is None:
        return None
    messages = connection.execute(text(
        "SELECT m.*,p.content_part_id,p.part_order,p.part_type,p.text_content,p.part_data "
        "FROM eidos_messages m LEFT JOIN eidos_content_parts p USING(tenant_id,import_id,source_message_id) "
        "WHERE m.tenant_id=:tenant AND m.import_id=:id ORDER BY m.message_order,p.part_order"
    ), {"tenant": tenant_id, "id": import_id}).mappings().all()
    evidence = connection.execute(text(
        "SELECT * FROM eidos_evidence_spans WHERE tenant_id=:tenant AND import_id=:id ORDER BY evidence_id"
    ), {"tenant": tenant_id, "id": import_id}).mappings().all()
    quarantine = connection.execute(text(
        "SELECT * FROM eidos_quarantine_records WHERE tenant_id=:tenant AND import_id=:id ORDER BY record_order"
    ), {"tenant": tenant_id, "id": import_id}).mappings().all()
    return {"import": dict(imported), "messages": [dict(row) for row in messages],
            "evidence": [dict(row) for row in evidence], "quarantine": [dict(row) for row in quarantine]}


def _pdm_observation_matches(stored: Any, candidate: dict[str, Any]) -> bool:
    columns = {
        "identity_import_id": "scope_import_id",
        "source_namespace": "namespace",
        "source_id": "source_id",
        "source_revision": "revision",
        "conversation_id": "conversation",
        "observation_version": "observation_version",
        "observation_type": "observation_type",
        "meaning_unit_id": "meaning_unit_id",
        "source_message_id": "message_id",
        "content_part_id": "part_id",
        "source_role": "role",
        "evidence_start": "start",
        "evidence_end": "end",
        "evidence_sha256_utf8": "digest",
        "source_time_original": "time_original",
        "source_time_zone": "time_zone",
        "source_time_utc": "time_utc",
        "source_time_state": "time_state",
        "hlm_catalog_version": "catalog_version",
        "hlm_resolver_version": "resolver_version",
        "hlm_decision": "decision",
        "hlm_concept_id": "concept_id",
        "hlm_candidate_ids": "candidate_ids",
        "hlm_reason_code": "reason_code",
        "attributed_speaker": "attributed_speaker",
        "user_adopted": "user_adopted",
        "adoption_context": "adoption_context",
    }
    return all(stored[column] == candidate[key] for column, key in columns.items())


def _parse_utc(value: str | None) -> datetime | None:
    if value is None:
        return None
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def _snapshot_sha256(value: Any) -> str:
    encoded = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return sha256(encoded.encode("utf-8")).hexdigest()


def _snapshot_content(snapshot: Snapshot) -> dict[str, Any]:
    return {
        "snapshot_id": snapshot.snapshot_id,
        "selection_version": snapshot.selection_version,
        "map_version": snapshot.map_version,
        "crosswalk_version": snapshot.crosswalk_version,
        "formula_version": snapshot.formula_version,
        "geometry_version": snapshot.geometry_version,
        "start_utc": snapshot.start_utc.isoformat(),
        "end_utc": snapshot.end_utc.isoformat(),
        "timezone_name": snapshot.timezone_name,
        "observation_rule_versions": list(snapshot.observation_rule_versions),
        "unknown_time_observation_count": snapshot.unknown_time_observation_count,
        "cell_states": [{
            "slot_id": cell.slot_id,
            "coordinates": list(cell.coordinates),
            "frequency": cell.frequency,
            "brightness": cell.brightness,
            "observation_count": cell.observation_count,
            "observation_ids": list(cell.observation_ids),
            "selection_version": cell.selection_version,
            "snapshot_id": cell.snapshot_id,
            "map_version": cell.map_version,
            "crosswalk_version": cell.crosswalk_version,
            "formula_version": cell.formula_version,
            "geometry_version": cell.geometry_version,
        } for cell in snapshot.cell_states],
        "unassigned": [{"observation_id": item.observation_id, "reason": item.reason}
                       for item in snapshot.unassigned],
    }
