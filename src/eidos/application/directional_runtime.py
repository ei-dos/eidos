"""Read the selected, period-bound EIDOS directional cache without model work."""
from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Literal

from eidos.hlm.embedding import EMBEDDING_VERSION, MODEL_REVISION
from eidos.moonphase.directional import ADDRESS_VERSION, FORMULA_VERSION, LAYOUT_VERSION
from eidos.moonphase.directional_stats import SparseLight
from eidos.pdm.meaning_catalog import APPROVED_MAP_VERSION
from eidos.storage.directional_cache import DirectionalCacheKey, DirectionalSparseCache


@dataclass(frozen=True, slots=True)
class CurrentDirectionalSparse:
    selection_generation: int
    start_utc: datetime
    end_utc: datetime
    status: Literal["ready", "empty"]
    map_version: str
    model_revision: str
    embedding_version: str
    address_version: str
    layout_version: str
    formula_version: str
    lights: tuple[SparseLight, ...]


def read_current_directional_sparse(
    cache: DirectionalSparseCache,
    *,
    tenant_id: str,
    request_id: str,
    item_order: int,
    selection_generation: int,
    source_sha256: str,
    evidence_ids: tuple[str, ...],
    map_version: str,
    start_utc: datetime,
    end_utc: datetime,
) -> CurrentDirectionalSparse | None:
    """Read one cache entry whose key is derived from current server state.

    This function never embeds text or computes HLM/PDM output. The storage
    read rechecks active selection, source evidence, rights and deletion fences.
    """
    if map_version != APPROVED_MAP_VERSION:
        raise ValueError("directional cache map is not the approved map")
    key = DirectionalCacheKey(
        selection_generation=selection_generation,
        source_sha256=source_sha256,
        evidence_ids=evidence_ids,
        map_version=map_version,
        model_revision=MODEL_REVISION,
        embedding_version=EMBEDDING_VERSION,
        address_version=ADDRESS_VERSION,
        layout_version=LAYOUT_VERSION,
        formula_version=FORMULA_VERSION,
        period_start_utc=start_utc,
        period_end_utc=end_utc,
    )
    payload = cache.read(tenant_id, request_id, item_order, key)
    if payload is None:
        return None
    if (not isinstance(payload, Mapping)
            or set(payload) != {"core_statistics", "sparse_lights"}
            or not isinstance(payload["core_statistics"], list)
            or not isinstance(payload["sparse_lights"], list)):
        raise ValueError("directional cache payload is invalid")
    lights: list[SparseLight] = []
    for row in payload["sparse_lights"]:
        if (not isinstance(row, Mapping)
                or set(row) != {"address_id", "display_brightness"}):
            raise ValueError("directional cache light is invalid")
        lights.append(SparseLight(row["address_id"], row["display_brightness"]))
    if len({light.address_id for light in lights}) != len(lights):
        raise ValueError("directional cache lights are duplicated")
    return CurrentDirectionalSparse(
        selection_generation=key.selection_generation,
        start_utc=key.period_start_utc,
        end_utc=key.period_end_utc,
        status="ready" if lights else "empty",
        map_version=key.map_version,
        model_revision=key.model_revision,
        embedding_version=key.embedding_version,
        address_version=key.address_version,
        layout_version=key.layout_version,
        formula_version=key.formula_version,
        lights=tuple(lights),
    )
