"""PostgreSQL repository for validated M1 conversations."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from hashlib import sha256
import json
import math
import re
import unicodedata
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any, Literal
from uuid import NAMESPACE_URL, UUID, uuid4, uuid5

from sqlalchemy import JSON, Engine, bindparam, create_engine, text

from eidos.hlm import CATALOG_VERSION, RESOLVER_VERSION, HLMResolution
from eidos.moonphase import CellState, Snapshot
from eidos.moonphase.domain import (
    ALTERNATE_GEOMETRY_VERSION,
    COORDINATES_BY_GEOMETRY,
    GEOMETRY_VERSION,
)
from eidos.moonphase.geometry import APPROVED_GEOMETRY_VERSION, load_approved_geometry
from eidos.ingestion.parser import CONTRACT_VERSION, PARSER_VERSION, IngestedConversation, QuarantineRecord, parse_documents
from eidos.pdm import Membership, Observation, Unassigned, validate_memberships
from eidos.pdm.crosswalk import (
    CROSSWALK_VERSION,
    MAP_VERSION,
    ALTERNATE_CROSSWALK_VERSION,
    ALTERNATE_MAP_VERSION,
    MUSIC_PREFERENCE_SLOT,
    OBSERVATION_RULE_VERSION,
    CrosswalkProjection,
)
from eidos.pdm.approved_bridge import BRIDGE_CROSSWALK_VERSION
from eidos.pdm.meaning_catalog import APPROVED_MAP_VERSION, load_approved_catalog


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


@dataclass(frozen=True)
class SpanIndexMatch:
    tenant_id: str
    index_id: UUID
    request_id: str
    item_order: int
    import_id: UUID
    evidence_id: str
    source_message_id: str
    content_part_id: str
    start_offset: int
    end_offset: int
    text_sha256: str
    source_sha256: str
    source_locator: str
    rights_manifest_sha256: str
    embedding_version: str
    span_transform_version: str
    selection_generation: int
    distance: float


@dataclass(frozen=True)
class FusedSpanMatch:
    tenant_id: str
    request_id: str
    item_order: int
    import_id: UUID
    slot_id: str | None
    evidence_id: str
    source_message_id: str
    content_part_id: str
    start_offset: int
    end_offset: int
    text_sha256: str
    exact_text: str
    direct_match: bool
    similarity: float
    brightness: int
    embedding_version: str


@dataclass(frozen=True)
class KeywordVectorFusionResult:
    decision: Literal["direct", "candidate", "abstain"]
    matches: tuple[FusedSpanMatch, ...]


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
LOCAL_LEXICAL_HASH_VERSION = "local-lexical-hash-v1"
LOCAL_LEXICAL_HASH_DIMENSIONS = 64
KEYWORD_VECTOR_MIN_SIMILARITY = 0.35
_SPAN_RIGHTS_OPERATIONS = frozenset({"embed", "index", "query", "rebuild", "delete"})
_SPAN_RIGHTS_ALLOWED_PATHS = frozenset({
    "tests/ingestion/fixtures/native_chatgpt/export-a/conversations.json",
    "tests/ingestion/fixtures/native_chatgpt/export-b/conversations.json",
    "tests/storage/fixtures/native_m1_music.json",
})
_SPAN_UNICODE_RIGHTS_ALLOWED_PATHS = frozenset({
    "tests/storage/fixtures/native_unicode_music.json",
})


@dataclass(frozen=True)
class EvidenceSearchResult:
    """Grounded result for the fixed synthetic music-preference search."""

    decision: Literal["supported", "abstain"]
    claim: str | None
    evidence: tuple[dict[str, Any], ...]
    unknown_time_evidence: tuple[dict[str, Any], ...]
    reason: Literal["insufficient", "unknown_time_only", "ambiguous", "unsupported"] | None
    result_id: str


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
        catalog = load_approved_catalog(Path(__file__).resolve().parents[3]
                                        / "docs/ontology/base-meanings")
        approved_geometry = load_approved_geometry(catalog)
        return {slot.production_id: slot.coordinates for slot in approved_geometry.slots}
    return COORDINATES_BY_GEOMETRY[geometry]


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


class PostgresRepository:
    """Persist imports under an authenticated tenant supplied by the caller."""

    def __init__(self, engine: Engine | str) -> None:
        self._engine = create_engine(engine, pool_pre_ping=True) if isinstance(engine, str) else engine

    def index_evidence_span(
        self, tenant_id: str, request_id: str, item_order: int, evidence_id: str, *,
        embedding_version: str, vector: Sequence[float] | Callable[[], Sequence[float]], rights_manifest_bytes: bytes,
        span_transform_version: str = SPAN_TO_INDEX_TRANSFORM_VERSION,
    ) -> SpanIndexWrite:
        """Idempotently index one currently selected, rights-bound user span."""
        tenant_id, request_id = _required_tenant(tenant_id), _required_request_id(request_id)
        if isinstance(item_order, bool) or not isinstance(item_order, int) or item_order < 0:
            raise ValueError("item_order must be a non-negative integer")
        if not isinstance(evidence_id, str) or not evidence_id.strip():
            raise ValueError("evidence_id is required")
        if not isinstance(embedding_version, str) or not embedding_version.strip():
            raise ValueError("embedding_version is required")
        if not isinstance(span_transform_version, str) or not span_transform_version.strip():
            raise ValueError("span_transform_version is required")
        if span_transform_version != SPAN_TO_INDEX_TRANSFORM_VERSION:
            raise ValueError("unsupported span_transform_version")
        rights_sha, allowed_source_hashes = _validate_native_span_rights(rights_manifest_bytes, "index")
        with self._engine.begin() as connection:
            _set_tenant(connection, tenant_id)
            identity = connection.execute(text(
                "SELECT source_id,source_revision FROM eidos_import_request_items "
                "WHERE tenant_id=:tenant AND request_id=:request AND item_order=:order"
            ), {"tenant": tenant_id, "request": request_id, "order": item_order}).mappings().one_or_none()
            if identity is None or not identity["source_id"] or not identity["source_revision"]:
                raise ValueError("span index request item is unavailable")
            if not identity["source_id"].startswith("chatgpt-native:"):
                raise ValueError("span index rights apply only to native synthetic imports")
            _lock_identities(connection, [(tenant_id, identity["source_id"], identity["source_revision"])])
            request = connection.execute(text(
                "SELECT status FROM eidos_import_requests WHERE tenant_id=:tenant AND request_id=:request FOR SHARE"
            ), {"tenant": tenant_id, "request": request_id}).mappings().one_or_none()
            selection = connection.execute(text(
                "SELECT generation FROM eidos_active_import_selections WHERE tenant_id=:tenant FOR SHARE"
            ), {"tenant": tenant_id}).mappings().one_or_none()
            if request is None or request["status"] not in {"completed", "completed_with_errors"} or selection is None:
                raise ValueError("span index requires an active completed request selection")
            item = connection.execute(text(
                "SELECT i.import_id,i.source_sha256,i.source_locator,i.identity_sha256,imp.status AS import_status "
                "FROM eidos_import_request_items i JOIN eidos_imports imp "
                "ON imp.tenant_id=i.tenant_id AND imp.import_id=i.import_id "
                "WHERE i.tenant_id=:tenant AND i.request_id=:request AND i.item_order=:order "
                "AND i.source_id=:source AND i.source_revision=:revision FOR SHARE OF i,imp"
            ), {"tenant": tenant_id, "request": request_id, "order": item_order,
                "source": identity["source_id"], "revision": identity["source_revision"]}).mappings().one_or_none()
            if item is None or item["import_status"] != "accepted":
                raise ValueError("span index request item is not accepted")
            active = connection.execute(text(
                "SELECT 1 FROM eidos_active_import_selection_refs WHERE tenant_id=:tenant "
                "AND request_id=:request AND item_order=:order AND import_id=:import_id"
            ), {"tenant": tenant_id, "request": request_id, "order": item_order,
                "import_id": item["import_id"]}).first()
            if active is None or item["source_sha256"] not in allowed_source_hashes:
                raise ValueError("span index source is not authorized and currently selected")
            evidence = connection.execute(text(
                "SELECT e.source_message_id,e.source_role,e.content_part_id,e.start_offset,e.end_offset,"
                "e.exact_text,e.text_sha256,m.role AS message_role,p.part_type,p.text_content "
                "FROM eidos_evidence_spans e JOIN eidos_messages m ON m.tenant_id=e.tenant_id "
                "AND m.import_id=e.import_id AND m.source_message_id=e.source_message_id "
                "JOIN eidos_content_parts p ON p.tenant_id=e.tenant_id AND p.import_id=e.import_id "
                "AND p.source_message_id=e.source_message_id AND p.content_part_id=e.content_part_id "
                "WHERE e.tenant_id=:tenant AND e.import_id=:import_id AND e.evidence_id=:evidence"
            ), {"tenant": tenant_id, "import_id": item["import_id"], "evidence": evidence_id}).mappings().one_or_none()
            if evidence is None or not _valid_index_evidence(evidence):
                raise ValueError("span index requires validated direct-user text evidence")
            prior_rights = connection.execute(text(
                "SELECT state FROM eidos_native_span_rights "
                "WHERE tenant_id=:tenant AND source_sha256=:source_sha FOR UPDATE"
            ), {"tenant": tenant_id, "source_sha": item["source_sha256"]}).scalars().all()
            if any(state == "withdrawn" for state in prior_rights):
                raise ValueError("native span rights have been withdrawn for this tenant and source")
            connection.execute(text(
                "INSERT INTO eidos_native_span_rights "
                "(tenant_id,source_sha256,rights_manifest_sha256,state) "
                "VALUES (:tenant,:source_sha,:rights,'active') ON CONFLICT "
                "(tenant_id,source_sha256,rights_manifest_sha256) DO NOTHING"
            ), {"tenant": tenant_id, "source_sha": item["source_sha256"], "rights": rights_sha})
            rights_state = connection.execute(text(
                "SELECT state FROM eidos_native_span_rights WHERE tenant_id=:tenant "
                "AND source_sha256=:source_sha AND rights_manifest_sha256=:rights FOR SHARE"
            ), {"tenant": tenant_id, "source_sha": item["source_sha256"], "rights": rights_sha}).scalar_one_or_none()
            if rights_state != "active":
                raise ValueError("native span rights have been withdrawn for this tenant and source")
            # A local embedding callback runs only after exact source, selection,
            # evidence, and current withdrawal checks. Direct vectors keep their
            # existing path through the same validator and pgvector index.
            vector_value, vector_literal = _validated_span_vector(
                vector() if callable(vector) else vector
            )
            dimension = connection.execute(text(
                "SELECT vector_dims(embedding) FROM eidos_native_span_index "
                "WHERE tenant_id=:tenant AND embedding_version=:version LIMIT 1"
            ), {"tenant": tenant_id, "version": embedding_version}).scalar_one_or_none()
            if dimension is not None and dimension != len(vector_value):
                raise ValueError("embedding version has a different stored vector dimension")
            deterministic_index_id = uuid5(NAMESPACE_URL, ":".join((
                "eidos-native-span-index-v1", tenant_id, request_id, str(item_order),
                str(item["import_id"]), evidence_id, embedding_version, span_transform_version, rights_sha,
                str(selection["generation"]),
            )))
            existing = connection.execute(text(
                "INSERT INTO eidos_native_span_index (tenant_id,index_id,request_id,item_order,import_id,evidence_id,"
                "source_message_id,source_sha256,source_locator,rights_manifest_sha256,embedding_version,span_transform_version,"
                "selection_generation,embedding) VALUES (:tenant,:index_id,:request,:order,:import_id,:evidence,"
                ":message,:source_sha,:locator,:rights,:version,:transform_version,:generation,CAST(:embedding AS vector)) "
                "ON CONFLICT (tenant_id,request_id,item_order,evidence_id,embedding_version,"
                "span_transform_version,rights_manifest_sha256,selection_generation) DO NOTHING RETURNING index_id"
            ), {"tenant": tenant_id, "index_id": deterministic_index_id, "request": request_id, "order": item_order,
                "import_id": item["import_id"], "evidence": evidence_id,
                "message": evidence["source_message_id"], "source_sha": item["source_sha256"],
                "locator": item["source_locator"], "rights": rights_sha, "version": embedding_version,
                "transform_version": span_transform_version,
                "generation": selection["generation"], "embedding": vector_literal}).scalar_one_or_none()
            if existing is not None:
                return SpanIndexWrite(existing, False)
            previous = connection.execute(text(
                "SELECT index_id,embedding = CAST(:embedding AS vector) AS same_embedding,span_transform_version,"
                "source_message_id,source_sha256,source_locator FROM eidos_native_span_index "
                "WHERE tenant_id=:tenant AND request_id=:request AND item_order=:order AND evidence_id=:evidence "
                "AND embedding_version=:version AND span_transform_version=:transform_version "
                "AND rights_manifest_sha256=:rights AND selection_generation=:generation"
            ), {"tenant": tenant_id, "request": request_id, "order": item_order, "evidence": evidence_id,
                "version": embedding_version, "rights": rights_sha, "generation": selection["generation"],
                "transform_version": span_transform_version,
                "embedding": vector_literal}).mappings().one()
            if (not previous["same_embedding"] or previous["source_message_id"] != evidence["source_message_id"]
                    or previous["span_transform_version"] != span_transform_version
                    or previous["source_sha256"] != item["source_sha256"]
                    or previous["source_locator"] != item["source_locator"]):
                raise ValueError("span index replay conflicts with previously indexed immutable identity")
            return SpanIndexWrite(previous["index_id"], True)

    def search_indexed_spans(
        self, tenant_id: str, query_vector: Sequence[float], *, embedding_version: str,
        rights_manifest_bytes: bytes, span_transform_version: str = SPAN_TO_INDEX_TRANSFORM_VERSION,
        limit: int = 10, request_id: str | None = None, item_order: int | None = None,
    ) -> list[SpanIndexMatch]:
        """Return nearest currently valid selected spans with exact reverse provenance."""
        tenant_id = _required_tenant(tenant_id)
        if not isinstance(embedding_version, str) or not embedding_version.strip():
            raise ValueError("embedding_version is required")
        if not isinstance(span_transform_version, str) or not span_transform_version.strip():
            raise ValueError("span_transform_version is required")
        if span_transform_version != SPAN_TO_INDEX_TRANSFORM_VERSION:
            raise ValueError("unsupported span_transform_version")
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 100:
            raise ValueError("limit must be between 1 and 100")
        if (request_id is None) != (item_order is None):
            raise ValueError("request_id and item_order must be provided together")
        if request_id is not None:
            request_id = _required_request_id(request_id)
            if isinstance(item_order, bool) or not isinstance(item_order, int) or item_order < 0:
                raise ValueError("item_order must be a non-negative integer")
        rights_sha, allowed_source_hashes = _validate_native_span_rights(rights_manifest_bytes, "query")
        _vector_value, vector_literal = _validated_span_vector(query_vector)
        with self._engine.begin() as connection:
            _set_tenant(connection, tenant_id)
            selection = connection.execute(text(
                "SELECT generation FROM eidos_active_import_selections WHERE tenant_id=:tenant FOR SHARE"
            ), {"tenant": tenant_id}).mappings().one_or_none()
            if selection is None:
                return []
            dimension = connection.execute(text(
                "SELECT vector_dims(embedding) FROM eidos_native_span_index "
                "WHERE tenant_id=:tenant AND embedding_version=:version LIMIT 1"
            ), {"tenant": tenant_id, "version": embedding_version}).scalar_one_or_none()
            if dimension is not None and dimension != len(_vector_value):
                raise ValueError("query vector dimension does not match the embedding version")
            request_filter = ""
            query_params = {
                "tenant": tenant_id, "version": embedding_version,
                "transform_version": span_transform_version, "rights": [rights_sha],
                "generation": selection["generation"], "sources": list(allowed_source_hashes),
                "vector": vector_literal, "limit": limit,
            }
            if request_id is not None:
                request_filter = "AND x.request_id=:request_id AND x.item_order=:item_order "
                query_params.update({"request_id": request_id, "item_order": item_order})
            rows = connection.execute(text(
                "SELECT x.tenant_id,x.index_id,x.request_id,x.item_order,x.import_id,x.evidence_id,"
                "x.source_message_id,x.source_sha256,x.source_locator,x.rights_manifest_sha256,"
                "x.embedding_version,x.span_transform_version,x.selection_generation,"
                "x.embedding <=> CAST(:vector AS vector) AS distance,"
                "e.content_part_id,e.start_offset,e.end_offset,e.exact_text,e.text_sha256,p.text_content "
                "FROM eidos_native_span_index x "
                "JOIN eidos_active_import_selection_refs r ON r.tenant_id=x.tenant_id "
                "AND r.request_id=x.request_id AND r.item_order=x.item_order AND r.import_id=x.import_id "
                "JOIN eidos_import_requests q ON q.tenant_id=x.tenant_id AND q.request_id=x.request_id "
                "JOIN eidos_imports i ON i.tenant_id=x.tenant_id AND i.import_id=x.import_id "
                "JOIN eidos_native_span_rights w ON w.tenant_id=x.tenant_id "
                "AND w.source_sha256=x.source_sha256 AND w.rights_manifest_sha256=x.rights_manifest_sha256 "
                "AND w.state='active' "
                "JOIN eidos_evidence_spans e ON e.tenant_id=x.tenant_id AND e.import_id=x.import_id "
                "AND e.evidence_id=x.evidence_id AND e.source_message_id=x.source_message_id "
                "JOIN eidos_messages m ON m.tenant_id=e.tenant_id AND m.import_id=e.import_id "
                "AND m.source_message_id=e.source_message_id AND m.role='user' "
                "JOIN eidos_content_parts p ON p.tenant_id=e.tenant_id AND p.import_id=e.import_id "
                "AND p.source_message_id=e.source_message_id AND p.content_part_id=e.content_part_id "
                "AND p.part_type='text' "
                "WHERE x.tenant_id=:tenant AND x.embedding_version=:version "
                "AND x.span_transform_version=:transform_version AND x.rights_manifest_sha256=ANY(:rights) "
                "AND x.selection_generation=:generation AND x.source_sha256=ANY(:sources) "
                + request_filter +
                "AND e.source_role='user' AND q.status IN ('completed','completed_with_errors') AND i.status='accepted' "
                "AND e.start_offset>=0 AND e.end_offset>e.start_offset AND e.end_offset<=char_length(p.text_content) "
                "AND substring(p.text_content FROM e.start_offset+1 FOR e.end_offset-e.start_offset)=e.exact_text "
                "ORDER BY distance,x.request_id,x.item_order,x.evidence_id LIMIT :limit"
            ), query_params).mappings().all()
            valid_rows = [row for row in rows if row["text_sha256"] == sha256(
                row["exact_text"].encode("utf-8")
            ).hexdigest() and row["text_content"][row["start_offset"]:row["end_offset"]] == row["exact_text"]]
            return [SpanIndexMatch(
                tenant_id=row["tenant_id"], index_id=row["index_id"], request_id=row["request_id"],
                item_order=row["item_order"], import_id=row["import_id"], evidence_id=row["evidence_id"],
                source_message_id=row["source_message_id"], content_part_id=row["content_part_id"],
                start_offset=row["start_offset"], end_offset=row["end_offset"], text_sha256=row["text_sha256"],
                source_sha256=row["source_sha256"],
                source_locator=row["source_locator"], rights_manifest_sha256=row["rights_manifest_sha256"],
                embedding_version=row["embedding_version"], span_transform_version=row["span_transform_version"],
                selection_generation=row["selection_generation"],
                distance=float(row["distance"]),
            ) for row in valid_rows]

    def search_keyword_vector_fusion(
        self, tenant_id: str, request_id: str, item_order: int, *,
        source_id: str, source_revision: str, source_sha256: str, query_text: str,
        embedding_version: str, rights_manifest_bytes: bytes,
        start_utc: datetime | None = None, end_utc: datetime | None = None,
    ) -> KeywordVectorFusionResult:
        """Union current supported keyword evidence with valid vector candidates."""
        if embedding_version != LOCAL_LEXICAL_HASH_VERSION:
            raise ValueError("keyword/vector fusion requires local-lexical-hash-v1")
        query_vector = _local_lexical_hash_vector(query_text, embedding_version)
        if query_vector is None:
            return KeywordVectorFusionResult("abstain", ())

        keyword = self.search_music_preference_evidence(
            tenant_id, request_id, item_order, source_id=source_id,
            source_revision=source_revision, source_sha256=source_sha256,
            start_utc=start_utc, end_utc=end_utc,
        )
        keyword_rows = (
            () if keyword is None or keyword.decision != "supported" else
            (*keyword.evidence, *keyword.unknown_time_evidence) if start_utc is None else keyword.evidence
        )
        vector_hits = self.search_indexed_spans(
            tenant_id, query_vector, embedding_version=embedding_version,
            rights_manifest_bytes=rights_manifest_bytes, limit=100,
            request_id=request_id, item_order=item_order,
        )
        request_evidence = self.get_request_evidence(tenant_id, request_id, item_order) or []
        stored_import = self.get_request_import(tenant_id, request_id, item_order)
        if stored_import is None:
            return KeywordVectorFusionResult("abstain", ())
        import_id = UUID(str(stored_import["import"]["import_id"]))
        keyword_by_id = {
            row["evidence_id"]: {**row, "import_id": str(import_id)} for row in keyword_rows
        }
        evidence_by_id = {
            row["evidence_id"]: {**row, "import_id": str(import_id)} for row in request_evidence
        }
        message_times = {
            row["source_message_id"]: (row["source_time_state"], row["source_time_utc"])
            for row in stored_import["messages"]
        }
        normalized_query = unicodedata.normalize("NFKC", query_text).casefold()
        query_terms = set(re.findall(r"[^\W_]+", normalized_query, flags=re.UNICODE))
        has_music_term = bool(query_terms & {"music", "musical", "음악"})
        positive_context = bool(query_terms & {"enjoy", "like", "love", "prefer", "즐기", "좋아"})
        conflicting_context = bool(
            query_terms & {"hate", "dislike", "detest", "싫어", "not", "never", "no", "않", "안"}
            or re.search(r"\bdon['’]?t\b", normalized_query)
        )
        deduplicated: dict[tuple[str, int, UUID, str, str], FusedSpanMatch] = {}
        hits_by_id = {
            hit.evidence_id: hit for hit in vector_hits
            if hit.tenant_id == tenant_id and hit.request_id == request_id
            and hit.item_order == item_order and hit.source_sha256 == source_sha256
        }
        for evidence_id in dict.fromkeys((*keyword_by_id, *hits_by_id)):
            vector_hit = hits_by_id.get(evidence_id)
            keyword_span = keyword_by_id.get(evidence_id)
            span = keyword_span or evidence_by_id.get(evidence_id)
            if span is None:
                continue
            message_time_state, message_time_utc = message_times.get(span["source_message_id"], (None, None))
            if start_utc is not None:
                if (message_time_state != "known" or message_time_utc is None
                        or not start_utc <= message_time_utc < end_utc):
                    continue
            if vector_hit is None and evidence_id not in keyword_by_id:
                continue
            if (span.get("source_id", source_id) != source_id
                    or span.get("source_revision", source_revision) != source_revision):
                continue
            if vector_hit is not None and (
                vector_hit.tenant_id != tenant_id or vector_hit.request_id != request_id
                or vector_hit.item_order != item_order or vector_hit.source_sha256 != source_sha256
                or str(vector_hit.import_id) != span.get("import_id", str(vector_hit.import_id))
                or vector_hit.source_message_id != span.get("source_message_id")
                or vector_hit.content_part_id != span.get("content_part_id")
                or vector_hit.start_offset != span.get("start_offset")
                or vector_hit.end_offset != span.get("end_offset")
                or vector_hit.text_sha256 != span.get("text_sha256")
            ):
                continue
            similarity = 0.0 if vector_hit is None else 1.0 - vector_hit.distance
            finite_similarity = (vector_hit is not None and math.isfinite(similarity)
                and -1.0 <= similarity <= 1.0)
            valid_similarity = finite_similarity and similarity >= KEYWORD_VECTOR_MIN_SIMILARITY
            brightness = min(100, max(0, round(100.0 * similarity))) if valid_similarity else 0
            query_matches_span = bool(query_terms & set(re.findall(
                r"[^\W_]+", unicodedata.normalize("NFKC", span["exact_text"]).casefold(), flags=re.UNICODE,
            )))
            direct = bool(
                keyword is not None and keyword.decision == "supported"
                and keyword_span is not None and has_music_term and query_matches_span
                and positive_context and not conflicting_context
            )
            if (vector_hit is None and not direct) or (vector_hit is not None and not valid_similarity and not direct):
                continue
            import_id = vector_hit.import_id if vector_hit is not None else UUID(str(span["import_id"]))
            key = (request_id, item_order, import_id, MUSIC_PREFERENCE_SLOT, evidence_id)
            deduplicated.setdefault(key, FusedSpanMatch(
                tenant_id=tenant_id, request_id=request_id, item_order=item_order,
                import_id=import_id,
                slot_id=MUSIC_PREFERENCE_SLOT if keyword_span is not None and query_matches_span else None,
                evidence_id=evidence_id, source_message_id=span["source_message_id"],
                content_part_id=span["content_part_id"], start_offset=span["start_offset"],
                end_offset=span["end_offset"], text_sha256=span["text_sha256"],
                exact_text=span["exact_text"], direct_match=direct,
                similarity=similarity if finite_similarity else 0.0, brightness=brightness,
                embedding_version=embedding_version,
            ))
        matches = tuple(deduplicated.values())
        return KeywordVectorFusionResult(
            "direct" if any(hit.direct_match for hit in matches) else "candidate" if matches else "abstain",
            matches,
        )

    def withdraw_native_span_rights(
        self, tenant_id: str, source_sha256: str, *, rights_manifest_bytes: bytes,
    ) -> SpanRightsWithdrawal:
        """Persist a tenant-scoped, non-regrantable tombstone for one authorized source."""
        tenant_id = _required_tenant(tenant_id)
        rights_sha, allowed_source_hashes = _validate_native_span_rights(rights_manifest_bytes, "delete")
        if not isinstance(source_sha256, str) or source_sha256 not in allowed_source_hashes:
            raise ValueError("source is not bound by the frozen native span rights manifest")
        with self._engine.begin() as connection:
            _set_tenant(connection, tenant_id)
            identities = connection.execute(text(
                "SELECT source_id,source_revision FROM eidos_imports "
                "WHERE tenant_id=:tenant AND source_sha256=:source_sha"
            ), {"tenant": tenant_id, "source_sha": source_sha256}).mappings().all()
            _lock_identities(connection, [
                (tenant_id, row["source_id"], row["source_revision"]) for row in identities
            ])
            connection.execute(text(
                "UPDATE eidos_native_span_rights SET state='withdrawn',"
                "withdrawn_at=COALESCE(withdrawn_at,clock_timestamp()) "
                "WHERE tenant_id=:tenant AND source_sha256=:source_sha"
            ), {"tenant": tenant_id, "source_sha": source_sha256})
            connection.execute(text(
                "INSERT INTO eidos_native_span_rights "
                "(tenant_id,source_sha256,rights_manifest_sha256,state,withdrawn_at) "
                "VALUES (:tenant,:source_sha,:rights,'withdrawn',clock_timestamp()) "
                "ON CONFLICT (tenant_id,source_sha256,rights_manifest_sha256) DO UPDATE "
                "SET state='withdrawn',withdrawn_at=COALESCE(eidos_native_span_rights.withdrawn_at,clock_timestamp())"
            ), {"tenant": tenant_id, "source_sha": source_sha256, "rights": rights_sha})
        return SpanRightsWithdrawal(source_sha256, rights_sha, True)

    def get_active_import_selection(self, tenant_id: str) -> ActiveImportSelection | None:
        tenant_id = _required_tenant(tenant_id)
        with self._engine.begin() as connection:
            _set_tenant(connection, tenant_id)
            selection = connection.execute(text(
                "SELECT generation FROM eidos_active_import_selections WHERE tenant_id=:tenant FOR SHARE"
            ), {"tenant": tenant_id}).mappings().one_or_none()
            if selection is None:
                return None
            aliases = tuple((row["request_id"], row["item_order"], row["import_id"])
                            for row in connection.execute(text(
                                "SELECT request_id,item_order,import_id FROM eidos_active_import_selection_refs "
                                "WHERE tenant_id=:tenant ORDER BY request_id,item_order"
                            ), {"tenant": tenant_id}).mappings())
            return ActiveImportSelection(selection["generation"], aliases)

    def set_active_import_selection(
        self, tenant_id: str, request_items: Sequence[tuple[str, int]]
    ) -> ActiveImportSelection:
        """Atomically replace the tenant selection with validated completed aliases."""
        tenant_id = _required_tenant(tenant_id)
        aliases = tuple(sorted(request_items))
        if any(
            not isinstance(request_id, str) or not request_id.strip()
            or isinstance(order, bool) or not isinstance(order, int) or order < 0
            for request_id, order in aliases
        ):
            raise ValueError("selection requires distinct valid request item aliases")
        if len(set(aliases)) != len(aliases):
            raise ValueError("selection requires distinct valid request item aliases")
        with self._engine.begin() as connection:
            _set_tenant(connection, tenant_id)
            identities: list[tuple[str | None, str | None]] = []
            for request_id, order in aliases:
                identity = connection.execute(text(
                    "SELECT source_id,source_revision FROM eidos_import_request_items "
                    "WHERE tenant_id=:tenant AND request_id=:request AND item_order=:order"
                ), {"tenant": tenant_id, "request": request_id, "order": order}).mappings().one_or_none()
                if identity is None:
                    raise ValueError("selection contains an unavailable request item")
                identities.append((identity["source_id"], identity["source_revision"]))
            _lock_identities(connection, [
                (tenant_id, source_id, source_revision) for source_id, source_revision in identities
            ])
            request_ids = sorted({request_id for request_id, _ in aliases})
            request_rows = connection.execute(text(
                "SELECT request_id,status FROM eidos_import_requests WHERE tenant_id=:tenant "
                "AND request_id=ANY(:requests) ORDER BY request_id FOR SHARE"
            ), {"tenant": tenant_id, "requests": request_ids}).mappings().all()
            request_statuses = {row["request_id"]: row["status"] for row in request_rows}
            if len(request_statuses) != len(request_ids):
                raise ValueError("selection aliases must reference existing requests")

            candidates: dict[tuple[str, int], Any] = {}
            for alias in aliases:
                candidates[alias] = connection.execute(text(
                    "SELECT import_id,source_id,source_revision,source_sha256,identity_sha256 FROM eidos_import_request_items "
                    "WHERE tenant_id=:tenant AND request_id=:request AND item_order=:order"
                ), {"tenant": tenant_id, "request": alias[0], "order": alias[1]}).mappings().one_or_none()
                if candidates[alias] is None:
                    raise ValueError("selection contains an unavailable request item")
            import_ids = sorted({row["import_id"] for row in candidates.values() if row["import_id"]}, key=str)
            import_rows = connection.execute(text(
                "SELECT import_id,status,source_id,source_revision,source_sha256,identity_sha256 FROM eidos_imports "
                "WHERE tenant_id=:tenant AND import_id=ANY(:imports) ORDER BY import_id FOR SHARE"
            ), {"tenant": tenant_id, "imports": import_ids}).mappings().all() if import_ids else []
            imports_by_id = {row["import_id"]: row for row in import_rows}

            selected: list[tuple[str, int, UUID]] = []
            for request_id, order in aliases:
                item = connection.execute(text(
                    "SELECT import_id,source_id,source_revision,source_sha256,identity_sha256 FROM eidos_import_request_items "
                    "WHERE tenant_id=:tenant AND request_id=:request AND item_order=:order FOR SHARE"
                ), {"tenant": tenant_id, "request": request_id, "order": order}).mappings().one_or_none()
                imported = imports_by_id.get(item["import_id"]) if item and item["import_id"] else None
                if (item is None or request_statuses[request_id] not in {"completed", "completed_with_errors"}
                        or imported is None or imported["status"] != "accepted"
                        or (item["import_id"], item["source_id"], item["source_revision"], item["identity_sha256"])
                        != (candidates[(request_id, order)]["import_id"], candidates[(request_id, order)]["source_id"],
                            candidates[(request_id, order)]["source_revision"], candidates[(request_id, order)]["identity_sha256"])
                        or item["source_id"] != imported["source_id"]
                        or item["source_revision"] != imported["source_revision"]
                        or item["identity_sha256"] != imported["identity_sha256"]):
                    raise ValueError("selection aliases must be accepted items in completed requests")
                evidence = connection.execute(text(
                    "SELECT e.source_role,e.start_offset,e.end_offset,e.exact_text,e.text_sha256,"
                    "msg.role AS message_role,msg.source_time_state,msg.source_time_utc,part.part_type,part.text_content "
                    "FROM eidos_evidence_spans e "
                    "JOIN eidos_messages msg ON msg.tenant_id=e.tenant_id AND msg.import_id=e.import_id "
                    "AND msg.source_message_id=e.source_message_id "
                    "JOIN eidos_content_parts part ON part.tenant_id=e.tenant_id AND part.import_id=e.import_id "
                    "AND part.source_message_id=e.source_message_id AND part.content_part_id=e.content_part_id "
                    "WHERE e.tenant_id=:tenant AND e.import_id=:import_id AND e.source_role='user' "
                    "AND msg.role='user' AND part.part_type='text' ORDER BY e.evidence_id"
                ), {"tenant": tenant_id, "import_id": item["import_id"]}).mappings().all()
                if not any(_eligible_selection_evidence(row) for row in evidence):
                    raise ValueError("selection aliases require validated direct-user evidence")
                selected.append((request_id, order, item["import_id"]))

            initialized = connection.execute(text(
                "INSERT INTO eidos_active_import_selections (tenant_id,generation) VALUES (:tenant,1) "
                "ON CONFLICT (tenant_id) DO NOTHING RETURNING generation"
            ), {"tenant": tenant_id}).scalar_one_or_none() is not None
            current = connection.execute(text(
                "SELECT generation FROM eidos_active_import_selections WHERE tenant_id=:tenant FOR UPDATE"
            ), {"tenant": tenant_id}).mappings().one()
            previous = tuple((row["request_id"], row["item_order"], row["import_id"])
                             for row in connection.execute(text(
                                 "SELECT request_id,item_order,import_id FROM eidos_active_import_selection_refs "
                                 "WHERE tenant_id=:tenant ORDER BY request_id,item_order FOR UPDATE"
                             ), {"tenant": tenant_id}).mappings())
            selected_tuple = tuple(selected)
            if previous == selected_tuple and not initialized:
                return ActiveImportSelection(current["generation"], selected_tuple, True)
            generation = 1 if initialized else current["generation"] + 1
            connection.execute(text(
                "DELETE FROM eidos_active_import_selection_refs WHERE tenant_id=:tenant"
            ), {"tenant": tenant_id})
            if selected_tuple:
                connection.execute(text(
                    "INSERT INTO eidos_active_import_selection_refs (tenant_id,request_id,item_order,import_id) "
                    "VALUES (:tenant,:request,:order,:import_id)"
                ), [{"tenant": tenant_id, "request": request_id, "order": order, "import_id": import_id}
                    for request_id, order, import_id in selected_tuple])
            connection.execute(text(
                "UPDATE eidos_active_import_selections SET generation=:generation,updated_at=now() "
                "WHERE tenant_id=:tenant"
            ), {"tenant": tenant_id, "generation": generation})
            return ActiveImportSelection(generation, selected_tuple, False)

    @staticmethod
    def _remove_active_selection_refs(
        connection: Any, tenant_id: str, *, request_id: str | None = None,
        request_ids: Sequence[str] | None = None, item_order: int | None = None,
    ) -> bool:
        selection = connection.execute(text(
            "SELECT generation FROM eidos_active_import_selections WHERE tenant_id=:tenant FOR UPDATE"
        ), {"tenant": tenant_id}).mappings().one_or_none()
        if selection is None:
            return False
        if request_ids is not None:
            rows = connection.execute(text(
                "SELECT request_id,item_order FROM eidos_active_import_selection_refs "
                "WHERE tenant_id=:tenant AND request_id=ANY(:requests) ORDER BY request_id,item_order FOR UPDATE"
            ), {"tenant": tenant_id, "requests": list(request_ids)}).mappings().all()
        elif item_order is not None:
            rows = connection.execute(text(
                "SELECT request_id,item_order FROM eidos_active_import_selection_refs "
                "WHERE tenant_id=:tenant AND request_id=:request AND item_order=:order FOR UPDATE"
            ), {"tenant": tenant_id, "request": request_id, "order": item_order}).mappings().all()
        else:
            rows = connection.execute(text(
                "SELECT request_id,item_order FROM eidos_active_import_selection_refs "
                "WHERE tenant_id=:tenant AND request_id=:request ORDER BY request_id,item_order FOR UPDATE"
            ), {"tenant": tenant_id, "request": request_id}).mappings().all()
        if not rows:
            return False
        if request_ids is not None:
            connection.execute(text(
                "DELETE FROM eidos_active_import_selection_refs WHERE tenant_id=:tenant AND request_id=ANY(:requests)"
            ), {"tenant": tenant_id, "requests": list(request_ids)})
        elif item_order is not None:
            connection.execute(text(
                "DELETE FROM eidos_active_import_selection_refs "
                "WHERE tenant_id=:tenant AND request_id=:request AND item_order=:order"
            ), {"tenant": tenant_id, "request": request_id, "order": item_order})
        else:
            connection.execute(text(
                "DELETE FROM eidos_active_import_selection_refs WHERE tenant_id=:tenant AND request_id=:request"
            ), {"tenant": tenant_id, "request": request_id})
        connection.execute(text(
            "UPDATE eidos_active_import_selections SET generation=generation+1,updated_at=now() WHERE tenant_id=:tenant"
        ), {"tenant": tenant_id})
        return True

    @staticmethod
    def _lock_import_and_quarantine_rows(connection: Any, tenant_id: str, rows: Sequence[Any]) -> None:
        import_ids = sorted({row["import_id"] for row in rows if row["import_id"]}, key=str)
        quarantine_ids = sorted({row["quarantine_record_id"] for row in rows if row["quarantine_record_id"]}, key=str)
        if import_ids:
            connection.execute(text(
                "SELECT import_id FROM eidos_imports WHERE tenant_id=:tenant AND import_id=ANY(:ids) "
                "ORDER BY import_id FOR UPDATE"
            ), {"tenant": tenant_id, "ids": import_ids}).all()
        if quarantine_ids:
            connection.execute(text(
                "SELECT quarantine_record_id FROM eidos_parser_quarantine_records "
                "WHERE tenant_id=:tenant AND quarantine_record_id=ANY(:ids) "
                "ORDER BY quarantine_record_id FOR UPDATE"
            ), {"tenant": tenant_id, "ids": quarantine_ids}).all()

    def import_conversation(self, tenant_id: str, conversation: IngestedConversation) -> ImportResult:
        tenant_id = _required_tenant(tenant_id)
        provenance = conversation.provenance
        identity_sha256 = _native_conversation_sha256(conversation) if provenance.source_id.startswith(
            "chatgpt-native:"
        ) else provenance.source_sha256_utf8
        with self._engine.begin() as connection:
            _set_tenant(connection, tenant_id)
            _lock_identities(connection, [(tenant_id, provenance.source_id, provenance.source_revision)])
            return self._import_conversation(connection, tenant_id, conversation, identity_sha256)

    def _import_conversation(self, connection: Any, tenant_id: str,
                             conversation: IngestedConversation, identity_sha256: str | None = None) -> ImportResult:
        provenance = conversation.provenance
        identity_sha256 = identity_sha256 or provenance.source_sha256_utf8
        self._observe_identity_digest(connection, tenant_id, provenance.source_id,
                                      provenance.source_revision, identity_sha256)
        fence = connection.execute(text(
            "SELECT source_sha256, conflicted FROM eidos_source_identity_fences "
            "WHERE tenant_id=:tenant AND source_id=:source AND source_revision=:revision FOR UPDATE"
        ), {"tenant": tenant_id, "source": provenance.source_id,
            "revision": provenance.source_revision}).mappings().one()
        metadata = _source_time_metadata(conversation)
        metadata_digest = _canonical_sha256(metadata)
        previous_quarantine = connection.execute(text(
            "SELECT import_id FROM eidos_imports WHERE tenant_id=:tenant AND source_id=:source "
            "AND source_revision=:revision AND identity_sha256=:identity AND import_intent=:intent "
            "AND parser_version=:parser AND contract_version=:contract "
            "AND source_time_metadata_sha256=:time_digest AND status='quarantined'"
        ), {"tenant": tenant_id, "source": provenance.source_id, "revision": provenance.source_revision,
            "identity": identity_sha256, "intent": provenance.import_intent,
            "parser": provenance.parser_version, "contract": provenance.contract_version,
            "time_digest": metadata_digest}).scalar_one_or_none()
        if previous_quarantine:
            return ImportResult(previous_quarantine, "quarantined", True, "previously quarantined import identity")

        existing = connection.execute(text(
            "SELECT import_id,identity_sha256,source_time_metadata_sha256 FROM eidos_imports "
            "WHERE tenant_id=:tenant AND source_id=:source AND source_revision=:revision "
            "AND import_intent=:intent AND contract_version=:contract AND parser_version=:parser AND status='accepted'"
        ), {"tenant": tenant_id, "source": provenance.source_id, "revision": provenance.source_revision,
            "intent": provenance.import_intent, "contract": provenance.contract_version,
            "parser": provenance.parser_version}).mappings().first()
        if existing:
            if existing["identity_sha256"] == identity_sha256 and self._stored_source_time_matches(
                connection, tenant_id, existing["import_id"], conversation,
                existing["source_time_metadata_sha256"], metadata_digest,
            ):
                return ImportResult(existing["import_id"], "accepted", True)
            return self._quarantine_conflict(connection, tenant_id, conversation, identity_sha256,
                                              "changed bytes or source-time metadata for import identity")
        if fence["conflicted"] or fence["source_sha256"] != identity_sha256:
            return self._quarantine_conflict(connection, tenant_id, conversation, identity_sha256,
                                              "conflicting source identity digest")

        import_id = uuid4()
        connection.execute(text(
            "INSERT INTO eidos_imports (tenant_id,import_id,source_id,source_revision,source_kind,source_locator,"
            "source_sha256,identity_sha256,import_intent,contract_version,parser_version,conversation_id,status,source_time_metadata_sha256) "
            "VALUES (:tenant,:id,:source,:revision,:kind,:locator,:digest,:identity,:intent,:contract,:parser,:conversation,'accepted',:time_digest)"
        ), {"tenant": tenant_id, "id": import_id, "source": provenance.source_id,
            "revision": provenance.source_revision, "kind": provenance.source_kind,
            "locator": provenance.source_locator, "digest": provenance.source_sha256_utf8,
            "identity": identity_sha256,
            "intent": provenance.import_intent, "contract": provenance.contract_version,
            "parser": provenance.parser_version, "conversation": conversation.conversation_id,
            "time_digest": metadata_digest})
        connection.execute(text(
            "INSERT INTO eidos_conversations (tenant_id,import_id,conversation_id) VALUES (:tenant,:id,:conversation)"
        ), {"tenant": tenant_id, "id": import_id, "conversation": conversation.conversation_id})
        self._insert_messages(connection, tenant_id, import_id, conversation)
        self._insert_evidence(connection, tenant_id, import_id, conversation)
        self._insert_quarantined_evidence(connection, tenant_id, import_id, conversation)
        return ImportResult(import_id, "accepted", False)

    @staticmethod
    def _stored_source_time_matches(connection: Any, tenant_id: str, import_id: UUID,
                                    conversation: IngestedConversation, stored_digest: str | None,
                                    candidate_digest: str) -> bool:
        if stored_digest is not None:
            return stored_digest == candidate_digest
        rows = connection.execute(text(
            "SELECT source_message_id,source_time_original,source_time_zone,source_time_utc FROM eidos_messages "
            "WHERE tenant_id=:tenant AND import_id=:id ORDER BY message_order"
        ), {"tenant": tenant_id, "id": import_id}).mappings().all()
        stored = [(r["source_message_id"], r["source_time_original"], r["source_time_zone"],
                   r["source_time_utc"].isoformat().replace("+00:00", "Z") if r["source_time_utc"] else None) for r in rows]
        candidate = [(m.source_message_id, m.source_time_original, m.source_time_zone, m.source_time_utc)
                     for m in conversation.messages]
        return stored == candidate

    def prepare_request(self, tenant_id: str, request_id: str, payloads: Sequence[bytes], *,
                       import_intents: Sequence[str] | None = None) -> RequestResult:
        """Create an idempotent received request without writing imports/evidence."""
        tenant_id, request_id = _required_tenant(tenant_id), _required_request_id(request_id)
        return self._prepare_request_items(tenant_id, request_id, _prepare_items(payloads, import_intents))

    def _prepare_request_items(
        self, tenant_id: str, request_id: str, items: Sequence[_RequestItem],
    ) -> RequestResult:
        fingerprint = _request_fingerprint(items)
        with self._engine.begin() as connection:
            _set_tenant(connection, tenant_id)
            _lock_identities(connection, [(tenant_id, i.source_id, i.source_revision) for i in items])
            previous = connection.execute(text(
                "SELECT fingerprint,status FROM eidos_import_requests WHERE tenant_id=:tenant AND request_id=:request FOR UPDATE"
            ), {"tenant": tenant_id, "request": request_id}).mappings().first()
            if previous:
                if previous["fingerprint"] != fingerprint:
                    raise ValueError("request_id is already bound to a different fingerprint")
                if previous["status"] in {"deleted", "cancelled", "source_deleted"}:
                    raise ValueError("request_id is tombstoned")
                return RequestResult(request_id, fingerprint, previous["status"], True)
            connection.execute(text(
                "INSERT INTO eidos_import_requests (tenant_id,request_id,fingerprint,status) VALUES (:tenant,:request,:fingerprint,'received')"
            ), {"tenant": tenant_id, "request": request_id, "fingerprint": fingerprint})
            for item in items:
                connection.execute(text(
                    "INSERT INTO eidos_import_request_items (tenant_id,request_id,item_order,source_id,source_revision,source_sha256,"
                    "identity_sha256,source_locator,native_disposition,import_intent,parser_version,contract_version,source_time_metadata) VALUES "
                    "(:tenant,:request,:order,:source,:revision,:digest,:identity,:locator,:native_disposition,:intent,:parser,:contract,:metadata)"
                ).bindparams(bindparam("metadata", type_=JSON)), {
                    "tenant": tenant_id, "request": request_id, "order": item.item_order,
                    "source": item.source_id, "revision": item.source_revision, "digest": item.source_sha256,
                    "identity": item.identity_sha256, "locator": item.source_locator,
                    "native_disposition": item.native_disposition,
                    "intent": item.import_intent, "parser": item.parser_version, "contract": item.contract_version,
                    "metadata": item.source_time_metadata,
                })
            return RequestResult(request_id, fingerprint, "received", False)

    def claim_import_job(self, tenant_id: str, request_id: str, payloads: Sequence[bytes], *,
                         import_intents: Sequence[str] | None = None,
                         lease_seconds: int = 60) -> ImportJobClaim:
        """Commit a bounded DB-clock lease without writing import outcomes."""
        tenant_id, request_id = _required_tenant(tenant_id), _required_request_id(request_id)
        if isinstance(lease_seconds, bool) or not isinstance(lease_seconds, int) or not 1 <= lease_seconds <= 300:
            raise ValueError("lease_seconds must be between 1 and 300")
        items = _prepare_items(payloads, import_intents)
        return self._claim_import_job(tenant_id, request_id, items, _request_fingerprint(items), lease_seconds)

    def _claim_import_job(self, tenant_id: str, request_id: str, items: Sequence[_RequestItem],
                          fingerprint: str, lease_seconds: int) -> ImportJobClaim:
        with self._engine.begin() as connection:
            _set_tenant(connection, tenant_id)
            _lock_identities(connection, [(tenant_id, item.source_id, item.source_revision) for item in items])
            request = connection.execute(text(
                "SELECT fingerprint,status FROM eidos_import_requests WHERE tenant_id=:tenant AND request_id=:request FOR UPDATE"
            ), {"tenant": tenant_id, "request": request_id}).mappings().first()
            if request is None:
                raise ValueError("unknown request_id")
            if request["fingerprint"] != fingerprint:
                raise ValueError("request payload does not match prepared fingerprint")
            if request["status"] in {"deleted", "cancelled", "source_deleted"}:
                raise ValueError("request is terminal or tombstoned")
            job = connection.execute(text(
                "SELECT fingerprint,state,lease_token,lease_expires_at,outcome_status,result_ids "
                "FROM eidos_import_jobs WHERE tenant_id=:tenant AND request_id=:request FOR UPDATE"
            ), {"tenant": tenant_id, "request": request_id}).mappings().first()
            if job is None:
                if request["status"] in {"completed", "completed_with_errors", "quarantined"}:
                    # Requests finalized before migration 0007 remain replayable;
                    # do not synthesize a lease or event for historical work.
                    old_results = connection.execute(text(
                        "SELECT item_order,import_id,quarantine_record_id FROM eidos_import_request_items "
                        "WHERE tenant_id=:tenant AND request_id=:request ORDER BY item_order"
                    ), {"tenant": tenant_id, "request": request_id}).mappings().all()
                    result_ids = tuple(
                        {"item_order": row["item_order"], **(
                            {"import_id": str(row["import_id"])} if row["import_id"] else
                            {"quarantine_record_id": str(row["quarantine_record_id"])}
                        )} for row in old_results
                    )
                    return ImportJobClaim(request_id, fingerprint, request["status"],
                                          outcome_status=request["status"], result_ids=result_ids)
                attempt = 1
                connection.execute(text(
                    "INSERT INTO eidos_import_jobs (tenant_id,request_id,fingerprint,state,lease_token,lease_expires_at,attempt) "
                    "VALUES (:tenant,:request,:fingerprint,'claimed',:token,clock_timestamp()+make_interval(secs=>:seconds),:attempt)"
                ), {"tenant": tenant_id, "request": request_id, "fingerprint": fingerprint,
                    "token": (token := uuid4()), "seconds": lease_seconds, "attempt": attempt})
            else:
                if job["fingerprint"] != fingerprint:
                    raise ValueError("request_id is already bound to a different fingerprint")
                if job["state"] != "claimed":
                    event_id = connection.execute(text(
                        "SELECT event_id FROM eidos_import_outbox WHERE tenant_id=:tenant AND request_id=:request"
                    ), {"tenant": tenant_id, "request": request_id}).scalar_one_or_none()
                    return ImportJobClaim(
                        request_id, fingerprint, job["state"], outcome_status=job["outcome_status"],
                        result_ids=tuple(job["result_ids"] or ()), event_id=event_id,
                    )
                live = connection.execute(text(
                    "SELECT lease_expires_at > clock_timestamp() FROM eidos_import_jobs "
                    "WHERE tenant_id=:tenant AND request_id=:request"
                ), {"tenant": tenant_id, "request": request_id}).scalar_one()
                if live:
                    return ImportJobClaim(request_id, fingerprint, "busy")
                token = uuid4()
                connection.execute(text(
                    "UPDATE eidos_import_jobs SET lease_token=:token,"
                    "lease_expires_at=clock_timestamp()+make_interval(secs=>:seconds),attempt=attempt+1,updated_at=clock_timestamp() "
                    "WHERE tenant_id=:tenant AND request_id=:request"
                ), {"tenant": tenant_id, "request": request_id, "token": token, "seconds": lease_seconds})
            expires = connection.execute(text(
                "SELECT lease_expires_at FROM eidos_import_jobs WHERE tenant_id=:tenant AND request_id=:request"
            ), {"tenant": tenant_id, "request": request_id}).scalar_one()
            return ImportJobClaim(request_id, fingerprint, "claimed", token, expires)

    def finalize_import_job(self, tenant_id: str, request_id: str, payloads: Sequence[bytes],
                            lease_token: UUID, *, import_intents: Sequence[str] | None = None) -> RequestResult:
        """Finalize only the exact payload whose durable lease token is still live."""
        tenant_id, request_id = _required_tenant(tenant_id), _required_request_id(request_id)
        items = _prepare_items(payloads, import_intents)
        fingerprint = _request_fingerprint(items)
        return self._finalize_import_job(tenant_id, request_id, items, fingerprint, lease_token)

    def _finalize_import_job(self, tenant_id: str, request_id: str, items: Sequence[_RequestItem],
                             fingerprint: str, lease_token: UUID) -> RequestResult:
        with self._engine.begin() as connection:
            _set_tenant(connection, tenant_id)
            _lock_identities(connection, [(tenant_id, item.source_id, item.source_revision) for item in items])
            request = connection.execute(text(
                "SELECT fingerprint,status FROM eidos_import_requests WHERE tenant_id=:tenant AND request_id=:request FOR UPDATE"
            ), {"tenant": tenant_id, "request": request_id}).mappings().first()
            if request is None:
                raise ValueError("unknown request_id")
            job = connection.execute(text(
                "SELECT fingerprint,state,lease_token,lease_expires_at FROM eidos_import_jobs "
                "WHERE tenant_id=:tenant AND request_id=:request FOR UPDATE"
            ), {"tenant": tenant_id, "request": request_id}).mappings().first()
            if request["fingerprint"] != fingerprint or (job is not None and job["fingerprint"] != fingerprint):
                raise ValueError("request payload does not match prepared fingerprint")
            if (request["status"] in {"deleted", "cancelled", "source_deleted"}
                    or job is None or job["state"] != "claimed"
                    or job["lease_token"] != lease_token):
                raise ValueError("import lease is stale or request is terminal")
            live = connection.execute(text(
                "SELECT lease_expires_at > clock_timestamp() FROM eidos_import_jobs "
                "WHERE tenant_id=:tenant AND request_id=:request"
            ), {"tenant": tenant_id, "request": request_id}).scalar_one()
            if not live:
                raise ValueError("import lease expired")
            if request["status"] != "received":
                raise ValueError("request is terminal")
            accepted_count = quarantined_count = 0
            result_ids: list[dict[str, Any]] = []
            reason_codes: set[str] = set()
            for item in items:
                if item.conversation is not None:
                    result = self._import_conversation(
                        connection, tenant_id, item.conversation, item.identity_sha256,
                    )
                    connection.execute(text(
                        "UPDATE eidos_import_request_items SET import_id=:import_id WHERE tenant_id=:tenant AND request_id=:request AND item_order=:order"
                    ), {"import_id": result.import_id, "tenant": tenant_id, "request": request_id, "order": item.item_order})
                    result_item = {"item_order": item.item_order, "import_id": str(result.import_id)}
                    if item.native_disposition is not None:
                        result_item["native_disposition"] = item.native_disposition
                    result_ids.append(result_item)
                    if result.status == "accepted":
                        accepted_count += 1
                    else:
                        quarantined_count += 1
                        reason_codes.add("identity_conflict")
                else:
                    assert item.quarantine is not None
                    self._observe_identity_digest(connection, tenant_id, item.source_id,
                                                  item.source_revision, item.source_sha256)
                    result = self._record_quarantine(connection, tenant_id, item.quarantine)
                    quarantined_count += 1
                    reason_codes.add("parser_quarantine")
                    result_item = {
                        "item_order": item.item_order,
                        "quarantine_record_id": str(result.record_id),
                    }
                    if item.native_disposition is not None:
                        result_item["native_disposition"] = item.native_disposition
                    result_ids.append(result_item)
                    connection.execute(text(
                        "UPDATE eidos_import_request_items SET quarantine_record_id=:record_id WHERE tenant_id=:tenant AND request_id=:request AND item_order=:order"
                    ), {"record_id": result.record_id, "tenant": tenant_id, "request": request_id, "order": item.item_order})
            status = ("completed_with_errors" if accepted_count and quarantined_count
                      else "completed" if accepted_count else "quarantined")
            reason_code = "identity_conflict" if "identity_conflict" in reason_codes else (
                "parser_quarantine" if reason_codes else None)
            connection.execute(text(
                "UPDATE eidos_import_requests SET status=:status,updated_at=clock_timestamp() "
                "WHERE tenant_id=:tenant AND request_id=:request"
            ), {"status": status, "tenant": tenant_id, "request": request_id})
            connection.execute(text(
                "UPDATE eidos_import_jobs SET state=:status,lease_token=NULL,lease_expires_at=NULL,"
                "outcome_status=:status,result_ids=:result_ids,reason_code=:reason,updated_at=clock_timestamp() "
                "WHERE tenant_id=:tenant AND request_id=:request"
            ).bindparams(bindparam("result_ids", type_=JSON)), {
                "status": status, "result_ids": result_ids, "reason": reason_code,
                "tenant": tenant_id, "request": request_id,
            })
            event_id = uuid4()
            connection.execute(text(
                "INSERT INTO eidos_import_outbox (tenant_id,event_id,request_id,state,outcome_status,result_ids,reason_code) "
                "VALUES (:tenant,:event,:request,'pending',:status,:result_ids,:reason)"
            ).bindparams(bindparam("result_ids", type_=JSON)), {
                "tenant": tenant_id, "event": event_id, "request": request_id,
                "status": status, "result_ids": result_ids, "reason": reason_code,
            })
            return RequestResult(request_id, fingerprint, status, False)

    def process_request(self, tenant_id: str, request_id: str, payloads: Sequence[bytes], *,
                        import_intents: Sequence[str] | None = None) -> RequestResult:
        """Synchronously claim and finalize one durable tenant-scoped import job."""
        tenant_id, request_id = _required_tenant(tenant_id), _required_request_id(request_id)
        items = _prepare_items(payloads, import_intents)
        return self._execute_request_items(tenant_id, request_id, items)

    def prepare_native_request(
        self, tenant_id: str, request_id: str,
        items: Sequence[NativeRequestItem | IngestedConversation],
    ) -> RequestResult:
        """Prepare accepted, duplicate, and abstained native items as one request."""
        tenant_id, request_id = _required_tenant(tenant_id), _required_request_id(request_id)
        return self._prepare_request_items(
            tenant_id, request_id, _prepare_native_request_items(items),
        )

    def process_native_request(
        self, tenant_id: str, request_id: str,
        items: Sequence[NativeRequestItem | IngestedConversation],
    ) -> RequestResult:
        """Persist already-parsed native conversations through the request/job path.

        Native provenance supplies the exact original export-file digest and
        locator; conversations are not serialized and reparsed as internal M1
        documents. File and conversation identities remain distinct request items.
        """
        tenant_id, request_id = _required_tenant(tenant_id), _required_request_id(request_id)
        prepared = _prepare_native_request_items(items)
        return self._execute_request_items(tenant_id, request_id, prepared)

    def _execute_request_items(
        self, tenant_id: str, request_id: str, items: Sequence[_RequestItem],
    ) -> RequestResult:
        fingerprint = _request_fingerprint(items)
        claim = self._claim_import_job(tenant_id, request_id, items, fingerprint, 60)
        if claim.state == "busy":
            raise ImportJobBusyError("import request has a live worker lease")
        if claim.state != "claimed":
            return RequestResult(request_id, fingerprint, claim.outcome_status or claim.state, True)
        assert claim.lease_token is not None
        return self._finalize_import_job(tenant_id, request_id, items, fingerprint, claim.lease_token)

    def pending_import_events(self, tenant_id: str, limit: int = 100) -> list[dict[str, Any]]:
        tenant_id = _required_tenant(tenant_id)
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 500:
            raise ValueError("limit must be between 1 and 500")
        with self._engine.begin() as connection:
            _set_tenant(connection, tenant_id)
            return [dict(row) for row in connection.execute(text(
                "SELECT event_id,request_id,outcome_status,result_ids,reason_code,created_at "
                "FROM eidos_import_outbox WHERE tenant_id=:tenant AND state='pending' "
                "ORDER BY created_at,event_id LIMIT :limit"
            ), {"tenant": tenant_id, "limit": limit}).mappings()]

    def ack_import_event(self, tenant_id: str, event_id: UUID) -> bool:
        tenant_id = _required_tenant(tenant_id)
        with self._engine.begin() as connection:
            _set_tenant(connection, tenant_id)
            row = connection.execute(text(
                "SELECT state FROM eidos_import_outbox WHERE tenant_id=:tenant AND event_id=:event FOR UPDATE"
            ), {"tenant": tenant_id, "event": event_id}).mappings().first()
            if row is None or row["state"] == "revoked":
                return False
            if row["state"] == "acked":
                return True
            connection.execute(text(
                "UPDATE eidos_import_outbox SET state='acked',acked_at=clock_timestamp() "
                "WHERE tenant_id=:tenant AND event_id=:event"
            ), {"tenant": tenant_id, "event": event_id})
            return True

    def cancel_request(self, tenant_id: str, request_id: str) -> bool:
        tenant_id, request_id = _required_tenant(tenant_id), _required_request_id(request_id)
        with self._engine.begin() as connection:
            _set_tenant(connection, tenant_id)
            identities = connection.execute(text(
                "SELECT source_id,source_revision FROM eidos_import_request_items "
                "WHERE tenant_id=:tenant AND request_id=:request ORDER BY source_id,source_revision"
            ), {"tenant": tenant_id, "request": request_id}).mappings().all()
            _lock_identities(connection, [(tenant_id, r["source_id"], r["source_revision"]) for r in identities])
            row = connection.execute(text(
                "SELECT status FROM eidos_import_requests WHERE tenant_id=:tenant AND request_id=:request FOR UPDATE"
            ), {"tenant": tenant_id, "request": request_id}).mappings().first()
            if row is None or row["status"] != "received":
                return False
            job = connection.execute(text(
                "SELECT state FROM eidos_import_jobs WHERE tenant_id=:tenant AND request_id=:request FOR UPDATE"
            ), {"tenant": tenant_id, "request": request_id}).mappings().first()
            if job and job["state"] != "claimed":
                return False
            connection.execute(text(
                "UPDATE eidos_import_requests SET status='cancelled',updated_at=now() WHERE tenant_id=:tenant AND request_id=:request"
            ), {"tenant": tenant_id, "request": request_id})
            if job:
                connection.execute(text(
                    "UPDATE eidos_import_jobs SET state='cancelled',lease_token=NULL,lease_expires_at=NULL,"
                    "updated_at=clock_timestamp() WHERE tenant_id=:tenant AND request_id=:request"
                ), {"tenant": tenant_id, "request": request_id})
            return True

    def delete_request(self, tenant_id: str, request_id: str) -> bool:
        tenant_id, request_id = _required_tenant(tenant_id), _required_request_id(request_id)
        with self._engine.begin() as connection:
            _set_tenant(connection, tenant_id)
            snapshot = connection.execute(text(
                "SELECT source_id,source_revision FROM eidos_import_request_items WHERE tenant_id=:tenant AND request_id=:request"
            ), {"tenant": tenant_id, "request": request_id}).mappings().all()
            _lock_identities(connection, [(tenant_id, r["source_id"], r["source_revision"]) for r in snapshot])
            request = connection.execute(text(
                "SELECT status FROM eidos_import_requests WHERE tenant_id=:tenant AND request_id=:request FOR UPDATE"
            ), {"tenant": tenant_id, "request": request_id}).mappings().first()
            if request is None or request["status"] in {"deleted", "source_deleted"}:
                return False
            job = connection.execute(text(
                "SELECT state FROM eidos_import_jobs WHERE tenant_id=:tenant AND request_id=:request FOR UPDATE"
            ), {"tenant": tenant_id, "request": request_id}).mappings().first()
            if job and job["state"] == "claimed":
                connection.execute(text(
                    "UPDATE eidos_import_jobs SET state='cancelled',lease_token=NULL,lease_expires_at=NULL,"
                    "updated_at=clock_timestamp() WHERE tenant_id=:tenant AND request_id=:request"
                ), {"tenant": tenant_id, "request": request_id})
            candidate_rows = connection.execute(text(
                "SELECT item_order,source_id,source_revision,import_id,quarantine_record_id FROM eidos_import_request_items "
                "WHERE tenant_id=:tenant AND request_id=:request ORDER BY item_order"
            ), {"tenant": tenant_id, "request": request_id}).mappings().all()
            self._lock_import_and_quarantine_rows(connection, tenant_id, candidate_rows)
            rows = connection.execute(text(
                "SELECT item_order,source_id,source_revision,import_id,quarantine_record_id FROM eidos_import_request_items "
                "WHERE tenant_id=:tenant AND request_id=:request ORDER BY item_order FOR UPDATE"
            ), {"tenant": tenant_id, "request": request_id}).mappings().all()
            self._remove_active_selection_refs(connection, tenant_id, request_id=request_id)
            connection.execute(text(
                "UPDATE eidos_import_requests SET status='deleted',updated_at=now() WHERE tenant_id=:tenant AND request_id=:request"
            ), {"tenant": tenant_id, "request": request_id})
            connection.execute(text(
                "DELETE FROM eidos_native_span_index WHERE tenant_id=:tenant AND request_id=:request"
            ), {"tenant": tenant_id, "request": request_id})
            imports = [r["import_id"] for r in rows if r["import_id"]]
            quarantines = [r["quarantine_record_id"] for r in rows if r["quarantine_record_id"]]
            connection.execute(text(
                "UPDATE eidos_import_request_items SET import_id=NULL,quarantine_record_id=NULL WHERE tenant_id=:tenant AND request_id=:request"
            ), {"tenant": tenant_id, "request": request_id})
            for import_id in imports:
                remaining = connection.execute(text(
                    "SELECT 1 FROM eidos_import_request_items i JOIN eidos_import_requests r USING(tenant_id,request_id) "
                    "WHERE i.tenant_id=:tenant AND i.import_id=:id AND r.status IN ('received','completed','completed_with_errors','quarantined') LIMIT 1"
                ), {"tenant": tenant_id, "id": import_id}).first()
                if not remaining:
                    self._delete_import_and_purge_pdm(connection, tenant_id, import_id)
            for record_id in quarantines:
                remaining = connection.execute(text(
                    "SELECT 1 FROM eidos_import_request_items i JOIN eidos_import_requests r USING(tenant_id,request_id) "
                    "WHERE i.tenant_id=:tenant AND i.quarantine_record_id=:id AND r.status IN ('received','completed','completed_with_errors','quarantined') LIMIT 1"
                ), {"tenant": tenant_id, "id": record_id}).first()
                if not remaining:
                    connection.execute(text("DELETE FROM eidos_parser_quarantine_records WHERE tenant_id=:tenant AND quarantine_record_id=:id"),
                                       {"tenant": tenant_id, "id": record_id})
            for source_id, revision in sorted({(r["source_id"], r["source_revision"]) for r in rows
                                                if r["source_id"] and r["source_revision"]}):
                self._clear_empty_fence(connection, tenant_id, source_id, revision)
            connection.execute(text(
                "DELETE FROM eidos_import_request_items WHERE tenant_id=:tenant AND request_id=:request"
            ), {"tenant": tenant_id, "request": request_id})
            connection.execute(text(
                "UPDATE eidos_import_outbox SET state='revoked' WHERE tenant_id=:tenant AND request_id=:request AND state='pending'"
            ), {"tenant": tenant_id, "request": request_id})
            return True

    def delete_request_item(self, tenant_id: str, request_id: str, item_order: int) -> bool:
        """Delete one completed request item while preserving its sibling items.

        The tenant and request boundary are checked in every query. A missing,
        foreign, already deleted, or non-completed item returns ``False``.
        Removing an active alias advances the tenant selection generation so
        snapshots made against the previous selection cannot be read.
        """
        tenant_id, request_id = _required_tenant(tenant_id), _required_request_id(request_id)
        if isinstance(item_order, bool) or not isinstance(item_order, int) or item_order < 0:
            raise ValueError("item_order must be a non-negative integer")
        with self._engine.begin() as connection:
            _set_tenant(connection, tenant_id)
            initial = connection.execute(text(
                "SELECT source_id,source_revision,import_id,quarantine_record_id "
                "FROM eidos_import_request_items "
                "WHERE tenant_id=:tenant AND request_id=:request AND item_order=:order"
            ), {"tenant": tenant_id, "request": request_id, "order": item_order}).mappings().one_or_none()
            if initial is None:
                return False
            if initial["source_id"] and initial["source_revision"]:
                _lock_identities(connection, [(tenant_id, initial["source_id"], initial["source_revision"])])
            request = connection.execute(text(
                "SELECT status FROM eidos_import_requests "
                "WHERE tenant_id=:tenant AND request_id=:request FOR UPDATE"
            ), {"tenant": tenant_id, "request": request_id}).mappings().one_or_none()
            if request is None or request["status"] not in {"completed", "completed_with_errors", "quarantined"}:
                return False
            job = connection.execute(text(
                "SELECT state,result_ids FROM eidos_import_jobs "
                "WHERE tenant_id=:tenant AND request_id=:request FOR UPDATE"
            ), {"tenant": tenant_id, "request": request_id}).mappings().one_or_none()
            self._lock_import_and_quarantine_rows(connection, tenant_id, [initial])
            item = connection.execute(text(
                "SELECT source_id,source_revision,import_id,quarantine_record_id "
                "FROM eidos_import_request_items "
                "WHERE tenant_id=:tenant AND request_id=:request AND item_order=:order FOR UPDATE"
            ), {"tenant": tenant_id, "request": request_id, "order": item_order}).mappings().one_or_none()
            if item is None:
                return False
            if any(item[key] != initial[key] for key in (
                "source_id", "source_revision", "import_id", "quarantine_record_id"
            )):
                raise RuntimeError("request item changed while deletion was acquiring locks; retry deletion")

            self._remove_active_selection_refs(
                connection, tenant_id, request_id=request_id, item_order=item_order,
            )
            if job is not None and job["result_ids"] is not None:
                retained_job_results = [
                    result for result in job["result_ids"]
                    if result.get("item_order") != item_order
                ]
                if len(retained_job_results) != len(job["result_ids"]):
                    connection.execute(text(
                        "UPDATE eidos_import_jobs SET result_ids=:result_ids "
                        "WHERE tenant_id=:tenant AND request_id=:request"
                    ).bindparams(bindparam("result_ids", type_=JSON)), {
                        "tenant": tenant_id, "request": request_id,
                        "result_ids": retained_job_results,
                    })
            outbox = connection.execute(text(
                "SELECT state,result_ids FROM eidos_import_outbox "
                "WHERE tenant_id=:tenant AND request_id=:request FOR UPDATE"
            ), {"tenant": tenant_id, "request": request_id}).mappings().one_or_none()
            if outbox is not None and outbox["state"] == "pending":
                retained_results = [
                    result for result in outbox["result_ids"]
                    if result.get("item_order") != item_order
                ]
                if len(retained_results) != len(outbox["result_ids"]):
                    connection.execute(text(
                        "UPDATE eidos_import_outbox SET result_ids=:result_ids "
                        "WHERE tenant_id=:tenant AND request_id=:request AND state='pending'"
                    ).bindparams(bindparam("result_ids", type_=JSON)), {
                        "tenant": tenant_id, "request": request_id, "result_ids": retained_results,
                    })
            connection.execute(text(
                "DELETE FROM eidos_import_request_items "
                "WHERE tenant_id=:tenant AND request_id=:request AND item_order=:order"
            ), {"tenant": tenant_id, "request": request_id, "order": item_order})

            if item["import_id"]:
                live_import = connection.execute(text(
                    "SELECT 1 FROM eidos_import_request_items i "
                    "JOIN eidos_import_requests r USING(tenant_id,request_id) "
                    "WHERE i.tenant_id=:tenant AND i.import_id=:id "
                    "AND r.status IN ('received','completed','completed_with_errors','quarantined') LIMIT 1"
                ), {"tenant": tenant_id, "id": item["import_id"]}).first()
                if not live_import:
                    self._delete_import_and_purge_pdm(connection, tenant_id, item["import_id"])
            if item["quarantine_record_id"]:
                live_quarantine = connection.execute(text(
                    "SELECT 1 FROM eidos_import_request_items i "
                    "JOIN eidos_import_requests r USING(tenant_id,request_id) "
                    "WHERE i.tenant_id=:tenant AND i.quarantine_record_id=:id "
                    "AND r.status IN ('received','completed','completed_with_errors','quarantined') LIMIT 1"
                ), {"tenant": tenant_id, "id": item["quarantine_record_id"]}).first()
                if not live_quarantine:
                    connection.execute(text(
                        "DELETE FROM eidos_parser_quarantine_records "
                        "WHERE tenant_id=:tenant AND quarantine_record_id=:id"
                    ), {"tenant": tenant_id, "id": item["quarantine_record_id"]})
            self._clear_empty_fence(
                connection, tenant_id, item["source_id"], item["source_revision"],
            )
            return True

    def delete_source(self, tenant_id: str, source_id: str, source_revision: str) -> bool:
        for attempt in range(5):
            try:
                return self._delete_source_once(tenant_id, source_id, source_revision)
            except RuntimeError as exc:
                if "source deletion raced with a request" not in str(exc) or attempt == 4:
                    raise
        raise AssertionError("unreachable")

    def _delete_source_once(self, tenant_id: str, source_id: str, source_revision: str) -> bool:
        tenant_id = _required_tenant(tenant_id)
        if not source_id or not source_revision:
            raise ValueError("source identity must be recoverable")
        if source_id.startswith("chatgpt-native:"):
            return self._delete_native_source_once(tenant_id, source_id, source_revision)
        with self._engine.begin() as connection:
            _set_tenant(connection, tenant_id)
            initial_request_ids = connection.execute(text(
                "SELECT DISTINCT request_id FROM eidos_import_request_items WHERE tenant_id=:tenant AND source_id=:source AND source_revision=:revision ORDER BY request_id"
            ), {"tenant": tenant_id, "source": source_id, "revision": source_revision}).scalars().all()
            all_identities = connection.execute(text(
                "SELECT DISTINCT source_id,source_revision FROM eidos_import_request_items "
                "WHERE tenant_id=:tenant AND request_id=ANY(:ids) ORDER BY source_id,source_revision"
            ), {"tenant": tenant_id, "ids": initial_request_ids}).mappings().all() if initial_request_ids else []
            _lock_identities(connection, [(tenant_id, source_id, source_revision),
                *((tenant_id, row["source_id"], row["source_revision"]) for row in all_identities)])
            request_ids = connection.execute(text(
                "SELECT DISTINCT request_id FROM eidos_import_request_items WHERE tenant_id=:tenant AND source_id=:source AND source_revision=:revision ORDER BY request_id"
            ), {"tenant": tenant_id, "source": source_id, "revision": source_revision}).scalars().all()
            if request_ids != initial_request_ids:
                raise RuntimeError("source deletion raced with a request; retry the deletion")
            if request_ids:
                refs = connection.execute(text(
                    "SELECT DISTINCT import_id,quarantine_record_id,source_id,source_revision "
                    "FROM eidos_import_request_items WHERE tenant_id=:tenant AND request_id=ANY(:ids)"
                ), {"tenant": tenant_id, "ids": request_ids}).mappings().all()
                connection.execute(text(
                    "SELECT request_id FROM eidos_import_requests WHERE tenant_id=:tenant AND request_id=ANY(:ids) ORDER BY request_id FOR UPDATE"
                ), {"tenant": tenant_id, "ids": request_ids}).all()
                connection.execute(text(
                    "SELECT request_id FROM eidos_import_jobs WHERE tenant_id=:tenant AND request_id=ANY(:ids) ORDER BY request_id FOR UPDATE"
                ), {"tenant": tenant_id, "ids": request_ids}).all()
                connection.execute(text(
                    "UPDATE eidos_import_jobs SET state='cancelled',lease_token=NULL,lease_expires_at=NULL,"
                    "updated_at=clock_timestamp() WHERE tenant_id=:tenant AND request_id=ANY(:ids) AND state='claimed'"
                ), {"tenant": tenant_id, "ids": request_ids})
                self._lock_import_and_quarantine_rows(connection, tenant_id, refs)
                connection.execute(text(
                    "SELECT request_id,item_order FROM eidos_import_request_items "
                    "WHERE tenant_id=:tenant AND request_id=ANY(:ids) ORDER BY request_id,item_order FOR UPDATE"
                ), {"tenant": tenant_id, "ids": request_ids}).all()
                self._remove_active_selection_refs(connection, tenant_id, request_ids=request_ids)
                connection.execute(text(
                    "UPDATE eidos_import_requests SET status='source_deleted',updated_at=now() WHERE tenant_id=:tenant AND request_id=ANY(:ids)"
                ), {"tenant": tenant_id, "ids": request_ids})
                # A revoked multi-item request loses every read/reference handle.
                connection.execute(text(
                    "DELETE FROM eidos_import_request_items WHERE tenant_id=:tenant AND request_id=ANY(:ids)"
                ), {"tenant": tenant_id, "ids": request_ids})
                connection.execute(text(
                    "UPDATE eidos_import_outbox SET state='revoked' WHERE tenant_id=:tenant "
                    "AND request_id=ANY(:ids) AND state='pending'"
                ), {"tenant": tenant_id, "ids": request_ids})
                for ref in refs:
                    if ref["import_id"]:
                        live = connection.execute(text(
                            "SELECT 1 FROM eidos_import_request_items i JOIN eidos_import_requests r USING(tenant_id,request_id) "
                            "WHERE i.tenant_id=:tenant AND i.import_id=:id AND r.status IN ('received','completed','completed_with_errors','quarantined') LIMIT 1"
                        ), {"tenant": tenant_id, "id": ref["import_id"]}).first()
                        if not live and (ref["source_id"], ref["source_revision"]) != (source_id, source_revision):
                            self._delete_import_and_purge_pdm(connection, tenant_id, ref["import_id"])
                    if ref["quarantine_record_id"]:
                        live = connection.execute(text(
                            "SELECT 1 FROM eidos_import_request_items i JOIN eidos_import_requests r USING(tenant_id,request_id) "
                            "WHERE i.tenant_id=:tenant AND i.quarantine_record_id=:id AND r.status IN ('received','completed','completed_with_errors','quarantined') LIMIT 1"
                        ), {"tenant": tenant_id, "id": ref["quarantine_record_id"]}).first()
                        if not live and (ref["source_id"], ref["source_revision"]) != (source_id, source_revision):
                            connection.execute(text("DELETE FROM eidos_parser_quarantine_records WHERE tenant_id=:tenant AND quarantine_record_id=:id"),
                                               {"tenant": tenant_id, "id": ref["quarantine_record_id"]})
            identity_imports = connection.execute(text(
                "SELECT import_id FROM eidos_imports WHERE tenant_id=:tenant AND source_id=:source AND source_revision=:revision "
                "ORDER BY import_id"
            ), {"tenant": tenant_id, "source": source_id, "revision": source_revision}).scalars().all()
            for current_import_id in identity_imports:
                self._delete_import_and_purge_pdm(connection, tenant_id, current_import_id)
            connection.execute(text(
                "DELETE FROM eidos_parser_quarantine_records WHERE tenant_id=:tenant AND source_id=:source AND source_revision=:revision"
            ), {"tenant": tenant_id, "source": source_id, "revision": source_revision})
            connection.execute(text(
                "DELETE FROM eidos_source_identity_fences WHERE tenant_id=:tenant AND source_id=:source AND source_revision=:revision"
            ), {"tenant": tenant_id, "source": source_id, "revision": source_revision})
            for identity in all_identities:
                self._clear_empty_fence(connection, tenant_id, identity["source_id"], identity["source_revision"])
            return True

    def _delete_native_source_once(self, tenant_id: str, source_id: str, source_revision: str) -> bool:
        """Atomically remove every native alias while preserving request siblings."""
        with self._engine.begin() as connection:
            _set_tenant(connection, tenant_id)
            initial_aliases = connection.execute(text(
                "SELECT request_id,item_order FROM eidos_import_request_items "
                "WHERE tenant_id=:tenant AND source_id=:source AND source_revision=:revision "
                "ORDER BY request_id,item_order"
            ), {"tenant": tenant_id, "source": source_id, "revision": source_revision}).mappings().all()
            request_ids = sorted({row["request_id"] for row in initial_aliases})
            other_identities = connection.execute(text(
                "SELECT DISTINCT source_id,source_revision FROM eidos_import_request_items "
                "WHERE tenant_id=:tenant AND request_id=ANY(:requests) "
                "ORDER BY source_id,source_revision"
            ), {"tenant": tenant_id, "requests": request_ids}).mappings().all() if request_ids else []
            _lock_identities(connection, [
                (tenant_id, source_id, source_revision),
                *((tenant_id, row["source_id"], row["source_revision"]) for row in other_identities),
            ])
            aliases = connection.execute(text(
                "SELECT request_id,item_order FROM eidos_import_request_items "
                "WHERE tenant_id=:tenant AND source_id=:source AND source_revision=:revision "
                "ORDER BY request_id,item_order"
            ), {"tenant": tenant_id, "source": source_id, "revision": source_revision}).mappings().all()
            if [(row["request_id"], row["item_order"]) for row in aliases] != [
                (row["request_id"], row["item_order"]) for row in initial_aliases
            ]:
                raise RuntimeError("source deletion raced with a request; retry the deletion")

            request_rows = connection.execute(text(
                "SELECT request_id,status FROM eidos_import_requests "
                "WHERE tenant_id=:tenant AND request_id=ANY(:requests) ORDER BY request_id FOR UPDATE"
            ), {"tenant": tenant_id, "requests": request_ids}).mappings().all() if request_ids else []
            if any(row["status"] not in {
                "completed", "completed_with_errors", "quarantined", "cancelled"
            } for row in request_rows):
                raise ValueError("native source deletion requires completed or cancelled requests")
            jobs = connection.execute(text(
                "SELECT request_id,state,result_ids FROM eidos_import_jobs "
                "WHERE tenant_id=:tenant AND request_id=ANY(:requests) ORDER BY request_id FOR UPDATE"
            ), {"tenant": tenant_id, "requests": request_ids}).mappings().all() if request_ids else []
            if any(row["state"] == "claimed" for row in jobs):
                raise ValueError("native source deletion cannot race an active import lease")

            target_items = connection.execute(text(
                "SELECT request_id,item_order,import_id,quarantine_record_id,source_id,source_revision "
                "FROM eidos_import_request_items WHERE tenant_id=:tenant AND source_id=:source "
                "AND source_revision=:revision ORDER BY request_id,item_order"
            ), {"tenant": tenant_id, "source": source_id,
                "revision": source_revision}).mappings().all()
            self._lock_import_and_quarantine_rows(connection, tenant_id, target_items)
            locked_items = connection.execute(text(
                "SELECT request_id,item_order,import_id,quarantine_record_id,source_id,source_revision "
                "FROM eidos_import_request_items WHERE tenant_id=:tenant AND source_id=:source "
                "AND source_revision=:revision ORDER BY request_id,item_order FOR UPDATE"
            ), {"tenant": tenant_id, "source": source_id,
                "revision": source_revision}).mappings().all()
            if [(row["request_id"], row["item_order"], row["import_id"], row["quarantine_record_id"])
                for row in locked_items] != [
                (row["request_id"], row["item_order"], row["import_id"], row["quarantine_record_id"])
                for row in target_items
            ]:
                raise RuntimeError("source deletion raced with a request; retry the deletion")

            items_by_request: dict[str, set[int]] = {}
            for row in locked_items:
                items_by_request.setdefault(row["request_id"], set()).add(row["item_order"])
                self._remove_active_selection_refs(
                    connection, tenant_id, request_id=row["request_id"], item_order=row["item_order"],
                )
            jobs_by_request = {row["request_id"]: row for row in jobs}
            for request_id, orders in items_by_request.items():
                job = jobs_by_request.get(request_id)
                if job is not None and job["result_ids"] is not None:
                    results = [item for item in job["result_ids"] if item.get("item_order") not in orders]
                    connection.execute(text(
                        "UPDATE eidos_import_jobs SET result_ids=:results "
                        "WHERE tenant_id=:tenant AND request_id=:request"
                    ).bindparams(bindparam("results", type_=JSON)), {
                        "tenant": tenant_id, "request": request_id, "results": results,
                    })
                outbox = connection.execute(text(
                    "SELECT state,result_ids FROM eidos_import_outbox "
                    "WHERE tenant_id=:tenant AND request_id=:request FOR UPDATE"
                ), {"tenant": tenant_id, "request": request_id}).mappings().one_or_none()
                if outbox is not None and outbox["state"] == "pending":
                    results = [item for item in outbox["result_ids"] if item.get("item_order") not in orders]
                    connection.execute(text(
                        "UPDATE eidos_import_outbox SET result_ids=:results "
                        "WHERE tenant_id=:tenant AND request_id=:request AND state='pending'"
                    ).bindparams(bindparam("results", type_=JSON)), {
                        "tenant": tenant_id, "request": request_id, "results": results,
                    })

            connection.execute(text(
                "DELETE FROM eidos_import_request_items WHERE tenant_id=:tenant "
                "AND source_id=:source AND source_revision=:revision"
            ), {"tenant": tenant_id, "source": source_id, "revision": source_revision})

            import_ids = sorted({row["import_id"] for row in locked_items if row["import_id"]}, key=str)
            quarantine_ids = sorted({row["quarantine_record_id"] for row in locked_items
                                     if row["quarantine_record_id"]}, key=str)
            for import_id in import_ids:
                live = connection.execute(text(
                    "SELECT 1 FROM eidos_import_request_items i JOIN eidos_import_requests r "
                    "USING(tenant_id,request_id) WHERE i.tenant_id=:tenant AND i.import_id=:id "
                    "AND r.status IN ('received','completed','completed_with_errors','quarantined') LIMIT 1"
                ), {"tenant": tenant_id, "id": import_id}).first()
                if not live:
                    self._delete_import_and_purge_pdm(connection, tenant_id, import_id)
            for record_id in quarantine_ids:
                live = connection.execute(text(
                    "SELECT 1 FROM eidos_import_request_items i JOIN eidos_import_requests r "
                    "USING(tenant_id,request_id) WHERE i.tenant_id=:tenant AND i.quarantine_record_id=:id "
                    "AND r.status IN ('received','completed','completed_with_errors','quarantined') LIMIT 1"
                ), {"tenant": tenant_id, "id": record_id}).first()
                if not live:
                    connection.execute(text(
                        "DELETE FROM eidos_parser_quarantine_records "
                        "WHERE tenant_id=:tenant AND quarantine_record_id=:id"
                    ), {"tenant": tenant_id, "id": record_id})
            connection.execute(text(
                "DELETE FROM eidos_imports WHERE tenant_id=:tenant AND source_id=:source AND source_revision=:revision"
            ), {"tenant": tenant_id, "source": source_id, "revision": source_revision})
            connection.execute(text(
                "DELETE FROM eidos_parser_quarantine_records WHERE tenant_id=:tenant "
                "AND source_id=:source AND source_revision=:revision"
            ), {"tenant": tenant_id, "source": source_id, "revision": source_revision})
            connection.execute(text(
                "DELETE FROM eidos_source_identity_fences WHERE tenant_id=:tenant "
                "AND source_id=:source AND source_revision=:revision"
            ), {"tenant": tenant_id, "source": source_id, "revision": source_revision})
            return True

    def get_request_item_status(
        self, tenant_id: str, request_id: str, item_order: int
    ) -> RequestItemStatus | None:
        """Read one sanitized request/item phase and current selection in one transaction."""
        tenant_id, request_id = _required_tenant(tenant_id), _required_request_id(request_id)
        if isinstance(item_order, bool) or not isinstance(item_order, int) or item_order < 0:
            raise ValueError("item_order must be a non-negative integer")
        with self._engine.begin() as connection:
            _set_tenant(connection, tenant_id)
            identities = connection.execute(text(
                "SELECT source_id,source_revision FROM eidos_import_request_items "
                "WHERE tenant_id=:tenant AND request_id=:request ORDER BY source_id,source_revision"
            ), {"tenant": tenant_id, "request": request_id}).mappings().all()
            _lock_identities(connection, [
                (tenant_id, row["source_id"], row["source_revision"]) for row in identities
            ])
            request = connection.execute(text(
                "SELECT status FROM eidos_import_requests "
                "WHERE tenant_id=:tenant AND request_id=:request FOR SHARE"
            ), {"tenant": tenant_id, "request": request_id}).mappings().one_or_none()
            if request is None or request["status"] in {"deleted", "source_deleted"}:
                return None
            job = connection.execute(text(
                "SELECT state,lease_expires_at>clock_timestamp() AS lease_live "
                "FROM eidos_import_jobs WHERE tenant_id=:tenant AND request_id=:request FOR SHARE"
            ), {"tenant": tenant_id, "request": request_id}).mappings().one_or_none()
            item = connection.execute(text(
                "SELECT item_order,import_id,quarantine_record_id,source_id,source_revision,source_sha256,identity_sha256,"
                "contract_version,parser_version,native_disposition FROM eidos_import_request_items "
                "WHERE tenant_id=:tenant AND request_id=:request AND item_order=:order FOR SHARE"
            ), {"tenant": tenant_id, "request": request_id, "order": item_order}).mappings().one_or_none()
            if item is None:
                return None
            selection = connection.execute(text(
                "SELECT generation FROM eidos_active_import_selections WHERE tenant_id=:tenant FOR SHARE"
            ), {"tenant": tenant_id}).mappings().one_or_none()
            selected_import_id = None
            if selection is not None:
                selected_import_id = connection.execute(text(
                    "SELECT import_id FROM eidos_active_import_selection_refs "
                    "WHERE tenant_id=:tenant AND request_id=:request AND item_order=:order"
                ), {"tenant": tenant_id, "request": request_id, "order": item_order}).scalar_one_or_none()

            imported = None
            if item["import_id"] is not None:
                imported = connection.execute(text(
                    "SELECT status FROM eidos_imports WHERE tenant_id=:tenant AND import_id=:import_id "
                    "AND source_id=:source AND source_revision=:revision AND identity_sha256=:digest"
                ), {
                    "tenant": tenant_id,
                    "import_id": item["import_id"],
                    "source": item["source_id"],
                    "revision": item["source_revision"],
                    "digest": item["identity_sha256"],
                }).mappings().one_or_none()

            request_phase = request["status"]
            if request_phase not in {
                "received", "completed", "completed_with_errors", "quarantined", "cancelled"
            }:
                raise ValueError("stored request status is invalid")
            if job is None:
                job_phase = "not_started" if request_phase == "received" else "not_recorded"
            elif job["state"] == "claimed":
                job_phase = "claimed" if job["lease_live"] else "retryable"
            else:
                job_phase = job["state"]

            if request_phase == "cancelled":
                item_outcome = "cancelled"
                reason_code = None
            elif item["quarantine_record_id"] is not None:
                item_outcome = "quarantined"
                reason_code = "parser_quarantine"
            elif imported is not None and imported["status"] == "quarantined":
                item_outcome = "quarantined"
                reason_code = "identity_conflict"
            elif imported is not None and imported["status"] == "accepted":
                item_outcome = "duplicate" if item["native_disposition"] == "duplicate" else "accepted"
                reason_code = None
            else:
                item_outcome = "pending"
                reason_code = None

            selected = (
                item_outcome in {"accepted", "duplicate"}
                and item["import_id"] is not None
                and selected_import_id == item["import_id"]
            )
            return RequestItemStatus(
                request_id=request_id,
                item_order=item_order,
                request_phase=request_phase,
                job_phase=job_phase,
                item_outcome=item_outcome,
                reason_code=reason_code,
                selected=selected,
                selection_generation=selection["generation"] if selection is not None else None,
                import_id=str(item["import_id"]) if selected else None,
                contract_version=item["contract_version"] if selected else None,
                parser_version=item["parser_version"] if selected else None,
            )

    def get_request(self, tenant_id: str, request_id: str) -> dict[str, Any] | None:
        tenant_id, request_id = _required_tenant(tenant_id), _required_request_id(request_id)
        with self._engine.begin() as connection:
            _set_tenant(connection, tenant_id)
            identities = connection.execute(text(
                "SELECT source_id,source_revision FROM eidos_import_request_items WHERE tenant_id=:tenant AND request_id=:request"
            ), {"tenant": tenant_id, "request": request_id}).mappings().all()
            _lock_identities(connection, [(tenant_id, r["source_id"], r["source_revision"]) for r in identities])
            request = connection.execute(text(
                "SELECT request_id,fingerprint,status,created_at,updated_at FROM eidos_import_requests WHERE tenant_id=:tenant AND request_id=:request"
            ), {"tenant": tenant_id, "request": request_id}).mappings().first()
            if request is None:
                return None
            items = connection.execute(text(
                "SELECT item_order,source_id,source_revision,source_sha256,identity_sha256,source_locator,native_disposition,"
                "import_intent,import_id,quarantine_record_id "
                "FROM eidos_import_request_items WHERE tenant_id=:tenant AND request_id=:request ORDER BY item_order"
            ), {"tenant": tenant_id, "request": request_id}).mappings().all()
            summaries = []
            for item in items:
                reason = None
                if item["quarantine_record_id"]:
                    reason = connection.execute(text(
                        "SELECT reason FROM eidos_parser_quarantine_records WHERE tenant_id=:tenant AND quarantine_record_id=:id"
                    ), {"tenant": tenant_id, "id": item["quarantine_record_id"]}).scalar_one_or_none()
                item_status = "quarantined" if item["quarantine_record_id"] else None
                if item["import_id"]:
                    imported = connection.execute(text(
                        "SELECT status,quarantine_reason FROM eidos_imports WHERE tenant_id=:tenant AND import_id=:id"
                    ), {"tenant": tenant_id, "id": item["import_id"]}).mappings().first()
                    if imported:
                        item_status = imported["status"]
                        reason = imported["quarantine_reason"]
                summaries.append({**dict(item), "item_status": item_status, "quarantine_reason": reason})
            return {"request": dict(request), "items": summaries}

    def get_request_import(self, tenant_id: str, request_id: str, item_order: int) -> dict[str, Any] | None:
        tenant_id, request_id = _required_tenant(tenant_id), _required_request_id(request_id)
        with self._engine.begin() as connection:
            _set_tenant(connection, tenant_id)
            identities = connection.execute(text(
                "SELECT source_id,source_revision FROM eidos_import_request_items WHERE tenant_id=:tenant AND request_id=:request"
            ), {"tenant": tenant_id, "request": request_id}).mappings().all()
            _lock_identities(connection, [(tenant_id, r["source_id"], r["source_revision"]) for r in identities])
            request = connection.execute(text(
                "SELECT status FROM eidos_import_requests WHERE tenant_id=:tenant AND request_id=:request"
            ), {"tenant": tenant_id, "request": request_id}).mappings().first()
            if request is None or request["status"] not in {"completed", "completed_with_errors"}:
                return None
            item = connection.execute(text(
                "SELECT import_id,source_sha256,source_locator FROM eidos_import_request_items "
                "WHERE tenant_id=:tenant AND request_id=:request AND item_order=:order"
            ), {"tenant": tenant_id, "request": request_id, "order": item_order}).mappings().first()
            if item is None or item["import_id"] is None:
                return None
            imported = connection.execute(text(
                "SELECT status FROM eidos_imports WHERE tenant_id=:tenant AND import_id=:id"
            ), {"tenant": tenant_id, "id": item["import_id"]}).scalar_one_or_none()
            if imported != "accepted":
                return None
            result = _get_import(connection, tenant_id, item["import_id"])
            if result is not None:
                result["request_provenance"] = {
                    "source_sha256": item["source_sha256"],
                    "source_locator": item["source_locator"],
                }
            return result

    def get_request_evidence(self, tenant_id: str, request_id: str, item_order: int) -> list[dict[str, Any]] | None:
        """Return only validated evidence for an active completed request item."""
        tenant_id, request_id = _required_tenant(tenant_id), _required_request_id(request_id)
        with self._engine.begin() as connection:
            _set_tenant(connection, tenant_id)
            identities = connection.execute(text(
                "SELECT source_id,source_revision FROM eidos_import_request_items WHERE tenant_id=:tenant AND request_id=:request"
            ), {"tenant": tenant_id, "request": request_id}).mappings().all()
            _lock_identities(connection, [(tenant_id, r["source_id"], r["source_revision"]) for r in identities])
            request = connection.execute(text(
                "SELECT status FROM eidos_import_requests WHERE tenant_id=:tenant AND request_id=:request"
            ), {"tenant": tenant_id, "request": request_id}).mappings().first()
            if request is None or request["status"] not in {"completed", "completed_with_errors"}:
                return None
            item = connection.execute(text(
                "SELECT import_id FROM eidos_import_request_items WHERE tenant_id=:tenant AND request_id=:request AND item_order=:order"
            ), {"tenant": tenant_id, "request": request_id, "order": item_order}).mappings().first()
            if item is None or item["import_id"] is None:
                return None
            status = connection.execute(text(
                "SELECT status FROM eidos_imports WHERE tenant_id=:tenant AND import_id=:id"
            ), {"tenant": tenant_id, "id": item["import_id"]}).scalar_one_or_none()
            if status != "accepted":
                return None
            return [dict(row) for row in connection.execute(text(
                "SELECT evidence_id,source_message_id,source_role,content_part_id,start_offset,end_offset,exact_text,text_sha256 "
                "FROM eidos_evidence_spans WHERE tenant_id=:tenant AND import_id=:id ORDER BY evidence_id"
            ), {"tenant": tenant_id, "id": item["import_id"]}).mappings().all()]

    def search_music_preference_evidence(
        self,
        tenant_id: str,
        request_id: str,
        item_order: int,
        *,
        source_id: str,
        source_revision: str,
        source_sha256: str,
        slot_id: str = MUSIC_PREFERENCE_SLOT,
        embedding_version: str | None = None,
        expected_result_id: str | None = None,
        start_utc: datetime | None = None,
        end_utc: datetime | None = None,
    ) -> EvidenceSearchResult | None:
        """Search exact active direct-user music evidence for one synthetic source.

        The unbounded query admits unknown-time evidence as support, but returns it
        separately. A dated query applies a half-open UTC interval only to known
        times. ``None`` denotes an unavailable or stale selected source.
        """
        tenant_id, request_id = _required_tenant(tenant_id), _required_request_id(request_id)
        if isinstance(item_order, bool) or not isinstance(item_order, int) or item_order < 0:
            raise ValueError("item_order must be a non-negative integer")
        if (start_utc is None) != (end_utc is None):
            raise ValueError("start_utc and end_utc must be provided together")
        if start_utc is not None:
            if (start_utc.tzinfo is None or start_utc.utcoffset() is None
                    or end_utc is None or end_utc.tzinfo is None or end_utc.utcoffset() is None):
                raise ValueError("UTC bounds must be timezone-aware")
            start_utc, end_utc = start_utc.astimezone(timezone.utc), end_utc.astimezone(timezone.utc)
            if end_utc <= start_utc:
                raise ValueError("end_utc must be later than start_utc")
        source_rights_sha = None
        if source_id.startswith("chatgpt-native:"):
            source_rights_sha = _SPAN_SOURCE_RIGHTS_MANIFEST_BY_SHA256.get(source_sha256)
            if source_rights_sha is None:
                return None
            if embedding_version is not None:
                if not isinstance(embedding_version, str) or not embedding_version.strip():
                    raise ValueError("embedding_version must be non-empty when provided")
                return self._search_indexed_native_music_preference_evidence(
                    tenant_id, request_id, item_order, source_id=source_id, source_revision=source_revision,
                    source_sha256=source_sha256, embedding_version=embedding_version,
                    rights_shas=(source_rights_sha,),
                    slot_id=slot_id, expected_result_id=expected_result_id,
                    start_utc=start_utc, end_utc=end_utc,
                )
        with self._engine.begin() as connection:
            _set_tenant(connection, tenant_id)
            identities = connection.execute(text(
                "SELECT source_id,source_revision FROM eidos_import_request_items "
                "WHERE tenant_id=:tenant AND request_id=:request"
            ), {"tenant": tenant_id, "request": request_id}).mappings().all()
            if not identities:
                return None
            _lock_identities(connection, [(tenant_id, row["source_id"], row["source_revision"]) for row in identities])
            active = connection.execute(text(
                "SELECT i.import_id,i.source_id,i.source_revision,i.source_kind,i.source_sha256,selection.generation "
                "FROM eidos_import_requests r JOIN eidos_import_request_items ri USING(tenant_id,request_id) "
                "JOIN eidos_imports i ON i.tenant_id=ri.tenant_id AND i.import_id=ri.import_id "
                "JOIN eidos_active_import_selections selection ON selection.tenant_id=r.tenant_id "
                "JOIN eidos_active_import_selection_refs selected ON selected.tenant_id=ri.tenant_id "
                "AND selected.request_id=ri.request_id AND selected.item_order=ri.item_order "
                "AND selected.import_id=i.import_id "
                "WHERE r.tenant_id=:tenant AND r.request_id=:request AND ri.item_order=:order "
                "AND ri.source_id=:source AND ri.source_revision=:revision AND ri.source_sha256=:digest "
                "AND ri.identity_sha256=i.identity_sha256 "
                "AND r.status IN ('completed','completed_with_errors') AND i.status='accepted' "
                "AND ((i.source_kind='synthetic_fixture' AND i.source_id='synthetic:canonical-conversation' "
                "AND i.source_revision='1' AND i.source_sha256='cf931440ba044d7246b10a726f3fbad6ec98e092528e50f1ee5f4eb372242cc2') "
                "OR (i.source_kind='person_provided' AND i.source_id LIKE 'chatgpt-native:%' "
                "AND EXISTS (SELECT 1 FROM eidos_native_span_rights rights "
                "WHERE rights.tenant_id=i.tenant_id AND rights.source_sha256=i.source_sha256 "
                "AND rights.state='active' AND rights.rights_manifest_sha256=ANY(:rights_shas)))) "
                "FOR SHARE OF r,ri,i,selection"
            ), {"tenant": tenant_id, "request": request_id, "order": item_order,
                "source": source_id, "revision": source_revision, "digest": source_sha256,
                "rights_shas": [source_rights_sha] if source_rights_sha is not None else []
            }).mappings().one_or_none()
            if active is None:
                return None
            if slot_id != MUSIC_PREFERENCE_SLOT:
                return _identified_evidence_search_result(
                    tenant_id=tenant_id,
                    source_id=active["source_id"], source_revision=active["source_revision"],
                    source_sha256=active["source_sha256"], import_id=active["import_id"],
                    selection_generation=active["generation"], embedding_version=embedding_version,
                    rights_sha=source_rights_sha, slot_id=slot_id, start_utc=start_utc, end_utc=end_utc,
                    decision="abstain", claim=None, evidence=(), unknown_time_evidence=(),
                    reason="unsupported", expected_result_id=expected_result_id,
                )
            import_id = active["import_id"]
            rows = connection.execute(text(
                "SELECT ref.observation_id,ref.evidence_id,ref.source_message_locator, "
                "o.source_id,o.source_revision,o.source_message_id,o.content_part_id,o.source_role,o.observation_type, "
                "o.observation_version,o.hlm_catalog_version,o.hlm_resolver_version,o.hlm_decision,o.hlm_concept_id, "
                "o.hlm_reason_code,o.attributed_speaker,o.user_adopted, "
                "o.evidence_start,o.evidence_end,o.evidence_sha256_utf8,o.source_time_state,o.source_time_utc, "
                "m.slot_id,m.map_version,m.crosswalk_version,m.reason AS membership_reason,m.weight, "
                "u.reason AS unassigned_reason,e.source_message_id AS evidence_message_id,e.source_role AS evidence_role, "
                "e.content_part_id AS evidence_part_id,e.start_offset,e.end_offset,e.exact_text,e.text_sha256, "
                "msg.role AS message_role,msg.locator AS message_locator, "
                "msg.source_time_state AS message_time_state,msg.source_time_utc AS message_time_utc, "
                "part.part_type,part.text_content "
                "FROM eidos_pdm_import_observation_refs ref "
                "JOIN eidos_pdm_observations o USING(tenant_id,observation_row_id) "
                "LEFT JOIN eidos_pdm_memberships m ON m.tenant_id=ref.tenant_id "
                "AND m.observation_row_id=ref.observation_row_id AND m.slot_id=:slot "
                "AND m.map_version=:map_version AND m.crosswalk_version=:crosswalk_version "
                "LEFT JOIN eidos_pdm_unassigned u ON u.tenant_id=ref.tenant_id "
                "AND u.observation_row_id=ref.observation_row_id AND u.map_version='pdm-map:m2-fixture:v0.1.0' "
                "AND u.crosswalk_version=:crosswalk_version "
                "JOIN eidos_evidence_spans e ON e.tenant_id=ref.tenant_id AND e.import_id=ref.import_id AND e.evidence_id=ref.evidence_id "
                "JOIN eidos_messages msg ON msg.tenant_id=e.tenant_id AND msg.import_id=e.import_id AND msg.source_message_id=e.source_message_id "
                "JOIN eidos_content_parts part ON part.tenant_id=e.tenant_id AND part.import_id=e.import_id "
                "AND part.source_message_id=e.source_message_id AND part.content_part_id=e.content_part_id "
                "WHERE ref.tenant_id=:tenant AND ref.import_id=:import_id "
                "AND (msg.source_time_state='unknown' OR CAST(:start_utc AS TIMESTAMPTZ) IS NULL "
                "OR (msg.source_time_state='known' AND msg.source_time_utc>=CAST(:start_utc AS TIMESTAMPTZ) "
                "AND msg.source_time_utc<CAST(:end_utc AS TIMESTAMPTZ))) "
                "ORDER BY ref.evidence_id"
            ), {"tenant": tenant_id, "import_id": import_id, "slot": slot_id,
                "map_version": MAP_VERSION, "crosswalk_version": CROSSWALK_VERSION,
                "start_utc": start_utc, "end_utc": end_utc}).mappings().all()

            supported: list[dict[str, Any]] = []
            unknown: list[dict[str, Any]] = []
            ambiguous = False
            unsupported = False
            for row in rows:
                if (
                    row["source_id"] != active["source_id"]
                    or row["source_revision"] != active["source_revision"]
                    or row["evidence_id"] is None
                    or row["source_message_id"] != row["evidence_message_id"]
                    or row["source_message_locator"] != row["message_locator"]
                    or row["content_part_id"] != row["evidence_part_id"]
                    or row["evidence_start"] != row["start_offset"]
                    or row["evidence_end"] != row["end_offset"]
                    or row["evidence_sha256_utf8"] != row["text_sha256"]
                    or row["part_type"] != "text"
                    or not isinstance(row["text_content"], str)
                    or not isinstance(row["exact_text"], str)
                    or isinstance(row["start_offset"], bool)
                    or not isinstance(row["start_offset"], int)
                    or isinstance(row["end_offset"], bool)
                    or not isinstance(row["end_offset"], int)
                    or row["start_offset"] < 0
                    or row["end_offset"] <= row["start_offset"]
                    or row["end_offset"] > len(row["text_content"])
                    or row["exact_text"] != row["text_content"][row["start_offset"] : row["end_offset"]]
                    or sha256(row["exact_text"].encode("utf-8")).hexdigest() != row["text_sha256"]
                    or row["source_time_state"] != row["message_time_state"]
                    or row["source_time_utc"] != row["message_time_utc"]
                ):
                    raise ValueError("stored evidence lineage is inconsistent")
                if row["source_role"] != "user" or row["evidence_role"] != "user" or row["message_role"] != "user":
                    continue
                if (
                    (row["attributed_speaker"] is not None and not row["user_adopted"])
                    or (row["observation_type"] == "quoted_context" and not row["user_adopted"])
                ):
                    continue
                current_hlm = (
                    row["observation_version"] == OBSERVATION_RULE_VERSION
                    and row["hlm_catalog_version"] == CATALOG_VERSION
                    and row["hlm_resolver_version"] == RESOLVER_VERSION
                )
                if current_hlm and row["hlm_decision"] == "abstain":
                    if row["unassigned_reason"] == "ambiguous" and row["hlm_reason_code"] == "ambiguous":
                        ambiguous = True
                    elif row["unassigned_reason"] == "unsupported" and row["hlm_reason_code"] == "unsupported":
                        unsupported = True

                if row["membership_reason"] is None or row["weight"] is None or row["weight"] <= 0:
                    continue
                if (
                    row["observation_type"] != "direct_user"
                    or not current_hlm
                    or row["hlm_decision"] != "mapped"
                    or row["hlm_concept_id"] != "hlm:concept:preference:music"
                    or row["hlm_reason_code"] != "direct_support"
                ):
                    raise ValueError("stored music mapping lineage is inconsistent")
                span = {
                    "evidence_id": row["evidence_id"], "observation_id": row["observation_id"],
                    "source_id": row["source_id"], "source_revision": row["source_revision"],
                    "source_message_id": row["source_message_id"], "source_role": "user",
                    "content_part_id": row["content_part_id"], "start_offset": row["start_offset"],
                    "end_offset": row["end_offset"], "text_sha256": row["text_sha256"],
                    "exact_text": row["exact_text"], "source_time_state": row["source_time_state"],
                    "source_time_utc": row["source_time_utc"],
                }
                if row["source_time_state"] == "unknown":
                    unknown.append(span)
                elif row["source_time_state"] == "known":
                    supported.append(span)
            if supported or (start_utc is None and unknown):
                return _identified_evidence_search_result(
                    tenant_id=tenant_id,
                    source_id=active["source_id"], source_revision=active["source_revision"],
                    source_sha256=active["source_sha256"], import_id=active["import_id"],
                    selection_generation=active["generation"], embedding_version=embedding_version,
                    rights_sha=source_rights_sha, slot_id=slot_id, start_utc=start_utc, end_utc=end_utc,
                    decision="supported", claim="사용자는 음악을 좋아한다고 말했습니다.",
                    evidence=tuple(supported), unknown_time_evidence=tuple(unknown), reason=None,
                    expected_result_id=expected_result_id,
                )
            reason = (
                "unknown_time_only" if unknown
                else "ambiguous" if ambiguous
                else "unsupported" if unsupported
                else "insufficient"
            )
            return _identified_evidence_search_result(
                tenant_id=tenant_id,
                source_id=active["source_id"], source_revision=active["source_revision"],
                source_sha256=active["source_sha256"], import_id=active["import_id"],
                selection_generation=active["generation"], embedding_version=embedding_version,
                rights_sha=source_rights_sha, slot_id=slot_id, start_utc=start_utc, end_utc=end_utc,
                decision="abstain", claim=None, evidence=(), unknown_time_evidence=tuple(unknown),
                reason=reason, expected_result_id=expected_result_id,
            )

    def _search_indexed_native_music_preference_evidence(
        self,
        tenant_id: str,
        request_id: str,
        item_order: int,
        *,
        source_id: str,
        source_revision: str,
        source_sha256: str,
        embedding_version: str,
        rights_shas: Sequence[str],
        slot_id: str,
        expected_result_id: str | None,
        start_utc: datetime | None,
        end_utc: datetime | None,
    ) -> EvidenceSearchResult | None:
        """Read exact indexed native music evidence under current storage fences."""
        with self._engine.begin() as connection:
            _set_tenant(connection, tenant_id)
            identity = connection.execute(text(
                "SELECT source_id,source_revision FROM eidos_import_request_items "
                "WHERE tenant_id=:tenant AND request_id=:request AND item_order=:order"
            ), {"tenant": tenant_id, "request": request_id, "order": item_order}).mappings().one_or_none()
            if identity is None or identity["source_id"] != source_id or identity["source_revision"] != source_revision:
                return None
            _lock_identities(connection, [(tenant_id, source_id, source_revision)])
            current_index = connection.execute(text(
                "SELECT i.import_id,sel.generation,x.rights_manifest_sha256,x.span_transform_version "
                "FROM eidos_import_requests q "
                "JOIN eidos_import_request_items ri ON ri.tenant_id=q.tenant_id AND ri.request_id=q.request_id "
                "JOIN eidos_imports i ON i.tenant_id=ri.tenant_id AND i.import_id=ri.import_id "
                "JOIN eidos_active_import_selections sel ON sel.tenant_id=q.tenant_id "
                "JOIN eidos_active_import_selection_refs selected ON selected.tenant_id=ri.tenant_id "
                "AND selected.request_id=ri.request_id AND selected.item_order=ri.item_order AND selected.import_id=i.import_id "
                "JOIN eidos_native_span_index x ON x.tenant_id=i.tenant_id AND x.request_id=ri.request_id "
                "AND x.item_order=ri.item_order AND x.import_id=i.import_id "
                "JOIN eidos_native_span_rights rights ON rights.tenant_id=x.tenant_id "
                "AND rights.source_sha256=x.source_sha256 AND rights.rights_manifest_sha256=x.rights_manifest_sha256 "
                "AND rights.state='active' "
                "WHERE q.tenant_id=:tenant AND q.request_id=:request AND ri.item_order=:order "
                "AND q.status IN ('completed','completed_with_errors') AND i.status='accepted' "
                "AND ri.source_id=:source AND i.source_id=:source AND ri.source_revision=:revision "
                "AND i.source_revision=:revision AND ri.source_sha256=:source_sha AND i.source_sha256=:source_sha "
                "AND ri.identity_sha256=i.identity_sha256 AND sel.generation=x.selection_generation "
                "AND x.embedding_version=:embedding_version AND x.rights_manifest_sha256=ANY(:rights_shas) "
                "AND x.span_transform_version=:span_transform_version "
                "AND x.source_sha256=:source_sha AND x.source_locator=ri.source_locator "
                "ORDER BY x.rights_manifest_sha256,x.index_id LIMIT 1 "
                "FOR SHARE OF q,ri,i,sel,rights"
            ), {"tenant": tenant_id, "request": request_id, "order": item_order, "source": source_id,
                "revision": source_revision, "source_sha": source_sha256,
                "embedding_version": embedding_version, "rights_shas": list(rights_shas),
                "span_transform_version": SPAN_TO_INDEX_TRANSFORM_VERSION}).mappings().one_or_none()
            if current_index is None:
                return None
            rights_sha = current_index["rights_manifest_sha256"]
            if slot_id != MUSIC_PREFERENCE_SLOT:
                return _identified_evidence_search_result(
                    tenant_id=tenant_id,
                    source_id=source_id, source_revision=source_revision, source_sha256=source_sha256,
                    import_id=current_index["import_id"], selection_generation=current_index["generation"],
                    embedding_version=embedding_version, rights_sha=rights_sha, slot_id=slot_id,
                    start_utc=start_utc, end_utc=end_utc, decision="abstain", claim=None,
                    evidence=(), unknown_time_evidence=(), reason="unsupported",
                    expected_result_id=expected_result_id,
                    span_transform_version=current_index["span_transform_version"],
                )
            rows = connection.execute(text(
                "SELECT ref.observation_id,ref.evidence_id,ref.source_message_locator,"
                "o.source_id,o.source_revision,o.source_message_id,o.content_part_id,o.source_role,o.observation_type,"
                "o.observation_version,o.hlm_catalog_version,o.hlm_resolver_version,o.hlm_decision,o.hlm_concept_id,"
                "o.hlm_reason_code,o.attributed_speaker,o.user_adopted,"
                "o.evidence_start,o.evidence_end,o.evidence_sha256_utf8,o.source_time_state,o.source_time_utc,"
                "m.slot_id,m.map_version,m.crosswalk_version,m.reason AS membership_reason,m.weight,"
                "x.import_id AS indexed_import_id,x.request_id AS indexed_request_id,"
                "x.item_order AS indexed_item_order,x.evidence_id AS indexed_evidence_id,"
                "x.source_message_id AS indexed_message_id,x.source_sha256 AS indexed_source_sha256,"
                "x.source_locator AS indexed_source_locator,ri.source_locator AS request_source_locator,"
                "x.rights_manifest_sha256,x.embedding_version,x.span_transform_version,x.selection_generation,"
                "e.source_message_id AS evidence_message_id,e.source_role AS evidence_role,"
                "e.content_part_id AS evidence_part_id,e.start_offset,e.end_offset,e.exact_text,e.text_sha256,"
                "msg.role AS message_role,msg.locator AS message_locator,"
                "msg.source_time_state AS message_time_state,msg.source_time_utc AS message_time_utc,"
                "part.part_type,part.text_content "
                "FROM eidos_import_requests q "
                "JOIN eidos_import_request_items ri ON ri.tenant_id=q.tenant_id AND ri.request_id=q.request_id "
                "JOIN eidos_imports i ON i.tenant_id=ri.tenant_id AND i.import_id=ri.import_id "
                "JOIN eidos_active_import_selections sel ON sel.tenant_id=q.tenant_id "
                "JOIN eidos_active_import_selection_refs selected ON selected.tenant_id=ri.tenant_id "
                "AND selected.request_id=ri.request_id AND selected.item_order=ri.item_order AND selected.import_id=i.import_id "
                "JOIN eidos_native_span_index x ON x.tenant_id=i.tenant_id AND x.request_id=ri.request_id "
                "AND x.item_order=ri.item_order AND x.import_id=i.import_id "
                "JOIN eidos_native_span_rights rights ON rights.tenant_id=x.tenant_id "
                "AND rights.source_sha256=x.source_sha256 AND rights.rights_manifest_sha256=x.rights_manifest_sha256 "
                "AND rights.state='active' "
                "JOIN eidos_pdm_import_observation_refs ref ON ref.tenant_id=i.tenant_id "
                "AND ref.import_id=i.import_id AND ref.evidence_id=x.evidence_id "
                "JOIN eidos_pdm_observations o ON o.tenant_id=ref.tenant_id AND o.observation_row_id=ref.observation_row_id "
                "JOIN eidos_pdm_memberships m ON m.tenant_id=ref.tenant_id AND m.observation_row_id=ref.observation_row_id "
                "JOIN eidos_evidence_spans e ON e.tenant_id=x.tenant_id AND e.import_id=x.import_id "
                "AND e.evidence_id=x.evidence_id AND e.source_message_id=x.source_message_id "
                "JOIN eidos_messages msg ON msg.tenant_id=e.tenant_id AND msg.import_id=e.import_id "
                "AND msg.source_message_id=e.source_message_id "
                "JOIN eidos_content_parts part ON part.tenant_id=e.tenant_id AND part.import_id=e.import_id "
                "AND part.source_message_id=e.source_message_id AND part.content_part_id=e.content_part_id "
                "WHERE q.tenant_id=:tenant AND q.request_id=:request AND ri.item_order=:order "
                "AND q.status IN ('completed','completed_with_errors') AND i.status='accepted' "
                "AND ri.source_id=:source AND i.source_id=:source AND o.source_id=:source "
                "AND ri.source_revision=:revision AND i.source_revision=:revision AND o.source_revision=:revision "
                "AND ri.source_sha256=:source_sha AND i.source_sha256=:source_sha "
                "AND ri.identity_sha256=i.identity_sha256 "
                "AND sel.generation=x.selection_generation AND x.embedding_version=:embedding_version "
                "AND x.span_transform_version=:span_transform_version "
                "AND x.rights_manifest_sha256=:rights_sha AND x.source_sha256=:source_sha "
                "AND x.source_locator=ri.source_locator AND e.source_role='user' AND msg.role='user' "
                "AND part.part_type='text' AND m.slot_id=:slot AND m.map_version=:map_version "
                "AND m.crosswalk_version=:crosswalk_version AND m.weight>0 "
                "AND o.observation_type='direct_user' AND o.observation_version=:observation_version "
                "AND o.hlm_catalog_version=:catalog_version AND o.hlm_resolver_version=:resolver_version "
                "AND o.hlm_decision='mapped' AND o.hlm_concept_id='hlm:concept:preference:music' "
                "AND o.hlm_reason_code='direct_support' AND o.source_role='user' "
                "AND (o.attributed_speaker IS NULL OR o.user_adopted=true) "
                "AND o.source_message_id=e.source_message_id AND o.content_part_id=e.content_part_id "
                "AND o.evidence_start=e.start_offset AND o.evidence_end=e.end_offset "
                "AND o.evidence_sha256_utf8=e.text_sha256 "
                "AND e.start_offset>=0 AND e.end_offset>e.start_offset "
                "AND e.end_offset<=char_length(part.text_content) "
                "AND substring(part.text_content FROM e.start_offset+1 FOR e.end_offset-e.start_offset)=e.exact_text "
                "FOR SHARE OF q,ri,i,sel,rights"
            ), {"tenant": tenant_id, "request": request_id, "order": item_order, "source": source_id,
                "revision": source_revision, "source_sha": source_sha256, "embedding_version": embedding_version,
                "span_transform_version": current_index["span_transform_version"],
                "rights_sha": rights_sha, "slot": slot_id, "map_version": MAP_VERSION,
                "crosswalk_version": CROSSWALK_VERSION, "observation_version": OBSERVATION_RULE_VERSION,
                "catalog_version": CATALOG_VERSION, "resolver_version": RESOLVER_VERSION}).mappings().all()

            supported: list[dict[str, Any]] = []
            unknown: list[dict[str, Any]] = []
            for row in rows:
                if (
                    row["indexed_import_id"] is None or row["indexed_request_id"] != request_id
                    or row["indexed_item_order"] != item_order
                    or row["indexed_evidence_id"] != row["evidence_id"]
                    or row["indexed_message_id"] != row["source_message_id"]
                    or row["indexed_source_sha256"] != source_sha256
                    or row["indexed_source_locator"] != row["request_source_locator"]
                    or row["rights_manifest_sha256"] != rights_sha
                    or row["source_message_locator"] != row["message_locator"]
                    or row["source_message_id"] != row["evidence_message_id"]
                    or row["content_part_id"] != row["evidence_part_id"]
                    or row["evidence_start"] != row["start_offset"] or row["evidence_end"] != row["end_offset"]
                    or row["evidence_sha256_utf8"] != row["text_sha256"] or row["message_role"] != "user"
                    or row["evidence_role"] != "user" or row["part_type"] != "text"
                    or not isinstance(row["text_content"], str) or not isinstance(row["exact_text"], str)
                    or isinstance(row["start_offset"], bool) or not isinstance(row["start_offset"], int)
                    or isinstance(row["end_offset"], bool) or not isinstance(row["end_offset"], int)
                    or row["start_offset"] < 0 or row["end_offset"] <= row["start_offset"]
                    or row["end_offset"] > len(row["text_content"])
                    or row["text_content"][row["start_offset"]:row["end_offset"]] != row["exact_text"]
                    or sha256(row["exact_text"].encode("utf-8")).hexdigest() != row["text_sha256"]
                    or row["source_time_state"] != row["message_time_state"]
                    or row["source_time_utc"] != row["message_time_utc"]
                    or (row["attributed_speaker"] is not None and not row["user_adopted"])
                ):
                    raise ValueError("stored indexed music evidence lineage is inconsistent")
                evidence = {
                    "evidence_id": row["evidence_id"], "observation_id": row["observation_id"],
                    "import_id": str(row["indexed_import_id"]), "request_id": row["indexed_request_id"],
                    "item_order": row["indexed_item_order"],
                    "source_id": row["source_id"], "source_revision": row["source_revision"],
                    "source_message_id": row["source_message_id"], "source_role": "user",
                    "content_part_id": row["content_part_id"], "start_offset": row["start_offset"],
                    "end_offset": row["end_offset"], "text_sha256": row["text_sha256"],
                    "exact_text": row["exact_text"], "source_time_state": row["source_time_state"],
                    "source_time_utc": row["source_time_utc"],
                    "span_transform_version": row["span_transform_version"],
                }
                if row["source_time_state"] == "unknown":
                    unknown.append(evidence)
                elif row["source_time_state"] == "known" and (
                    start_utc is None or (row["source_time_utc"] >= start_utc and row["source_time_utc"] < end_utc)
                ):
                    supported.append(evidence)
            if supported or (start_utc is None and unknown):
                return _identified_evidence_search_result(
                    tenant_id=tenant_id,
                    source_id=source_id, source_revision=source_revision, source_sha256=source_sha256,
                    import_id=current_index["import_id"], selection_generation=current_index["generation"],
                    embedding_version=embedding_version, rights_sha=rights_sha, slot_id=slot_id,
                    start_utc=start_utc, end_utc=end_utc, decision="supported",
                    claim="사용자는 음악을 좋아한다고 말했습니다.", evidence=tuple(supported),
                    unknown_time_evidence=tuple(unknown), reason=None,
                    expected_result_id=expected_result_id,
                    span_transform_version=current_index["span_transform_version"],
                )
            reason = "unknown_time_only" if unknown else "insufficient"
            return _identified_evidence_search_result(
                tenant_id=tenant_id,
                source_id=source_id, source_revision=source_revision, source_sha256=source_sha256,
                import_id=current_index["import_id"], selection_generation=current_index["generation"],
                embedding_version=embedding_version, rights_sha=rights_sha, slot_id=slot_id,
                start_utc=start_utc, end_utc=end_utc, decision="abstain", claim=None,
                evidence=(), unknown_time_evidence=tuple(unknown), reason=reason,
                expected_result_id=expected_result_id,
                span_transform_version=current_index["span_transform_version"],
            )

    def persist_pdm_projection(
        self,
        tenant_id: str,
        import_id: UUID,
        projection: CrosswalkProjection,
        *,
        map_version: str,
        crosswalk_version: str,
    ) -> PdmPersistenceResult:
        """Persist validated PDM projections without copying source text."""
        tenant_id = _required_tenant(tenant_id)
        if not isinstance(projection, CrosswalkProjection):
            raise TypeError("projection must be a CrosswalkProjection")
        if not isinstance(map_version, str) or not map_version.strip():
            raise ValueError("map_version must be a non-empty string")
        if not isinstance(crosswalk_version, str) or not crosswalk_version.strip():
            raise ValueError("crosswalk_version must be a non-empty string")
        observations = projection.observations
        memberships = projection.memberships
        unassigned = projection.unassigned
        if len({item.observation_id for item in observations}) != len(observations):
            raise ValueError("projection observation IDs must be unique")
        if len({item.evidence_id for item in observations}) != len(observations):
            raise ValueError("projection evidence IDs must be unique per import")
        if any(item.map_version != map_version or item.crosswalk_version != crosswalk_version for item in memberships):
            raise ValueError("membership versions must match the projection versions")
        validate_memberships(memberships, unassigned=unassigned)

        with self._engine.begin() as connection:
            _set_tenant(connection, tenant_id)
            identity = connection.execute(text(
                "SELECT source_id,source_revision FROM eidos_imports WHERE tenant_id=:tenant AND import_id=:id"
            ), {"tenant": tenant_id, "id": import_id}).mappings().first()
            if identity is None:
                raise ValueError("projection import is missing or has been deleted")
            _lock_identities(connection, [(tenant_id, identity["source_id"], identity["source_revision"])])
            imported = connection.execute(text(
                "SELECT source_kind,source_id,source_revision,conversation_id,status FROM eidos_imports "
                "WHERE tenant_id=:tenant AND import_id=:id FOR SHARE"
            ), {"tenant": tenant_id, "id": import_id}).mappings().first()
            if imported is None or imported["status"] != "accepted":
                raise ValueError("PDM projections require an active accepted import")

            evidence_rows = connection.execute(text(
                "SELECT e.evidence_id,e.source_message_id,e.source_role,e.content_part_id,e.start_offset,e.end_offset,e.text_sha256,"
                "m.locator,m.source_time_original,m.source_time_zone,m.source_time_utc,m.source_time_state "
                "FROM eidos_evidence_spans e JOIN eidos_messages m USING(tenant_id,import_id,source_message_id) "
                "WHERE e.tenant_id=:tenant AND e.import_id=:id"
            ), {"tenant": tenant_id, "id": import_id}).mappings().all()
            evidence_by_id = {row["evidence_id"]: row for row in evidence_rows}
            row_ids: dict[str, UUID] = {}
            replayed = True

            for observation in observations:
                evidence = evidence_by_id.get(observation.evidence_id)
                if evidence is None:
                    raise ValueError(f"observation evidence is not in the import: {observation.evidence_id}")
                if (
                    observation.source_id != imported["source_id"]
                    or observation.source_revision != imported["source_revision"]
                    or observation.source_message_id != evidence["source_message_id"]
                    or observation.source_message_locator != evidence["locator"]
                    or observation.source_role != evidence["source_role"]
                    or observation.content_part_id != evidence["content_part_id"]
                    or observation.evidence_start != evidence["start_offset"]
                    or observation.evidence_end != evidence["end_offset"]
                    or observation.evidence_sha256_utf8 != evidence["text_sha256"]
                    or observation.source_time_original != evidence["source_time_original"]
                    or observation.source_time_zone != evidence["source_time_zone"]
                    or observation.source_time_state != evidence["source_time_state"]
                    or _parse_utc(observation.source_time_utc) != evidence["source_time_utc"]
                ):
                    raise ValueError(f"observation lineage does not match import evidence: {observation.observation_id}")
                if observation.observation_type == "quoted_context" or (
                    observation.attributed_speaker is not None and not observation.user_adopted
                ):
                    if any(item.observation_id == observation.observation_id for item in memberships):
                        raise ValueError("quoted context cannot become active PDM membership")

                hlm = observation.hlm_resolution
                scope_import_id = None
                identity_complete = all((
                    imported["source_kind"], imported["source_id"], imported["source_revision"],
                    imported["conversation_id"], observation.source_message_id,
                ))
                if not identity_complete:
                    scope_import_id = import_id
                values = {
                    "tenant": tenant_id,
                    "row_id": uuid4(),
                    "scope_import_id": scope_import_id,
                    "namespace": imported["source_kind"] or None,
                    "source_id": imported["source_id"] or None,
                    "revision": imported["source_revision"] or None,
                    "conversation": imported["conversation_id"] or None,
                    "observation_version": observation.observation_version,
                    "observation_type": observation.observation_type,
                    "meaning_unit_id": hlm.concept_id if hlm else None,
                    "message_id": observation.source_message_id,
                    "part_id": observation.content_part_id,
                    "role": observation.source_role,
                    "start": observation.evidence_start,
                    "end": observation.evidence_end,
                    "digest": observation.evidence_sha256_utf8,
                    "time_original": observation.source_time_original,
                    "time_zone": observation.source_time_zone,
                    "time_utc": _parse_utc(observation.source_time_utc),
                    "time_state": observation.source_time_state,
                    "catalog_version": hlm.catalog_version if hlm else None,
                    "resolver_version": hlm.resolver_version if hlm else None,
                    "decision": hlm.decision if hlm else None,
                    "concept_id": hlm.concept_id if hlm else None,
                    "candidate_ids": list(hlm.candidate_ids) if hlm else None,
                    "reason_code": hlm.reason_code if hlm else None,
                    "attributed_speaker": observation.attributed_speaker,
                    "user_adopted": observation.user_adopted,
                    "adoption_context": observation.adoption_context,
                }
                inserted = connection.execute(text(
                    "INSERT INTO eidos_pdm_observations (tenant_id,observation_row_id,identity_import_id,source_namespace,source_id,"
                    "source_revision,conversation_id,observation_version,observation_type,meaning_unit_id,"
                    "source_message_id,content_part_id,source_role,evidence_start,evidence_end,evidence_sha256_utf8,"
                    "source_time_original,source_time_zone,source_time_utc,source_time_state,hlm_catalog_version,"
                    "hlm_resolver_version,hlm_decision,hlm_concept_id,hlm_candidate_ids,hlm_reason_code,attributed_speaker,user_adopted,adoption_context) "
                    "VALUES (:tenant,:row_id,:scope_import_id,:namespace,:source_id,:revision,:conversation,:observation_version,"
                    ":observation_type,:meaning_unit_id,:message_id,:part_id,:role,:start,:end,:digest,"
                    ":time_original,:time_zone,:time_utc,:time_state,:catalog_version,:resolver_version,:decision,:concept_id,"
                    ":candidate_ids,:reason_code,:attributed_speaker,:user_adopted,:adoption_context) "
                    "ON CONFLICT DO NOTHING RETURNING observation_row_id"
                ).bindparams(bindparam("candidate_ids", type_=JSON)), values).scalar_one_or_none()
                if inserted is not None:
                    row_id = inserted
                    replayed = False
                else:
                    existing = connection.execute(text(
                        "SELECT * FROM eidos_pdm_observations WHERE tenant_id=:tenant "
                        "AND identity_import_id IS NOT DISTINCT FROM :scope_import_id "
                        "AND source_namespace IS NOT DISTINCT FROM :namespace AND source_id IS NOT DISTINCT FROM :source_id "
                        "AND source_revision IS NOT DISTINCT FROM :revision AND conversation_id IS NOT DISTINCT FROM :conversation "
                        "AND source_message_id=:message_id AND content_part_id=:part_id AND evidence_start=:start AND evidence_end=:end "
                        "AND evidence_sha256_utf8=:digest AND observation_type=:observation_type "
                        "AND meaning_unit_id IS NOT DISTINCT FROM :meaning_unit_id AND observation_version=:observation_version"
                    ), values).mappings().one_or_none()
                    if existing is None or not _pdm_observation_matches(existing, values):
                        raise ValueError(f"conflicting PDM observation for verified source evidence: {observation.observation_id}")
                    row_id = existing["observation_row_id"]
                row_ids[observation.observation_id] = row_id

                ref = connection.execute(text(
                    "INSERT INTO eidos_pdm_import_observation_refs "
                    "(tenant_id,import_id,observation_id,observation_row_id,evidence_id,source_message_locator,hlm_resolution_id) "
                    "VALUES (:tenant,:import_id,:observation_id,:row_id,:evidence_id,:message_locator,:resolution_id) ON CONFLICT DO NOTHING "
                    "RETURNING observation_row_id"
                ), {"tenant": tenant_id, "import_id": import_id, "observation_id": observation.observation_id,
                    "row_id": row_id, "evidence_id": observation.evidence_id,
                    "message_locator": observation.source_message_locator,
                    "resolution_id": observation.hlm_resolution.resolution_id if observation.hlm_resolution else None}).scalar_one_or_none()
                if ref is None:
                    existing_ref = connection.execute(text(
                        "SELECT observation_row_id,evidence_id,source_message_locator,hlm_resolution_id FROM eidos_pdm_import_observation_refs "
                        "WHERE tenant_id=:tenant AND import_id=:import_id AND observation_id=:observation_id"
                    ), {"tenant": tenant_id, "import_id": import_id, "observation_id": observation.observation_id}).mappings().one_or_none()
                    if (existing_ref is None or existing_ref["observation_row_id"] != row_id
                        or existing_ref["evidence_id"] != observation.evidence_id
                        or existing_ref["source_message_locator"] != observation.source_message_locator
                        or existing_ref["hlm_resolution_id"] != (observation.hlm_resolution.resolution_id if observation.hlm_resolution else None)):
                        raise ValueError("per-import observation alias conflicts with stored evidence")
                else:
                    replayed = False

            for membership in memberships:
                if membership.observation_id not in row_ids:
                    raise ValueError("membership references an observation outside this projection")
                inserted = connection.execute(text(
                    "INSERT INTO eidos_pdm_memberships (tenant_id,observation_row_id,slot_id,map_version,crosswalk_version,reason,weight) "
                    "VALUES (:tenant,:row_id,:slot,:map,:crosswalk,:reason,:weight) ON CONFLICT DO NOTHING RETURNING observation_row_id"
                ), {"tenant": tenant_id, "row_id": row_ids[membership.observation_id], "slot": membership.slot_id,
                    "map": membership.map_version, "crosswalk": membership.crosswalk_version,
                    "reason": membership.reason, "weight": float(membership.weight)}).scalar_one_or_none()
                if inserted is None:
                    stored = connection.execute(text(
                        "SELECT reason,weight FROM eidos_pdm_memberships WHERE tenant_id=:tenant AND observation_row_id=:row_id "
                        "AND slot_id=:slot AND map_version=:map AND crosswalk_version=:crosswalk"
                    ), {"tenant": tenant_id, "row_id": row_ids[membership.observation_id], "slot": membership.slot_id,
                        "map": membership.map_version, "crosswalk": membership.crosswalk_version}).mappings().one_or_none()
                    if stored is None or stored["reason"] != membership.reason or stored["weight"] != float(membership.weight):
                        raise ValueError("membership replay conflicts with stored projection")
                else:
                    replayed = False

            for item in unassigned:
                if item.observation_id not in row_ids:
                    raise ValueError("unassigned item references an observation outside this projection")
                inserted = connection.execute(text(
                    "INSERT INTO eidos_pdm_unassigned (tenant_id,observation_row_id,map_version,crosswalk_version,reason) "
                    "VALUES (:tenant,:row_id,:map,:crosswalk,:reason) ON CONFLICT DO NOTHING RETURNING observation_row_id"
                ), {"tenant": tenant_id, "row_id": row_ids[item.observation_id], "map": map_version,
                    "crosswalk": crosswalk_version, "reason": item.reason}).scalar_one_or_none()
                if inserted is None:
                    stored_reason = connection.execute(text(
                        "SELECT reason FROM eidos_pdm_unassigned WHERE tenant_id=:tenant AND observation_row_id=:row_id "
                        "AND map_version=:map AND crosswalk_version=:crosswalk"
                    ), {"tenant": tenant_id, "row_id": row_ids[item.observation_id], "map": map_version,
                        "crosswalk": crosswalk_version}).scalar_one_or_none()
                    if stored_reason != item.reason:
                        raise ValueError("unassigned replay conflicts with stored projection")
                else:
                    replayed = False
            return PdmPersistenceResult(len(observations), len(memberships), len(unassigned), replayed)

    def get_pdm_projection(
        self,
        tenant_id: str,
        import_id: UUID,
        *,
        map_version: str = MAP_VERSION,
        crosswalk_version: str = CROSSWALK_VERSION,
    ) -> CrosswalkProjection | None:
        """Read one versioned projection and per-import aliases without source text."""
        tenant_id = _required_tenant(tenant_id)
        if not map_version or not crosswalk_version:
            raise ValueError("projection versions must be non-empty")
        with self._engine.begin() as connection:
            _set_tenant(connection, tenant_id)
            identity = connection.execute(text(
                "SELECT source_id,source_revision FROM eidos_imports WHERE tenant_id=:tenant AND import_id=:id"
            ), {"tenant": tenant_id, "id": import_id}).mappings().first()
            if identity is None:
                return None
            _lock_identities(connection, [(tenant_id, identity["source_id"], identity["source_revision"])])
            active = connection.execute(text(
                "SELECT 1 FROM eidos_imports WHERE tenant_id=:tenant AND import_id=:id AND status='accepted'"
            ), {"tenant": tenant_id, "id": import_id}).first()
            if active is None:
                return None
            refs = connection.execute(text(
                "SELECT r.observation_id AS alias_id,r.evidence_id,r.source_message_locator,r.hlm_resolution_id,o.* "
                "FROM eidos_pdm_import_observation_refs r JOIN eidos_pdm_observations o USING(tenant_id,observation_row_id) "
                "WHERE r.tenant_id=:tenant AND r.import_id=:import_id ORDER BY r.observation_id"
            ), {"tenant": tenant_id, "import_id": import_id}).mappings().all()
            observations: list[Observation] = []
            memberships: list[Membership] = []
            unassigned: list[Unassigned] = []
            for row in refs:
                hlm = None
                if row["hlm_resolution_id"] is not None:
                    hlm = HLMResolution(
                        resolution_id=row["hlm_resolution_id"], evidence_id=row["evidence_id"],
                        catalog_version=row["hlm_catalog_version"], resolver_version=row["hlm_resolver_version"],
                        decision=row["hlm_decision"], concept_id=row["hlm_concept_id"],
                        candidate_ids=tuple(row["hlm_candidate_ids"]), reason_code=row["hlm_reason_code"], confidence=None,
                    )
                observation = Observation(
                    observation_id=row["alias_id"], observation_version=row["observation_version"],
                    observation_type=row["observation_type"], evidence_id=row["evidence_id"],
                    source_id=row["source_id"], source_revision=row["source_revision"],
                    source_message_id=row["source_message_id"], source_message_locator=row["source_message_locator"],
                    content_part_id=row["content_part_id"], source_role=row["source_role"],
                    evidence_start=row["evidence_start"], evidence_end=row["evidence_end"],
                    evidence_sha256_utf8=row["evidence_sha256_utf8"], source_time_original=row["source_time_original"],
                    source_time_zone=row["source_time_zone"],
                    source_time_utc=row["source_time_utc"].isoformat().replace("+00:00", "Z") if row["source_time_utc"] else None,
                    source_time_state=row["source_time_state"], hlm_resolution=hlm,
                    attributed_speaker=row["attributed_speaker"], user_adopted=row["user_adopted"],
                    adoption_context=row["adoption_context"],
                )
                observations.append(observation)
                memberships.extend(Membership(
                    observation_id=observation.observation_id, slot_id=item["slot_id"], map_version=item["map_version"],
                    crosswalk_version=item["crosswalk_version"], reason=item["reason"], weight=item["weight"],
                ) for item in connection.execute(text(
                    "SELECT slot_id,map_version,crosswalk_version,reason,weight FROM eidos_pdm_memberships "
                    "WHERE tenant_id=:tenant AND observation_row_id=:row_id "
                    "AND map_version=:map AND crosswalk_version=:crosswalk ORDER BY slot_id"
                ), {"tenant": tenant_id, "row_id": row["observation_row_id"],
                    "map": map_version, "crosswalk": crosswalk_version}).mappings().all())
                unassigned.extend(Unassigned(observation_id=observation.observation_id, reason=item["reason"])
                    for item in connection.execute(text(
                        "SELECT reason FROM eidos_pdm_unassigned WHERE tenant_id=:tenant AND observation_row_id=:row_id "
                        "AND map_version=:map AND crosswalk_version=:crosswalk"
                    ), {"tenant": tenant_id, "row_id": row["observation_row_id"],
                        "map": map_version, "crosswalk": crosswalk_version}).mappings().all())
            return CrosswalkProjection(tuple(observations), tuple(memberships), tuple(unassigned))

    def persist_moonphase_snapshot(
        self, tenant_id: str, snapshot: Snapshot, request_items: Sequence[tuple[str, int]]
    ) -> SnapshotPersistenceResult:
        tenant_id = _required_tenant(tenant_id)
        if not isinstance(snapshot, Snapshot):
            raise TypeError("snapshot must be a Snapshot")
        aliases = tuple(sorted(set(request_items)))
        if not aliases or len(aliases) != len(request_items):
            raise ValueError("selection requires distinct request items")
        if any(not isinstance(request_id, str) or not request_id or isinstance(order, bool)
               or not isinstance(order, int) or order < 0 for request_id, order in aliases):
            raise ValueError("invalid request item selection")
        content = _snapshot_content(snapshot)
        content_hash = _snapshot_sha256(content)
        with self._engine.begin() as connection:
            _set_tenant(connection, tenant_id)
            identities = connection.execute(text(
                "SELECT source_id,source_revision FROM eidos_import_request_items "
                "WHERE tenant_id=:tenant AND request_id=ANY(:requests)"
            ), {"tenant": tenant_id, "requests": sorted({r for r, _ in aliases})}).mappings().all()
            _lock_identities(connection, [(tenant_id, r["source_id"], r["source_revision"]) for r in identities])
            selected: list[tuple[str, int, UUID]] = []
            for request_id, order in aliases:
                row = connection.execute(text(
                    "SELECT import_id FROM eidos_import_request_items "
                    "WHERE tenant_id=:tenant AND request_id=:request AND item_order=:order"
                ), {"tenant": tenant_id, "request": request_id, "order": order}).mappings().one_or_none()
                if row is None or row["import_id"] is None:
                    raise ValueError("snapshot selections require completed accepted imports")
                selected.append((request_id, order, row["import_id"]))
            if not _lock_active_snapshot_aliases(connection, tenant_id, selected):
                raise ValueError("snapshot selections require completed accepted imports")
            active_selection = connection.execute(text(
                "SELECT generation FROM eidos_active_import_selections WHERE tenant_id=:tenant FOR SHARE"
            ), {"tenant": tenant_id}).mappings().one_or_none()
            active_selection_generation = active_selection["generation"] if active_selection else None
            if active_selection is not None:
                active_aliases = tuple((row["request_id"], row["item_order"], row["import_id"])
                                       for row in connection.execute(text(
                                           "SELECT request_id,item_order,import_id FROM eidos_active_import_selection_refs "
                                           "WHERE tenant_id=:tenant ORDER BY request_id,item_order FOR SHARE"
                                       ), {"tenant": tenant_id}).mappings())
                if tuple(selected) != active_aliases:
                    raise ValueError("snapshot aliases must match the current active import selection")
            selection_payload: Any = [[r, o, str(i)] for r, o, i in selected]
            if active_selection_generation is not None:
                selection_payload = {"generation": active_selection_generation, "aliases": selection_payload}
            selection_hash = _snapshot_sha256(selection_payload)
            stored_id = "moonphase-stored:sha256:" + _snapshot_sha256({
                "content_snapshot_id": snapshot.snapshot_id, "content_sha256": content_hash,
                "selection_sha256": selection_hash,
            })
            import_ids = sorted({item[2] for item in selected}, key=str)
            observations = connection.execute(text(
                "SELECT import_id,observation_id FROM eidos_pdm_import_observation_refs "
                "WHERE tenant_id=:tenant AND import_id=ANY(:imports) ORDER BY import_id,observation_id"
            ), {"tenant": tenant_id, "imports": import_ids}).mappings().all()
            observation_imports: dict[str, UUID] = {}
            for row in observations:
                observation_imports.setdefault(row["observation_id"], row["import_id"])
            referenced_ids = {oid for cell in snapshot.cell_states for oid in cell.observation_ids}
            referenced_ids.update(item.observation_id for item in snapshot.unassigned)
            if not referenced_ids <= observation_imports.keys():
                raise ValueError("snapshot observation lineage is outside selected imports")
            existing = connection.execute(text(
                "SELECT content_sha256,selection_sha256 FROM eidos_moonphase_snapshots "
                "WHERE tenant_id=:tenant AND stored_snapshot_id=:id FOR UPDATE"
            ), {"tenant": tenant_id, "id": stored_id}).mappings().one_or_none()
            if existing is not None:
                if existing["content_sha256"] != content_hash or existing["selection_sha256"] != selection_hash:
                    raise ValueError("stored snapshot identity conflict")
                return SnapshotPersistenceResult(stored_id, True)
            connection.execute(text(
                "INSERT INTO eidos_moonphase_snapshots (tenant_id,stored_snapshot_id,content_snapshot_id,content_sha256,selection_sha256,"
                "selection_version,map_version,crosswalk_version,formula_version,geometry_version,start_utc,end_utc,timezone_name,"
                "observation_rule_versions,unknown_time_observation_count,active_selection_generation) "
                "VALUES (:tenant,:id,:content_id,:content_hash,:selection_hash,:selection_version,:map_version,:crosswalk_version,"
                ":formula_version,:geometry_version,:start,:end,:zone,:rules,:unknown,:active_generation)"
            ).bindparams(bindparam("rules", type_=JSON)), {
                "tenant": tenant_id, "id": stored_id, "content_id": snapshot.snapshot_id,
                "content_hash": content_hash, "selection_hash": selection_hash,
                "selection_version": snapshot.selection_version, "map_version": snapshot.map_version,
                "crosswalk_version": snapshot.crosswalk_version, "formula_version": snapshot.formula_version,
                "geometry_version": snapshot.geometry_version, "start": snapshot.start_utc,
                "end": snapshot.end_utc, "zone": snapshot.timezone_name,
                "rules": list(snapshot.observation_rule_versions), "unknown": snapshot.unknown_time_observation_count,
                "active_generation": active_selection_generation,
            })
            for request_id, order, import_id in selected:
                connection.execute(text(
                    "INSERT INTO eidos_moonphase_selection_refs (tenant_id,stored_snapshot_id,request_id,item_order,import_id) "
                    "VALUES (:tenant,:id,:request,:order,:import_id)"
                ), {"tenant": tenant_id, "id": stored_id, "request": request_id, "order": order, "import_id": import_id})
            for cell in snapshot.cell_states:
                connection.execute(text(
                    "INSERT INTO eidos_moonphase_cells (tenant_id,stored_snapshot_id,slot_id,coordinate_x,coordinate_y,coordinate_z,"
                    "frequency,brightness,observation_count) VALUES (:tenant,:id,:slot,:x,:y,:z,:frequency,:brightness,:count)"
                ), {"tenant": tenant_id, "id": stored_id, "slot": cell.slot_id,
                    "x": cell.coordinates[0], "y": cell.coordinates[1], "z": cell.coordinates[2],
                    "frequency": cell.frequency, "brightness": cell.brightness, "count": cell.observation_count})
                for observation_id in cell.observation_ids:
                    connection.execute(text(
                        "INSERT INTO eidos_moonphase_cell_observations "
                        "(tenant_id,stored_snapshot_id,slot_id,import_id,observation_id) "
                        "VALUES (:tenant,:id,:slot,:import_id,:observation_id)"
                    ), {"tenant": tenant_id, "id": stored_id, "slot": cell.slot_id,
                        "import_id": observation_imports[observation_id], "observation_id": observation_id})
            for item in snapshot.unassigned:
                connection.execute(text(
                    "INSERT INTO eidos_moonphase_unassigned (tenant_id,stored_snapshot_id,import_id,observation_id,reason) "
                    "VALUES (:tenant,:id,:import_id,:observation_id,:reason)"
                ), {"tenant": tenant_id, "id": stored_id, "import_id": observation_imports[item.observation_id],
                    "observation_id": item.observation_id, "reason": item.reason})
            return SnapshotPersistenceResult(stored_id, False)

    def get_moonphase_snapshot(
        self, tenant_id: str, stored_snapshot_id: str, request_id: str, item_order: int
    ) -> Snapshot | None:
        tenant_id = _required_tenant(tenant_id)
        with self._engine.begin() as connection:
            _set_tenant(connection, tenant_id)
            refs = connection.execute(text(
                "SELECT request_id,item_order,import_id FROM eidos_moonphase_selection_refs "
                "WHERE tenant_id=:tenant AND stored_snapshot_id=:id ORDER BY request_id,item_order"
            ), {"tenant": tenant_id, "id": stored_snapshot_id}).mappings().all()
            if not refs or (request_id, item_order) not in {(r["request_id"], r["item_order"]) for r in refs}:
                return None
            identities = connection.execute(text(
                "SELECT source_id,source_revision FROM eidos_import_request_items "
                "WHERE tenant_id=:tenant AND request_id=ANY(:requests)"
            ), {"tenant": tenant_id, "requests": sorted({r["request_id"] for r in refs})}).mappings().all()
            _lock_identities(connection, [(tenant_id, r["source_id"], r["source_revision"]) for r in identities])
            if not _lock_active_snapshot_aliases(connection, tenant_id, [
                (ref["request_id"], ref["item_order"], ref["import_id"]) for ref in refs
            ]):
                return None
            row = connection.execute(text(
                "SELECT * FROM eidos_moonphase_snapshots WHERE tenant_id=:tenant AND stored_snapshot_id=:id FOR SHARE"
            ), {"tenant": tenant_id, "id": stored_snapshot_id}).mappings().one_or_none()
            if (row is None or not _snapshot_selection_is_current(connection, tenant_id, row, refs)
                    or not _snapshot_native_rights_are_current(connection, tenant_id, stored_snapshot_id)):
                return None
            cell_rows = connection.execute(text(
                "SELECT * FROM eidos_moonphase_cells WHERE tenant_id=:tenant AND stored_snapshot_id=:id ORDER BY slot_id"
            ), {"tenant": tenant_id, "id": stored_snapshot_id}).mappings().all()
            observation_rows = connection.execute(text(
                "SELECT slot_id, observation_id FROM eidos_moonphase_cell_observations "
                "WHERE tenant_id=:tenant AND stored_snapshot_id=:id ORDER BY slot_id, observation_id"
            ), {"tenant": tenant_id, "id": stored_snapshot_id}).mappings().all()
            observations_by_slot: dict[str, list[str]] = {}
            for observation in observation_rows:
                observations_by_slot.setdefault(observation["slot_id"], []).append(observation["observation_id"])
            evidence_by_slot: dict[str, list[str]] = {}
            if row["geometry_version"] == APPROVED_GEOMETRY_VERSION:
                evidence_rows = connection.execute(text(
                    "SELECT cell_ref.slot_id,alias.evidence_id "
                    "FROM eidos_moonphase_cell_observations cell_ref "
                    "JOIN eidos_pdm_import_observation_refs alias ON alias.tenant_id=cell_ref.tenant_id "
                    "AND alias.import_id=cell_ref.import_id AND alias.observation_id=cell_ref.observation_id "
                    "WHERE cell_ref.tenant_id=:tenant AND cell_ref.stored_snapshot_id=:id "
                    "ORDER BY cell_ref.slot_id,alias.evidence_id"
                ), {"tenant": tenant_id, "id": stored_snapshot_id}).mappings().all()
                for evidence in evidence_rows:
                    evidence_by_slot.setdefault(evidence["slot_id"], []).append(evidence["evidence_id"])
            cells = []
            for cell in cell_rows:
                ids = tuple(observations_by_slot.get(cell["slot_id"], ()))
                cells.append(CellState(
                    slot_id=cell["slot_id"], coordinates=(cell["coordinate_x"], cell["coordinate_y"], cell["coordinate_z"]),
                    frequency=cell["frequency"], brightness=cell["brightness"], observation_count=cell["observation_count"],
                    observation_ids=ids, selection_version=row["selection_version"], snapshot_id=row["content_snapshot_id"],
                    map_version=row["map_version"], crosswalk_version=row["crosswalk_version"],
                    formula_version=row["formula_version"], geometry_version=row["geometry_version"],
                    evidence_ids=tuple(evidence_by_slot.get(cell["slot_id"], ())),
                ))
            items = tuple(Unassigned(observation_id=r["observation_id"], reason=r["reason"])
                          for r in connection.execute(text(
                              "SELECT observation_id,reason FROM eidos_moonphase_unassigned "
                              "WHERE tenant_id=:tenant AND stored_snapshot_id=:id ORDER BY observation_id"
                          ), {"tenant": tenant_id, "id": stored_snapshot_id}).mappings())
            return Snapshot(
                snapshot_id=row["content_snapshot_id"], selection_version=row["selection_version"],
                map_version=row["map_version"], crosswalk_version=row["crosswalk_version"],
                formula_version=row["formula_version"], geometry_version=row["geometry_version"],
                start_utc=row["start_utc"], end_utc=row["end_utc"], timezone_name=row["timezone_name"],
                observation_rule_versions=tuple(row["observation_rule_versions"]), cell_states=tuple(cells),
                unassigned=items, unknown_time_observation_count=row["unknown_time_observation_count"],
            )

    def find_current_moonphase_snapshot_id(
        self,
        tenant_id: str,
        request_id: str,
        item_order: int,
        import_id: str,
        *,
        start_utc: datetime | None = None,
        end_utc: datetime | None = None,
    ) -> str | None:
        """Resolve one current snapshot for an exact selected alias and optional bounds.

        Ambiguous snapshots are unavailable; this method never guesses which
        stored projection is current. The caller must re-read the snapshot
        through ``get_moonphase_snapshot`` for the full active-selection fence.
        """
        tenant_id = _required_tenant(tenant_id)
        request_id = _required_request_id(request_id)
        if isinstance(item_order, bool) or not isinstance(item_order, int) or item_order < 0:
            raise ValueError("item_order must be a non-negative integer")
        if not isinstance(import_id, str) or not import_id.strip():
            raise ValueError("import_id must be a non-empty selected alias")
        if (start_utc is None) != (end_utc is None):
            raise ValueError("snapshot bounds must be provided together")
        if start_utc is not None:
            if (start_utc.tzinfo is None or start_utc.utcoffset() is None
                    or end_utc is None or end_utc.tzinfo is None or end_utc.utcoffset() is None
                    or end_utc <= start_utc):
                raise ValueError("snapshot bounds must be increasing and timezone-aware")
            start_utc = start_utc.astimezone(timezone.utc)
            end_utc = end_utc.astimezone(timezone.utc)

        with self._engine.begin() as connection:
            _set_tenant(connection, tenant_id)
            active = connection.execute(text(
                "SELECT generation FROM eidos_active_import_selections "
                "WHERE tenant_id=:tenant FOR SHARE"
            ), {"tenant": tenant_id}).mappings().one_or_none()
            if active is None:
                return None
            selected = connection.execute(text(
                "SELECT import_id FROM eidos_active_import_selection_refs "
                "WHERE tenant_id=:tenant AND request_id=:request AND item_order=:item_order FOR SHARE"
            ), {"tenant": tenant_id, "request": request_id, "item_order": item_order}).scalar_one_or_none()
            if selected is None or str(selected) != import_id:
                return None
            bounds_sql = ""
            params: dict[str, Any] = {
                "tenant": tenant_id,
                "generation": active["generation"],
                "request": request_id,
                "item_order": item_order,
                "import_id": import_id,
            }
            if start_utc is not None and end_utc is not None:
                bounds_sql = "AND snapshot.start_utc=:start AND snapshot.end_utc=:end"
                params.update({"start": start_utc, "end": end_utc})
            matches = connection.execute(text(
                "SELECT snapshot.stored_snapshot_id FROM eidos_moonphase_snapshots snapshot "
                "JOIN eidos_moonphase_selection_refs ref ON ref.tenant_id=snapshot.tenant_id "
                "AND ref.stored_snapshot_id=snapshot.stored_snapshot_id "
                "WHERE snapshot.tenant_id=:tenant AND snapshot.active_selection_generation=:generation "
                "AND ref.request_id=:request AND ref.item_order=:item_order AND ref.import_id=:import_id "
                f"{bounds_sql} ORDER BY snapshot.stored_snapshot_id LIMIT 2"
            ), params).scalars().all()
            return str(matches[0]) if len(matches) == 1 else None

    def get_snapshot_cell_evidence(
        self,
        tenant_id: str,
        stored_snapshot_id: str,
        request_id: str,
        item_order: int,
        slot_id: str,
    ) -> list[dict[str, Any]] | None:
        """Read one active cell's exact user evidence under the source locks.

        ``None`` means the snapshot alias, request item, or slot is unavailable;
        an empty list means the valid slot is unobserved for this alias.
        """
        tenant_id = _required_tenant(tenant_id)
        if not isinstance(stored_snapshot_id, str) or not stored_snapshot_id:
            raise ValueError("stored_snapshot_id must be a non-empty string")
        request_id = _required_request_id(request_id)
        if isinstance(item_order, bool) or not isinstance(item_order, int) or item_order < 0:
            raise ValueError("item_order must be a non-negative integer")
        if not isinstance(slot_id, str) or not slot_id:
            return None

        with self._engine.begin() as connection:
            _set_tenant(connection, tenant_id)
            preflight = _lock_snapshot_request_aliases(
                connection, tenant_id, stored_snapshot_id, request_id, item_order
            )
            if preflight is None:
                return None
            refs, selected_import_id = preflight
            active_import_ids = [ref["import_id"] for ref in refs]

            snapshot = connection.execute(text(
                "SELECT map_version,crosswalk_version,geometry_version,active_selection_generation "
                "FROM eidos_moonphase_snapshots "
                "WHERE tenant_id=:tenant AND stored_snapshot_id=:id FOR SHARE"
            ), {"tenant": tenant_id, "id": stored_snapshot_id}).mappings().one_or_none()
            geometry_slots = None if snapshot is None else _snapshot_slots(snapshot)
            if (
                snapshot is None
                or geometry_slots is None
                or slot_id not in geometry_slots
                or not _snapshot_selection_is_current(connection, tenant_id, snapshot, refs)
                or not _snapshot_native_rights_are_current(connection, tenant_id, stored_snapshot_id)
            ):
                return None
            cell = connection.execute(text(
                "SELECT slot_id FROM eidos_moonphase_cells "
                "WHERE tenant_id=:tenant AND stored_snapshot_id=:id AND slot_id=:slot"
            ), {"tenant": tenant_id, "id": stored_snapshot_id, "slot": slot_id}).first()
            if cell is None:
                return []

            rows = connection.execute(text(
                "SELECT cell_ref.observation_id,cell_ref.import_id AS cell_import_id, "
                "cell_alias.observation_row_id AS cell_observation_row_id, "
                "selected_alias.observation_row_id AS selected_observation_row_id, "
                "selected_alias.evidence_id,o.source_id,o.source_revision,o.source_message_id, "
                "o.content_part_id,o.source_role,o.evidence_start,o.evidence_end,o.evidence_sha256_utf8, "
                "membership.slot_id AS membership_slot_id,membership.map_version,membership.crosswalk_version, "
                "membership.weight,e.evidence_id AS stored_evidence_id,e.source_message_id AS evidence_message_id, "
                "e.source_role AS evidence_role,e.content_part_id AS evidence_part_id,e.start_offset,e.end_offset, "
                "e.exact_text,e.text_sha256,msg.source_message_id AS stored_message_id,msg.role AS message_role, "
                "part.content_part_id AS stored_part_id,part.part_type,part.text_content, "
                "i.source_id AS import_source_id,i.source_revision AS import_source_revision "
                "FROM eidos_moonphase_cell_observations cell_ref "
                "JOIN eidos_pdm_import_observation_refs cell_alias ON cell_alias.tenant_id=cell_ref.tenant_id "
                "AND cell_alias.import_id=cell_ref.import_id AND cell_alias.observation_id=cell_ref.observation_id "
                "LEFT JOIN eidos_pdm_import_observation_refs selected_alias ON selected_alias.tenant_id=cell_ref.tenant_id "
                "AND selected_alias.import_id=:selected_import AND selected_alias.observation_id=cell_ref.observation_id "
                "AND selected_alias.observation_row_id=cell_alias.observation_row_id "
                "LEFT JOIN eidos_pdm_observations o ON o.tenant_id=cell_alias.tenant_id "
                "AND o.observation_row_id=cell_alias.observation_row_id "
                "LEFT JOIN eidos_pdm_memberships membership ON membership.tenant_id=cell_alias.tenant_id "
                "AND membership.observation_row_id=cell_alias.observation_row_id AND membership.slot_id=:slot "
                "AND membership.map_version=:map_version AND membership.crosswalk_version=:crosswalk_version "
                "LEFT JOIN eidos_evidence_spans e ON e.tenant_id=selected_alias.tenant_id "
                "AND e.import_id=selected_alias.import_id AND e.evidence_id=selected_alias.evidence_id "
                "LEFT JOIN eidos_messages msg ON msg.tenant_id=e.tenant_id AND msg.import_id=e.import_id "
                "AND msg.source_message_id=e.source_message_id "
                "LEFT JOIN eidos_content_parts part ON part.tenant_id=e.tenant_id AND part.import_id=e.import_id "
                "AND part.source_message_id=e.source_message_id AND part.content_part_id=e.content_part_id "
                "LEFT JOIN eidos_imports i ON i.tenant_id=selected_alias.tenant_id "
                "AND i.import_id=selected_alias.import_id "
                "WHERE cell_ref.tenant_id=:tenant AND cell_ref.stored_snapshot_id=:snapshot_id "
                "AND cell_ref.slot_id=:slot AND cell_ref.import_id=ANY(:active_import_ids) "
                "ORDER BY cell_ref.observation_id"
            ), {
                "tenant": tenant_id,
                "snapshot_id": stored_snapshot_id,
                "slot": slot_id,
                "selected_import": selected_import_id,
                "active_import_ids": active_import_ids,
                "map_version": snapshot["map_version"],
                "crosswalk_version": snapshot["crosswalk_version"],
            }).mappings().all()

            evidence: list[dict[str, Any]] = []
            for row in rows:
                # A snapshot cell can belong to another selected alias. Expose it
                # through this request only if both aliases point to the same
                # canonical PDM observation row.
                if row["selected_observation_row_id"] is None:
                    continue
                if row["selected_observation_row_id"] != row["cell_observation_row_id"]:
                    continue
                if (
                    row["membership_slot_id"] != slot_id
                    or row["map_version"] != snapshot["map_version"]
                    or row["crosswalk_version"] != snapshot["crosswalk_version"]
                    or row["weight"] is None
                    or row["weight"] <= 0
                    or row["source_id"] != row["import_source_id"]
                    or row["source_revision"] != row["import_source_revision"]
                    or row["source_role"] != "user"
                    or row["evidence_role"] != "user"
                    or row["message_role"] != "user"
                    or row["evidence_id"] != row["stored_evidence_id"]
                    or row["source_message_id"] != row["evidence_message_id"]
                    or row["source_message_id"] != row["stored_message_id"]
                    or row["content_part_id"] != row["evidence_part_id"]
                    or row["content_part_id"] != row["stored_part_id"]
                    or row["evidence_start"] != row["start_offset"]
                    or row["evidence_end"] != row["end_offset"]
                    or row["evidence_sha256_utf8"] != row["text_sha256"]
                    or row["part_type"] != "text"
                    or not isinstance(row["text_content"], str)
                ):
                    raise ValueError("stored cell evidence lineage is inconsistent")
                start, end = row["start_offset"], row["end_offset"]
                exact_text = row["exact_text"]
                if not _exact_evidence_slice_matches(row):
                    raise ValueError("stored cell evidence failed exact slice/digest validation")
                evidence.append({
                    "observation_id": row["observation_id"],
                    "evidence_id": row["evidence_id"],
                    "source_message_id": row["source_message_id"],
                    "source_role": row["source_role"],
                    "content_part_id": row["content_part_id"],
                    "start_offset": start,
                    "end_offset": end,
                    "text_sha256": row["text_sha256"],
                    "exact_text": exact_text,
                })
            return evidence

    def get_snapshot_cell_lineage(
        self,
        tenant_id: str,
        stored_snapshot_id: str,
        request_id: str,
        item_order: int,
        slot_id: str,
        evidence_id: str,
    ) -> dict[str, Any] | None:
        """Read versioned metadata for one current snapshot-cell evidence span.

        Unlike the explicit evidence endpoint, this response never includes source
        text. The selected alias, exact snapshot generation, PDM membership, and
        source span are verified inside the same tenant-scoped transaction.
        """
        tenant_id = _required_tenant(tenant_id)
        if not isinstance(stored_snapshot_id, str) or not stored_snapshot_id:
            raise ValueError("stored_snapshot_id must be a non-empty string")
        request_id = _required_request_id(request_id)
        if isinstance(item_order, bool) or not isinstance(item_order, int) or item_order < 0:
            raise ValueError("item_order must be a non-negative integer")
        if not isinstance(slot_id, str) or not slot_id or not isinstance(evidence_id, str) or not evidence_id.strip():
            return None

        with self._engine.begin() as connection:
            _set_tenant(connection, tenant_id)
            preflight = _lock_snapshot_request_aliases(
                connection, tenant_id, stored_snapshot_id, request_id, item_order
            )
            if preflight is None:
                return None
            refs, selected_import_id = preflight

            snapshot = connection.execute(text(
                "SELECT stored_snapshot_id,content_snapshot_id,active_selection_generation,"
                "selection_version,observation_rule_versions,map_version,crosswalk_version,"
                "formula_version,geometry_version FROM eidos_moonphase_snapshots "
                "WHERE tenant_id=:tenant AND stored_snapshot_id=:id FOR SHARE"
            ), {"tenant": tenant_id, "id": stored_snapshot_id}).mappings().one_or_none()
            if (
                snapshot is None
                or snapshot["active_selection_generation"] is None
                or not _snapshot_selection_is_current(connection, tenant_id, snapshot, refs)
                or not _snapshot_native_rights_are_current(connection, tenant_id, stored_snapshot_id)
            ):
                return None
            geometry_slots = _snapshot_slots(snapshot)
            if geometry_slots is None or slot_id not in geometry_slots:
                return None
            rows = connection.execute(text(
                "SELECT req.request_id,req.status AS request_status,item.item_order,item.import_id AS item_import_id,"
                "item.import_intent AS item_intent,item.source_id AS item_source_id,"
                "item.source_revision AS item_source_revision,item.source_sha256 AS item_source_sha256,"
                "item.identity_sha256 AS item_identity_sha256,item.source_locator AS item_source_locator,"
                "item.contract_version AS item_contract_version,item.parser_version AS item_parser_version,"
                "i.import_id,i.status AS import_status,i.import_intent,i.source_kind,i.source_id,i.source_revision,i.source_sha256,i.identity_sha256,"
                "i.contract_version,i.parser_version,"
                "selected_alias.observation_id,selected_alias.evidence_id AS alias_evidence_id,"
                "selected_alias.source_message_locator,selected_alias.hlm_resolution_id,"
                "o.observation_version,o.observation_type,o.source_id AS observation_source_id,"
                "o.source_revision AS observation_source_revision,o.source_message_id AS observation_message_id,"
                "o.content_part_id AS observation_part_id,o.source_role AS observation_role,"
                "o.evidence_start AS observation_start,o.evidence_end AS observation_end,"
                "o.evidence_sha256_utf8 AS observation_digest,o.source_time_state AS observation_time_state,"
                "o.source_time_original AS observation_time_original,o.source_time_zone AS observation_time_zone,"
                "o.source_time_utc AS observation_time_utc,o.hlm_catalog_version,o.hlm_resolver_version,"
                "o.hlm_decision,o.hlm_concept_id,o.hlm_candidate_ids,o.hlm_reason_code,"
                "membership.slot_id AS membership_slot_id,membership.map_version,"
                "membership.crosswalk_version,membership.reason AS membership_reason,membership.weight,"
                "e.evidence_id,e.source_message_id AS evidence_message_id,e.source_role AS evidence_role,"
                "e.content_part_id AS evidence_part_id,e.start_offset,e.end_offset,e.exact_text,e.text_sha256,"
                "msg.source_message_id AS message_source_id,msg.message_order,msg.role AS message_role,msg.locator,msg.source_time_state,"
                "msg.source_time_original,msg.source_time_zone,msg.source_time_utc,"
                "part.content_part_id AS part_id,part.part_type,part.text_content,"
                "snapshot.stored_snapshot_id,snapshot.content_snapshot_id,snapshot.active_selection_generation,"
                "snapshot.selection_version,snapshot.observation_rule_versions,snapshot.map_version AS snapshot_map_version,"
                "snapshot.crosswalk_version AS snapshot_crosswalk_version,snapshot.formula_version,snapshot.geometry_version "
                "FROM eidos_pdm_import_observation_refs selected_alias "
                "JOIN eidos_pdm_observations o ON o.tenant_id=selected_alias.tenant_id "
                "AND o.observation_row_id=selected_alias.observation_row_id "
                "JOIN eidos_pdm_memberships membership ON membership.tenant_id=o.tenant_id "
                "AND membership.observation_row_id=o.observation_row_id "
                "AND membership.slot_id=:slot AND membership.map_version=:map_version "
                "AND membership.crosswalk_version=:crosswalk_version AND membership.weight>0 "
                "JOIN eidos_evidence_spans e ON e.tenant_id=selected_alias.tenant_id "
                "AND e.import_id=selected_alias.import_id AND e.evidence_id=selected_alias.evidence_id "
                "JOIN eidos_messages msg ON msg.tenant_id=e.tenant_id AND msg.import_id=e.import_id "
                "AND msg.source_message_id=e.source_message_id "
                "JOIN eidos_content_parts part ON part.tenant_id=e.tenant_id AND part.import_id=e.import_id "
                "AND part.source_message_id=e.source_message_id AND part.content_part_id=e.content_part_id "
                "JOIN eidos_imports i ON i.tenant_id=selected_alias.tenant_id "
                "AND i.import_id=selected_alias.import_id "
                "JOIN eidos_import_request_items item ON item.tenant_id=selected_alias.tenant_id "
                "AND item.request_id=:request AND item.item_order=:item_order "
                "AND item.import_id=selected_alias.import_id "
                "JOIN eidos_import_requests req ON req.tenant_id=item.tenant_id AND req.request_id=item.request_id "
                "JOIN eidos_moonphase_snapshots snapshot ON snapshot.tenant_id=selected_alias.tenant_id "
                "AND snapshot.stored_snapshot_id=:snapshot_id "
                "WHERE selected_alias.tenant_id=:tenant AND selected_alias.import_id=:selected_import "
                "AND selected_alias.evidence_id=:evidence_id "
                "AND membership.map_version=snapshot.map_version "
                "AND membership.crosswalk_version=snapshot.crosswalk_version "
                "AND EXISTS (SELECT 1 FROM eidos_moonphase_cell_observations cell_ref "
                "JOIN eidos_pdm_import_observation_refs cell_alias ON cell_alias.tenant_id=cell_ref.tenant_id "
                "AND cell_alias.import_id=cell_ref.import_id AND cell_alias.observation_id=cell_ref.observation_id "
                "WHERE cell_ref.tenant_id=:tenant AND cell_ref.stored_snapshot_id=:snapshot_id "
                "AND cell_ref.slot_id=:slot AND cell_ref.import_id=ANY(:active_import_ids) "
                "AND cell_ref.observation_id=selected_alias.observation_id "
                "AND cell_alias.observation_row_id=selected_alias.observation_row_id "
                "AND cell_alias.evidence_id=selected_alias.evidence_id "
                "AND cell_alias.source_message_locator=selected_alias.source_message_locator "
                "AND cell_alias.hlm_resolution_id IS NOT DISTINCT FROM selected_alias.hlm_resolution_id)"
            ), {
                "tenant": tenant_id,
                "request": request_id,
                "item_order": item_order,
                "snapshot_id": stored_snapshot_id,
                "selected_import": selected_import_id,
                "active_import_ids": [row["import_id"] for row in refs],
                "evidence_id": evidence_id,
                "slot": slot_id,
                "map_version": snapshot["map_version"],
                "crosswalk_version": snapshot["crosswalk_version"],
            }).mappings().all()
            if len(rows) != 1:
                return None
            row = rows[0]

            if (
                row["request_status"] not in {"completed", "completed_with_errors"}
                or row["import_status"] != "accepted"
                or row["item_import_id"] != selected_import_id
                or row["item_intent"] != row["import_intent"]
                or row["item_source_id"] != row["source_id"]
                or row["item_source_revision"] != row["source_revision"]
                or row["item_identity_sha256"] != row["identity_sha256"]
                or row["item_contract_version"] != row["contract_version"]
                or row["item_parser_version"] != row["parser_version"]
                or row["alias_evidence_id"] != row["evidence_id"]
                or row["source_id"] != row["observation_source_id"]
                or row["source_revision"] != row["observation_source_revision"]
                or row["message_source_id"] != row["observation_message_id"]
                or row["message_source_id"] != row["evidence_message_id"]
                or row["source_message_locator"] != row["locator"]
                or row["message_role"] != "user"
                or row["observation_role"] != "user"
                or row["evidence_role"] != "user"
                or row["observation_part_id"] != row["evidence_part_id"]
                or row["observation_part_id"] != row["part_id"]
                or row["observation_start"] != row["start_offset"]
                or row["observation_end"] != row["end_offset"]
                or row["observation_digest"] != row["text_sha256"]
                or row["observation_time_state"] != row["source_time_state"]
                or row["observation_time_original"] != row["source_time_original"]
                or row["observation_time_zone"] != row["source_time_zone"]
                or row["observation_time_utc"] != row["source_time_utc"]
                or (row["hlm_resolution_id"] is None) != (row["hlm_catalog_version"] is None)
                or (row["hlm_resolution_id"] is None) != (row["hlm_resolver_version"] is None)
                or (row["hlm_resolution_id"] is None) != (row["hlm_decision"] is None)
                or (
                    row["hlm_resolution_id"] is not None
                    and row["hlm_resolution_id"]
                    != f"hlm-resolution:{row['hlm_resolver_version']}:{row['evidence_id']}"
                )
                or row["membership_slot_id"] != slot_id
                or row["map_version"] != snapshot["map_version"]
                or row["crosswalk_version"] != snapshot["crosswalk_version"]
                or row["observation_version"] not in snapshot["observation_rule_versions"]
                or (
                    row["hlm_candidate_ids"] is not None
                    and (
                        not isinstance(row["hlm_candidate_ids"], list)
                        or any(not isinstance(candidate, str) for candidate in row["hlm_candidate_ids"])
                    )
                )
                or row["part_type"] != "text"
                or not isinstance(row["text_content"], str)
            ):
                return None
            start, end = row["start_offset"], row["end_offset"]
            exact_text = row["exact_text"]
            if not _exact_evidence_slice_matches(row):
                return None

            return {
                "request": {
                    "request_id": row["request_id"],
                    "item_order": row["item_order"],
                    "status": row["request_status"],
                },
                "imported": {
                    "import_id": str(row["import_id"]),
                    "status": row["import_status"],
                    "intent": row["import_intent"],
                    "source_kind": row["source_kind"],
                    "source_id": row["source_id"],
                    "source_revision": row["source_revision"],
                    "source_sha256": row["source_sha256"],
                    "contract_version": row["contract_version"],
                    "parser_version": row["parser_version"],
                },
                "request_provenance": {
                    "source_sha256": row["item_source_sha256"],
                    "source_locator": row["item_source_locator"],
                },
                "message": {
                    "source_message_id": row["message_source_id"],
                    "message_order": row["message_order"],
                    "role": row["message_role"],
                    "locator": row["locator"],
                    "source_time_state": row["source_time_state"],
                    "source_time_original": row["source_time_original"],
                    "source_time_zone": row["source_time_zone"],
                    "source_time_utc": row["source_time_utc"],
                },
                "evidence": {
                    "evidence_id": row["evidence_id"],
                    "content_part_id": row["evidence_part_id"],
                    "start_offset": start,
                    "end_offset": end,
                    "text_sha256": row["text_sha256"],
                },
                "hlm": {
                    "resolution_id": row["hlm_resolution_id"],
                    "catalog_version": row["hlm_catalog_version"],
                    "resolver_version": row["hlm_resolver_version"],
                    "decision": row["hlm_decision"],
                    "concept_id": row["hlm_concept_id"],
                    "candidate_ids": tuple(row["hlm_candidate_ids"]) if row["hlm_candidate_ids"] is not None else None,
                    "reason_code": row["hlm_reason_code"],
                },
                "pdm": {
                    "observation_id": row["observation_id"],
                    "observation_version": row["observation_version"],
                    "observation_type": row["observation_type"],
                    "observation_source_id": row["observation_source_id"],
                    "observation_source_revision": row["observation_source_revision"],
                    "observation_message_id": row["observation_message_id"],
                    "observation_message_locator": row["source_message_locator"],
                    "observation_role": row["observation_role"],
                    "observation_part_id": row["observation_part_id"],
                    "observation_start_offset": row["observation_start"],
                    "observation_end_offset": row["observation_end"],
                    "observation_text_sha256": row["observation_digest"],
                    "observation_time_state": row["observation_time_state"],
                    "observation_time_original": row["observation_time_original"],
                    "observation_time_zone": row["observation_time_zone"],
                    "observation_time_utc": row["observation_time_utc"],
                    "map_version": row["map_version"],
                    "crosswalk_version": row["crosswalk_version"],
                    "membership_reason": row["membership_reason"],
                    "membership_weight": row["weight"],
                },
                "snapshot": {
                    "stored_snapshot_id": row["stored_snapshot_id"],
                    "snapshot_id": row["content_snapshot_id"],
                    "active_selection_generation": row["active_selection_generation"],
                    "active_aliases": tuple({
                        "request_id": ref["request_id"],
                        "item_order": ref["item_order"],
                        "import_id": str(ref["import_id"]),
                    } for ref in refs),
                    "selection_version": row["selection_version"],
                    "observation_rule_versions": tuple(row["observation_rule_versions"]),
                    "map_version": row["snapshot_map_version"],
                    "crosswalk_version": row["snapshot_crosswalk_version"],
                    "formula_version": row["formula_version"],
                    "geometry_version": row["geometry_version"],
                },
            }

    def persist_parser_quarantines(
        self, tenant_id: str, records: Sequence[QuarantineRecord]
    ) -> tuple[QuarantineResult, ...]:
        """Persist parser quarantine results without imports, preserving input order."""
        tenant_id = _required_tenant(tenant_id)
        with self._engine.begin() as connection:
            _set_tenant(connection, tenant_id)
            identities = sorted({(tenant_id, r.source_id, r.source_revision) for r in records
                                 if r.source_id is not None and r.source_revision is not None})
            for lock_tenant, source_id, revision in identities:
                _lock_identity(connection, lock_tenant, source_id, revision)
            for record in records:
                self._observe_identity_digest(connection, tenant_id, record.source_id,
                                              record.source_revision, record.source_sha256_utf8)
            return tuple(self._record_quarantine(connection, tenant_id, record) for record in records)

    @staticmethod
    def _observe_identity_digest(connection: Any, tenant_id: str, source_id: str | None,
                                 revision: str | None, digest: str) -> None:
        if not source_id or not revision or not _valid_digest(digest):
            return
        row = connection.execute(text(
            "SELECT source_sha256, conflicted FROM eidos_source_identity_fences "
            "WHERE tenant_id=:tenant AND source_id=:source AND source_revision=:revision FOR UPDATE"
        ), {"tenant": tenant_id, "source": source_id, "revision": revision}).mappings().first()
        if row is None:
            connection.execute(text(
                "INSERT INTO eidos_source_identity_fences (tenant_id,source_id,source_revision,source_sha256) "
                "VALUES (:tenant,:source,:revision,:digest)"
            ), {"tenant": tenant_id, "source": source_id, "revision": revision, "digest": digest})
        elif row["source_sha256"] != digest:
            connection.execute(text(
                "UPDATE eidos_source_identity_fences SET source_sha256=NULL,conflicted=true "
                "WHERE tenant_id=:tenant AND source_id=:source AND source_revision=:revision"
            ), {"tenant": tenant_id, "source": source_id, "revision": revision})

    @staticmethod
    def _clear_empty_fence(connection: Any, tenant_id: str, source_id: str | None, revision: str | None) -> None:
        if not source_id or not revision:
            return
        remaining = connection.execute(text(
            "SELECT EXISTS(SELECT 1 FROM eidos_imports WHERE tenant_id=:tenant AND source_id=:source AND source_revision=:revision) "
            "OR EXISTS(SELECT 1 FROM eidos_parser_quarantine_records WHERE tenant_id=:tenant AND source_id=:source AND source_revision=:revision)"
        ), {"tenant": tenant_id, "source": source_id, "revision": revision}).scalar_one()
        if not remaining:
            connection.execute(text(
                "DELETE FROM eidos_source_identity_fences WHERE tenant_id=:tenant AND source_id=:source AND source_revision=:revision"
            ), {"tenant": tenant_id, "source": source_id, "revision": revision})

    @staticmethod
    def _delete_import_and_purge_pdm(connection: Any, tenant_id: str, import_id: UUID) -> bool:
        connection.execute(text(
            "DELETE FROM eidos_moonphase_snapshots WHERE tenant_id=:tenant AND stored_snapshot_id IN "
            "(SELECT stored_snapshot_id FROM eidos_moonphase_selection_refs WHERE tenant_id=:tenant AND import_id=:import_id)"
        ), {"tenant": tenant_id, "import_id": import_id})
        observation_ids = connection.execute(text(
            "SELECT observation_row_id FROM eidos_pdm_import_observation_refs "
            "WHERE tenant_id=:tenant AND import_id=:import_id"
        ), {"tenant": tenant_id, "import_id": import_id}).scalars().all()
        deleted = connection.execute(text(
            "DELETE FROM eidos_imports WHERE tenant_id=:tenant AND import_id=:import_id"
        ), {"tenant": tenant_id, "import_id": import_id})
        for observation_id in observation_ids:
            referenced = connection.execute(text(
                "SELECT 1 FROM eidos_pdm_import_observation_refs WHERE tenant_id=:tenant AND observation_row_id=:id LIMIT 1"
            ), {"tenant": tenant_id, "id": observation_id}).first()
            if referenced is None:
                connection.execute(text(
                    "DELETE FROM eidos_pdm_observations WHERE tenant_id=:tenant AND observation_row_id=:id"
                ), {"tenant": tenant_id, "id": observation_id})
        return deleted.rowcount == 1

    @staticmethod
    def _record_quarantine(connection: Any, tenant_id: str, record: QuarantineRecord) -> QuarantineResult:
        record_id = uuid4()
        if record.source_sha256_utf8:
            inserted = connection.execute(
                text(
                    "INSERT INTO eidos_parser_quarantine_records "
                    "(tenant_id, quarantine_record_id, source_id, source_revision, source_sha256_utf8, reason) "
                    "VALUES (:tenant_id, :record_id, :source_id, :source_revision, :digest, :reason) "
                    "ON CONFLICT (tenant_id, source_sha256_utf8, source_id, source_revision) "
                    "WHERE source_sha256_utf8 <> '' DO NOTHING "
                    "RETURNING quarantine_record_id"
                ),
                {
                    "tenant_id": tenant_id,
                    "record_id": record_id,
                    "source_id": record.source_id,
                    "source_revision": record.source_revision,
                    "digest": record.source_sha256_utf8,
                    "reason": record.reason,
                },
            ).scalar_one_or_none()
            if inserted is not None:
                return QuarantineResult(inserted, "stored", False)
            existing_id = connection.execute(
                text(
                    "SELECT quarantine_record_id FROM eidos_parser_quarantine_records "
                    "WHERE tenant_id = :tenant_id AND source_sha256_utf8 = :digest "
                    "AND source_id IS NOT DISTINCT FROM :source_id "
                    "AND source_revision IS NOT DISTINCT FROM :source_revision"
                ),
                {
                    "tenant_id": tenant_id,
                    "digest": record.source_sha256_utf8,
                    "source_id": record.source_id,
                    "source_revision": record.source_revision,
                },
            ).scalar_one()
            return QuarantineResult(existing_id, "replayed", True)

        connection.execute(
            text(
                "INSERT INTO eidos_parser_quarantine_records "
                "(tenant_id, quarantine_record_id, source_id, source_revision, source_sha256_utf8, reason) "
                "VALUES (:tenant_id, :record_id, :source_id, :source_revision, :digest, :reason)"
            ),
            {
                "tenant_id": tenant_id,
                "record_id": record_id,
                "source_id": record.source_id,
                "source_revision": record.source_revision,
                "digest": record.source_sha256_utf8,
                "reason": record.reason,
            },
        )
        return QuarantineResult(record_id, "stored", False)

    def get_parser_quarantine(self, tenant_id: str, record_id: UUID) -> QuarantineRecord | None:
        """Read one parser quarantine under the same tenant boundary."""
        tenant_id = _required_tenant(tenant_id)
        with self._engine.begin() as connection:
            _set_tenant(connection, tenant_id)
            identity = connection.execute(text(
                "SELECT source_id,source_revision FROM eidos_parser_quarantine_records WHERE tenant_id=:tenant AND quarantine_record_id=:id"
            ), {"tenant": tenant_id, "id": record_id}).mappings().first()
            if identity:
                _lock_identities(connection, [(tenant_id, identity["source_id"], identity["source_revision"] )])
            row = connection.execute(
                text(
                    "SELECT source_id, source_revision, source_sha256_utf8, reason "
                    "FROM eidos_parser_quarantine_records "
                    "WHERE tenant_id = :tenant_id AND quarantine_record_id = :record_id"
                ),
                {"tenant_id": tenant_id, "record_id": record_id},
            ).mappings().first()
            return QuarantineRecord(**{
                "source_id": row["source_id"],
                "source_revision": row["source_revision"],
                "source_sha256_utf8": row["source_sha256_utf8"],
                "reason": row["reason"],
            }) if row else None

    def delete_parser_quarantine(self, tenant_id: str, record_id: UUID) -> bool:
        """Delete one parser quarantine under the same tenant boundary."""
        tenant_id = _required_tenant(tenant_id)
        with self._engine.begin() as connection:
            _set_tenant(connection, tenant_id)
            identity = connection.execute(text(
                "SELECT source_id,source_revision FROM eidos_parser_quarantine_records "
                "WHERE tenant_id=:tenant AND quarantine_record_id=:id"
            ), {"tenant": tenant_id, "id": record_id}).mappings().first()
            if identity:
                _lock_identities(connection, [(tenant_id, identity["source_id"], identity["source_revision"] )])
            deleted = connection.execute(
                text(
                    "DELETE FROM eidos_parser_quarantine_records "
                    "WHERE tenant_id = :tenant_id AND quarantine_record_id = :record_id"
                ),
                {"tenant_id": tenant_id, "record_id": record_id},
            )
            if deleted.rowcount and identity:
                self._clear_empty_fence(connection, tenant_id, identity["source_id"], identity["source_revision"])
            return deleted.rowcount == 1

    def _quarantine_conflict(
        self, connection: Any, tenant_id: str, conversation: IngestedConversation,
        identity_sha256: str | None = None,
        reason: str = "conflicting payload for existing source ID and revision",
    ) -> ImportResult:
        provenance = conversation.provenance
        identity_sha256 = identity_sha256 or provenance.source_sha256_utf8
        time_digest = _canonical_sha256(_source_time_metadata(conversation))
        previous = connection.execute(text(
            "SELECT import_id FROM eidos_imports WHERE tenant_id=:tenant AND source_id=:source "
            "AND source_revision=:revision AND identity_sha256=:identity AND import_intent=:intent "
            "AND parser_version=:parser AND contract_version=:contract AND source_time_metadata_sha256=:time_digest "
            "AND status='quarantined'"
        ), {"tenant": tenant_id, "source": provenance.source_id, "revision": provenance.source_revision,
            "identity": identity_sha256, "intent": provenance.import_intent,
            "parser": provenance.parser_version, "contract": provenance.contract_version,
            "time_digest": time_digest}).scalar_one_or_none()
        if previous:
            return ImportResult(previous, "quarantined", True, reason)
        import_id = uuid4()
        connection.execute(
            text(
                "INSERT INTO eidos_imports (tenant_id, import_id, source_id, source_revision, source_kind, "
                "source_locator, source_sha256, identity_sha256, import_intent, contract_version, parser_version, conversation_id, status, quarantine_reason, source_time_metadata_sha256) "
                "VALUES (:tenant_id, :import_id, :source_id, :source_revision, :source_kind, :source_locator, "
                ":source_sha256, :identity_sha256, :import_intent, :contract_version, :parser_version, :conversation_id, 'quarantined', :reason, :time_digest)"
            ),
            {
                "tenant_id": tenant_id,
                "import_id": import_id,
                "source_id": provenance.source_id,
                "source_revision": provenance.source_revision,
                "source_kind": provenance.source_kind,
                "source_locator": provenance.source_locator,
                "source_sha256": provenance.source_sha256_utf8,
                "identity_sha256": identity_sha256,
                "import_intent": provenance.import_intent,
                "contract_version": provenance.contract_version,
                "parser_version": provenance.parser_version,
                "conversation_id": conversation.conversation_id,
                "reason": reason,
                "time_digest": time_digest,
            },
        )
        connection.execute(
            text(
                "INSERT INTO eidos_quarantine_records "
                "(tenant_id, import_id, record_order, reason) VALUES (:tenant_id, :import_id, 0, :reason)"
            ),
            {"tenant_id": tenant_id, "import_id": import_id, "reason": reason},
        )
        return ImportResult(import_id, "quarantined", False, reason)

    @staticmethod
    def _insert_messages(connection: Any, tenant_id: str, import_id: UUID, conversation: IngestedConversation) -> None:
        message_rows = []
        part_rows = []
        for message in conversation.messages:
            known = message.source_time_utc is not None
            message_rows.append({
                    "tenant_id": tenant_id,
                    "import_id": import_id,
                    "conversation_id": conversation.conversation_id,
                    "source_message_id": message.source_message_id,
                    "message_order": message.order,
                    "role": message.role,
                    "locator": message.locator,
                    "source_time_original": message.source_time_original,
                    "source_time_zone": message.source_time_zone,
                    "source_time_utc": _parse_utc(message.source_time_utc),
                    "source_time_state": "known" if known else "unknown",
                })
            for part_order, part in enumerate(message.content_parts):
                part_rows.append({
                    "tenant_id": tenant_id,
                    "import_id": import_id,
                    "source_message_id": message.source_message_id,
                    "content_part_id": part["content_part_id"],
                    "part_order": part_order,
                    "part_type": part["type"],
                    "text_content": part.get("text", ""),
                    "part_data": dict(part),
                })
        if message_rows:
            connection.execute(text(
                    "INSERT INTO eidos_messages (tenant_id, import_id, conversation_id, source_message_id, message_order, "
                    "role, locator, source_time_original, source_time_zone, source_time_utc, source_time_state) "
                    "VALUES (:tenant_id, :import_id, :conversation_id, :source_message_id, :message_order, :role, :locator, "
                    ":source_time_original, :source_time_zone, :source_time_utc, :source_time_state)"
                ), message_rows)
        if part_rows:
            connection.execute(
                    text(
                        "INSERT INTO eidos_content_parts (tenant_id, import_id, source_message_id, content_part_id, "
                        "part_order, part_type, text_content, part_data) VALUES (:tenant_id, :import_id, :source_message_id, "
                        ":content_part_id, :part_order, :part_type, :text_content, :part_data)"
                    ).bindparams(bindparam("part_data", type_=JSON)),
                    part_rows,
                )

    @staticmethod
    def _insert_evidence(connection: Any, tenant_id: str, import_id: UUID, conversation: IngestedConversation) -> None:
        messages_by_id: dict[str, Any] = {}
        parts_by_key: dict[tuple[str, str], Any] = {}
        for candidate in conversation.messages:
            if candidate.source_message_id in messages_by_id:
                continue
            messages_by_id[candidate.source_message_id] = candidate
            for candidate_part in candidate.content_parts:
                parts_by_key.setdefault(
                    (candidate.source_message_id, candidate_part["content_part_id"]), candidate_part
                )
        for span in conversation.evidence_spans:
            message = messages_by_id.get(span.source_message_id)
            if message is None:
                raise StopIteration
            part = parts_by_key.get((span.source_message_id, span.content_part_id))
            if part is None:
                raise StopIteration
            exact = part.get("text", "")[span.start : span.end]
            if exact != span.text or sha256(exact.encode("utf-8")).hexdigest() != span.sha256_utf8:
                raise ValueError(f"evidence span failed storage validation: {span.evidence_id}")
            if message.role != "user":
                raise ValueError(f"non-user evidence cannot be persisted: {span.evidence_id}")
            connection.execute(
                text(
                    "INSERT INTO eidos_evidence_spans (tenant_id, import_id, evidence_id, source_message_id, source_role, content_part_id, "
                    "start_offset, end_offset, exact_text, text_sha256) VALUES (:tenant_id, :import_id, :evidence_id, "
                    ":source_message_id, 'user', :content_part_id, :start_offset, :end_offset, :exact_text, :text_sha256)"
                ),
                {
                    "tenant_id": tenant_id,
                    "import_id": import_id,
                    "evidence_id": span.evidence_id,
                    "source_message_id": span.source_message_id,
                    "content_part_id": span.content_part_id,
                    "start_offset": span.start,
                    "end_offset": span.end,
                    "exact_text": span.text,
                    "text_sha256": span.sha256_utf8,
                },
            )

    @staticmethod
    def _insert_quarantined_evidence(connection: Any, tenant_id: str, import_id: UUID, conversation: IngestedConversation) -> None:
        for order, item in enumerate(conversation.quarantined_evidence):
            connection.execute(
                text(
                    "INSERT INTO eidos_quarantine_records (tenant_id, import_id, record_order, evidence_id, "
                    "source_message_id, content_part_id, reason) VALUES (:tenant_id, :import_id, :record_order, "
                    ":evidence_id, :source_message_id, :content_part_id, :reason)"
                ),
                {
                    "tenant_id": tenant_id,
                    "import_id": import_id,
                    "record_order": order,
                    "evidence_id": item.evidence_id,
                    "source_message_id": item.source_message_id,
                    "content_part_id": item.content_part_id,
                    "reason": item.reason,
                },
            )

    def delete_import(self, tenant_id: str, import_id: UUID) -> bool:
        tenant_id = _required_tenant(tenant_id)
        with self._engine.begin() as connection:
            _set_tenant(connection, tenant_id)
            identity = connection.execute(text(
                "SELECT source_id,source_revision FROM eidos_imports WHERE tenant_id=:tenant AND import_id=:id"
            ), {"tenant": tenant_id, "id": import_id}).mappings().first()
            if identity:
                _lock_identities(connection, [(tenant_id, identity["source_id"], identity["source_revision"] )])
            deleted = self._delete_import_and_purge_pdm(connection, tenant_id, import_id)
            if deleted and identity:
                self._clear_empty_fence(connection, tenant_id, identity["source_id"], identity["source_revision"])
            return deleted

    def get_import(self, tenant_id: str, import_id: UUID) -> dict[str, Any] | None:
        tenant_id = _required_tenant(tenant_id)
        with self._engine.begin() as connection:
            _set_tenant(connection, tenant_id)
            identity = connection.execute(text(
                "SELECT source_id,source_revision FROM eidos_imports WHERE tenant_id=:tenant AND import_id=:id"
            ), {"tenant": tenant_id, "id": import_id}).mappings().first()
            if identity:
                _lock_identities(connection, [(tenant_id, identity["source_id"], identity["source_revision"] )])
            imported = connection.execute(
                text("SELECT * FROM eidos_imports WHERE tenant_id = :tenant_id AND import_id = :import_id"),
                {"tenant_id": tenant_id, "import_id": import_id},
            ).mappings().first()
            if imported is None:
                return None
            return _get_import(connection, tenant_id, import_id, imported=imported)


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


def _local_lexical_hash_vector(value: str, version: str) -> tuple[float, ...] | None:
    if not isinstance(value, str):
        raise ValueError("local lexical hash input must be text")
    if version != LOCAL_LEXICAL_HASH_VERSION:
        raise ValueError("unsupported local lexical hash version")
    if unicodedata.unidata_version != "16.0.0":
        raise RuntimeError("local lexical hash requires Unicode database 16.0.0")
    normalized = unicodedata.normalize("NFKC", value).casefold()
    tokens = re.findall(r"[^\W_]+", normalized, flags=re.UNICODE)
    if not tokens:
        return None
    counts = [0.0] * LOCAL_LEXICAL_HASH_DIMENSIONS
    for token in tokens:
        digest = sha256(version.encode("utf-8") + b"\0" + token.encode("utf-8")).digest()
        bucket = int.from_bytes(digest[:8], "big") % LOCAL_LEXICAL_HASH_DIMENSIONS
        counts[bucket] += 1.0 if digest[8] & 1 == 0 else -1.0
    norm = math.sqrt(sum(count * count for count in counts))
    if not math.isfinite(norm) or norm <= 0:
        return None
    return tuple(count / norm for count in counts)


def _valid_index_evidence(row: Mapping[str, Any]) -> bool:
    start, end = row["start_offset"], row["end_offset"]
    exact_text, content = row["exact_text"], row["text_content"]
    return (
        row["source_role"] == "user" and row["message_role"] == "user" and row["part_type"] == "text"
        and isinstance(start, int) and not isinstance(start, bool)
        and isinstance(end, int) and not isinstance(end, bool)
        and isinstance(exact_text, str) and isinstance(content, str)
        and 0 <= start < end <= len(content) and content[start:end] == exact_text
        and sha256(exact_text.encode("utf-8")).hexdigest() == row["text_sha256"]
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
