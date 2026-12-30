"""Tenant and selection fenced persistence for EIDOS-106 sparse cache results."""
from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
import hashlib
import json
import math
from typing import Any

from sqlalchemy import Engine, text

from eidos.moonphase.directional import _meaning_axis
from eidos.pdm.meaning_catalog import EXPECTED_AXES
from eidos.storage.external_deletion_ledger import ExternalDeletionLedger
from eidos.storage.repositories import common as _common

class StaleDirectionalCacheWrite(RuntimeError):
    """The input selection or source changed while directional work was running."""


class DirectionalCacheConflict(RuntimeError):
    """A version key was reused for different persisted lineage or output."""


@dataclass(frozen=True, slots=True)
class DirectionalCacheKey:
    selection_generation: int
    source_sha256: str
    evidence_ids: tuple[str, ...]
    map_version: str
    model_revision: str
    embedding_version: str
    address_version: str
    layout_version: str
    formula_version: str
    period_start_utc: datetime
    period_end_utc: datetime

    def __post_init__(self) -> None:
        if (type(self.selection_generation) is not int or self.selection_generation < 1
                or not _sha256(self.source_sha256)
                or not isinstance(self.evidence_ids, tuple)
                or any(not isinstance(item, str) or not item.strip() for item in self.evidence_ids)
                or self.evidence_ids != tuple(sorted(set(self.evidence_ids)))
                or any(not isinstance(value, str) or not value.strip() for value in (
                    self.map_version, self.model_revision, self.embedding_version,
                    self.address_version, self.layout_version, self.formula_version,
                ))):
            raise ValueError("directional cache key needs complete source and version lineage")
        start = _utc(self.period_start_utc)
        end = _utc(self.period_end_utc)
        if start >= end:
            raise ValueError("directional cache period must be non-empty")
        object.__setattr__(self, "period_start_utc", start)
        object.__setattr__(self, "period_end_utc", end)

    @property
    def evidence_fingerprint(self) -> str:
        return hashlib.sha256("\0".join(self.evidence_ids).encode("utf-8")).hexdigest()

    def fingerprint(self, request_id: str, item_order: int) -> str:
        if not isinstance(request_id, str) or not request_id.strip() or type(item_order) is not int or item_order < 0:
            raise ValueError("directional cache identity needs a request and item order")
        value = asdict(self)
        value["period_start_utc"] = self.period_start_utc.isoformat()
        value["period_end_utc"] = self.period_end_utc.isoformat()
        value["request_id"] = request_id
        value["item_order"] = item_order
        encoded = json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)
        return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


class DirectionalSparseCache:
    """Store canonical JSON payloads only while their selected source is current."""

    def __init__(self, engine: Engine) -> None:
        self._engine = engine

    def get_or_compute(
        self,
        tenant_id: str,
        request_id: str,
        item_order: int,
        key: DirectionalCacheKey,
        compute: Callable[[], Mapping[str, Any]],
    ) -> Mapping[str, Any]:
        tenant_id = _required_tenant(tenant_id)
        if not isinstance(key, DirectionalCacheKey) or not callable(compute):
            raise ValueError("directional cache requires a versioned key and computation")
        cache_key = key.fingerprint(request_id, item_order)
        with self._engine.begin() as connection:
            _set_tenant(connection, tenant_id)
            _lock_deletion_scope(connection, tenant_id)
            if not _lock_current_input(connection, tenant_id, request_id, item_order, key):
                raise StaleDirectionalCacheWrite(
                    "selection, source, rights or deletion changed before directional computation"
                )
            found = connection.execute(text(
                "SELECT request_id,item_order,selection_generation,source_sha256,evidence_fingerprint,"
                "map_version,model_revision,embedding_version,address_version,layout_version,formula_version,period_start_utc,"
                "period_end_utc,payload FROM eidos_directional_sparse_cache "
                "WHERE tenant_id=:tenant AND cache_key=:cache_key"
            ), {"tenant": tenant_id, "cache_key": cache_key}).mappings().one_or_none()
            if found is not None:
                _assert_same_key(found, request_id, item_order, key)
                cached = found["payload"]
                if isinstance(cached, str):
                    cached = json.loads(cached)
                return cached

        # Expensive axis calculations run outside any database lock/transaction.
        payload = _validated_payload(compute(), key)
        encoded = json.dumps(payload, sort_keys=True, separators=(",", ":"), allow_nan=False)
        with self._engine.begin() as connection:
            _set_tenant(connection, tenant_id)
            _lock_deletion_scope(connection, tenant_id)
            if not _lock_current_input(connection, tenant_id, request_id, item_order, key):
                raise StaleDirectionalCacheWrite(
                    "selection, source, rights or deletion changed during directional computation"
                )
            prior = connection.execute(text(
                "SELECT request_id,item_order,selection_generation,source_sha256,evidence_fingerprint,"
                "map_version,model_revision,embedding_version,address_version,layout_version,formula_version,"
                "period_start_utc,"
                "period_end_utc,payload FROM eidos_directional_sparse_cache "
                "WHERE tenant_id=:tenant AND cache_key=:cache_key FOR UPDATE"
            ), {"tenant": tenant_id, "cache_key": cache_key}).mappings().one_or_none()
            if prior is not None:
                _assert_same_key(prior, request_id, item_order, key)
                prior_payload = prior["payload"]
                if isinstance(prior_payload, str):
                    prior_payload = json.loads(prior_payload)
                if prior_payload != payload:
                    raise DirectionalCacheConflict("same directional key computed different output")
                return prior_payload
            connection.execute(text(
                "INSERT INTO eidos_directional_sparse_cache "
                "(tenant_id,cache_key,request_id,item_order,selection_generation,source_sha256,"
                "evidence_fingerprint,map_version,model_revision,embedding_version,address_version,"
                "layout_version,formula_version,period_start_utc,period_end_utc,payload) VALUES "
                "(:tenant,:cache_key,:request,:item_order,:generation,:source_sha,:evidence_fingerprint,"
                ":map_version,:model_revision,:embedding_version,:address_version,:layout_version,:formula_version,"
                ":period_start,:period_end,"
                "CAST(:payload AS jsonb))"
            ), {
                "tenant": tenant_id,
                "cache_key": cache_key,
                "request": request_id,
                "item_order": item_order,
                "generation": key.selection_generation,
                "source_sha": key.source_sha256,
                "evidence_fingerprint": key.evidence_fingerprint,
                "map_version": key.map_version,
                "model_revision": key.model_revision,
                "embedding_version": key.embedding_version,
                "address_version": key.address_version,
                "layout_version": key.layout_version,
                "formula_version": key.formula_version,
                "period_start": key.period_start_utc,
                "period_end": key.period_end_utc,
                "payload": encoded,
            })
        return payload

    def read(
        self,
        tenant_id: str,
        request_id: str,
        item_order: int,
        key: DirectionalCacheKey,
    ) -> Mapping[str, Any] | None:
        tenant_id = _required_tenant(tenant_id)
        if not isinstance(key, DirectionalCacheKey):
            raise ValueError("directional cache read requires a versioned key")
        cache_key = key.fingerprint(request_id, item_order)
        with self._engine.begin() as connection:
            _set_tenant(connection, tenant_id)
            _lock_deletion_scope(connection, tenant_id)
            if not _lock_current_input(connection, tenant_id, request_id, item_order, key):
                return None
            row = connection.execute(text(
                "SELECT request_id,item_order,selection_generation,source_sha256,evidence_fingerprint,"
                "map_version,model_revision,embedding_version,address_version,layout_version,formula_version,period_start_utc,"
                "period_end_utc,payload FROM eidos_directional_sparse_cache "
                "WHERE tenant_id=:tenant AND cache_key=:cache_key"
            ), {"tenant": tenant_id, "cache_key": cache_key}).mappings().one_or_none()
            if row is None:
                return None
            _assert_same_key(row, request_id, item_order, key)
            payload = row["payload"]
            if isinstance(payload, str):
                payload = json.loads(payload)
            return _validated_payload(payload, key)


def _lock_current_input(
    connection: Any,
    tenant_id: str,
    request_id: str,
    item_order: int,
    key: DirectionalCacheKey,
) -> bool:
    identity = connection.execute(text(
        "SELECT source_id,source_revision FROM eidos_import_request_items "
        "WHERE tenant_id=:tenant AND request_id=:request AND item_order=:item_order"
    ), {"tenant": tenant_id, "request": request_id, "item_order": item_order}).mappings().one_or_none()
    if identity is None:
        return False
    _common._lock_identities(connection, [(
        tenant_id, identity["source_id"], identity["source_revision"],
    )])
    selection = connection.execute(text(
        "SELECT generation FROM eidos_active_import_selections "
        "WHERE tenant_id=:tenant FOR UPDATE"
    ), {"tenant": tenant_id}).scalar_one_or_none()
    if selection != key.selection_generation:
        return False
    row = connection.execute(text(
        "SELECT ref.import_id,item.source_sha256,imp.source_sha256 AS import_source_sha256 "
        "FROM eidos_active_import_selection_refs ref "
        "JOIN eidos_import_request_items item ON item.tenant_id=ref.tenant_id "
        "AND item.request_id=ref.request_id AND item.item_order=ref.item_order "
        "JOIN eidos_imports imp ON imp.tenant_id=ref.tenant_id AND imp.import_id=ref.import_id "
        "JOIN eidos_import_requests req ON req.tenant_id=ref.tenant_id AND req.request_id=ref.request_id "
        "WHERE ref.tenant_id=:tenant AND ref.request_id=:request AND ref.item_order=:item_order "
        "AND req.status IN ('completed','completed_with_errors') AND imp.status='accepted'"
    ), {"tenant": tenant_id, "request": request_id, "item_order": item_order}).mappings().one_or_none()
    if (row is None or row["source_sha256"] != key.source_sha256
            or row["import_source_sha256"] != key.source_sha256):
        return False
    if connection.execute(text(
        "SELECT EXISTS(SELECT 1 FROM eidos_deletion_ledger WHERE tenant_id=:tenant "
        "AND (scope='all_data' OR (scope='file' AND source_sha256=:source_sha)))"
    ), {"tenant": tenant_id, "source_sha": key.source_sha256}).scalar_one():
        return False
    external_ledger = ExternalDeletionLedger.from_environment()
    external_generation = external_ledger.generation(tenant_id)
    if not external_ledger.is_archive_restore_allowed(
        tenant_id,
        archive_digests=[key.source_sha256],
        backup_generation=external_generation,
    ):
        return False
    if connection.execute(text(
        "SELECT EXISTS(SELECT 1 FROM eidos_native_span_rights WHERE tenant_id=:tenant "
        "AND source_sha256=:source_sha AND state='withdrawn')"
    ), {"tenant": tenant_id, "source_sha": key.source_sha256}).scalar_one():
        return False
    evidence_ids = tuple(connection.execute(text(
        "SELECT evidence_id FROM eidos_evidence_spans WHERE tenant_id=:tenant "
        "AND import_id=:import_id ORDER BY evidence_id"
    ), {"tenant": tenant_id, "import_id": row["import_id"]}).scalars().all())
    if evidence_ids != key.evidence_ids:
        return False
    return True


def _assert_same_key(row: Mapping[str, Any], request_id: str, item_order: int,
                     key: DirectionalCacheKey) -> None:
    actual = (
        row["request_id"], row["item_order"], row["selection_generation"], row["source_sha256"],
        row["evidence_fingerprint"], row["map_version"], row["model_revision"],
        row["embedding_version"], row["address_version"], row["layout_version"],
        row["formula_version"], row["period_start_utc"], row["period_end_utc"],
    )
    expected = (
        request_id, item_order, key.selection_generation, key.source_sha256, key.evidence_fingerprint,
        key.map_version, key.model_revision, key.embedding_version, key.address_version,
        key.layout_version, key.formula_version, key.period_start_utc, key.period_end_utc,
    )
    if actual != expected:
        raise DirectionalCacheConflict("directional cache fingerprint has conflicting lineage")


def _validated_payload(value: Any, key: DirectionalCacheKey) -> dict[str, Any]:
    if not isinstance(value, Mapping) or set(value) != {"core_statistics", "sparse_lights"}:
        raise ValueError("directional cache payload needs core statistics and sparse lights")
    core_statistics = value["core_statistics"]
    sparse_lights = value["sparse_lights"]
    if not isinstance(core_statistics, list) or not isinstance(sparse_lights, list):
        raise ValueError("directional cache payload collections must be lists")
    centers: set[str] = set()
    for row in core_statistics:
        if (not isinstance(row, Mapping)
                or set(row) != {"meaning_id", "values", "evidence_ids", "unknown_time_evidence_ids"}
                or not isinstance(row["meaning_id"], str) or not row["meaning_id"].strip()
                or not isinstance(row["values"], list) or len(row["values"]) != 12
                or any(type(number) not in {int, float} or not math.isfinite(number)
                       or not 0 <= number <= 1
                       for number in row["values"])
                or not _sorted_ids(row["evidence_ids"])
                or not set(row["evidence_ids"]).issubset(key.evidence_ids)
                or not _sorted_ids(row["unknown_time_evidence_ids"])
                or not set(row["unknown_time_evidence_ids"]).issubset(row["evidence_ids"])):
            raise ValueError("directional core rows need twelve values and exact time/evidence lineage")
        _meaning_axis(row["meaning_id"])
        if row["meaning_id"] in centers:
            raise ValueError("directional cache core rows must have unique meaning IDs")
        centers.add(row["meaning_id"])
    seen: set[str] = set()
    for row in sparse_lights:
        if (not isinstance(row, Mapping) or set(row) != {"address_id", "display_brightness"}
                or not isinstance(row["address_id"], str)
                or not row["address_id"].startswith(key.address_version + "|")
                or type(row["display_brightness"]) is not int
                or not 1 <= row["display_brightness"] <= 99
                or row["address_id"] in seen):
            raise ValueError("sparse lights need unique versioned addresses and 1-99 brightness")
        prefix, meaning_id, suffix = row["address_id"].split("|", 2)
        source_axis = _meaning_axis(meaning_id)
        if prefix != key.address_version or meaning_id not in centers:
            raise ValueError("sparse address is not an active approved center")
        if suffix != "center":
            target_axis, separator, distance = suffix.partition(":d")
            if (not separator or target_axis not in EXPECTED_AXES or target_axis == source_axis
                    or not distance.isdigit() or not 1 <= int(distance) <= 9):
                raise ValueError("sparse address is outside the approved directional layout")
        seen.add(row["address_id"])
    normalized = json.loads(json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False))
    return normalized


def _lock_deletion_scope(connection: Any, tenant_id: str) -> None:
    connection.execute(text(
        "SELECT pg_advisory_xact_lock(hashtextextended(:key,0))"
    ), {"key": f"eidos-deletion-ledger:{tenant_id}"})


def _set_tenant(connection: Any, tenant_id: str) -> None:
    connection.execute(text("SELECT set_config('eidos.tenant_id',:tenant,true)"), {"tenant": tenant_id})


def _required_tenant(value: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError("tenant is required")
    return value


def _sha256(value: str) -> bool:
    if not isinstance(value, str) or len(value) != 64:
        return False
    try:
        int(value, 16)
    except ValueError:
        return False
    return value == value.lower()


def _sorted_ids(value: Any) -> bool:
    return (isinstance(value, list)
            and all(isinstance(item, str) and bool(item.strip()) for item in value)
            and value == sorted(set(value)))


def _utc(value: datetime) -> datetime:
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("directional cache period requires timezone-aware datetimes")
    return value.astimezone(timezone.utc)
