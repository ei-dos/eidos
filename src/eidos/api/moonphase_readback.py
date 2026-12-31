"""Readback of current Moonphase selection and rights-fenced evidence lineage.

HTTP route handlers share this verification boundary. Snapshot and source
identities are never returned to callers merely because a stored ID exists.
"""

from __future__ import annotations

from datetime import datetime

from fastapi import FastAPI, HTTPException

from eidos import application
from eidos.api.auth import Principal
from eidos.application.owner_local_rights import (
    current_owner_local_operation_allowed,
    owner_local_grant_provider,
)
from eidos.moonphase import Snapshot
from eidos.moonphase.geometry import APPROVED_GEOMETRY_VERSION
from eidos.pdm.approved_bridge import BRIDGE_CROSSWALK_VERSION
from eidos.pdm.catalog_matching import (
    CATALOG_CROSSWALK_VERSION,
    MULTILINGUAL_SIMILARITY_CROSSWALK_VERSION,
    SEMANTIC_AGGREGATE_CROSSWALK_VERSIONS,
    SEMANTIC_CROSSWALK_VERSION,
    SIMILARITY_CROSSWALK_VERSION,
    SINGLE_SIMILARITY_CROSSWALK_VERSION,
)
from eidos.pdm.meaning_catalog import APPROVED_MAP_VERSION
from eidos.storage import PostgresRepository
from eidos.storage.repositories.common import native_span_source_allowed
from eidos.storage.repositories.snapshot_lineage import SnapshotLineageTarget


# A single ordered read policy avoids independently drifting fallback lists.
_NATIVE_SNAPSHOT_READ_PRIORITY = (
    MULTILINGUAL_SIMILARITY_CROSSWALK_VERSION,
    SIMILARITY_CROSSWALK_VERSION,
    SINGLE_SIMILARITY_CROSSWALK_VERSION,
    SEMANTIC_CROSSWALK_VERSION,
    CATALOG_CROSSWALK_VERSION,
)


def preferred_snapshot_crosswalks(
    source_id: object,
    source_sha256: object,
    synthetic_allowed: bool,
) -> tuple[str, ...] | None:
    """Current approved fixture never reads the historical bridge snapshot."""
    if source_sha256 == application.E92_SOURCE_SHA256:
        return _NATIVE_SNAPSHOT_READ_PRIORITY
    if (
        isinstance(source_id, str)
        and source_id.startswith("chatgpt-native:")
        and not synthetic_allowed
    ):
        return (*_NATIVE_SNAPSHOT_READ_PRIORITY, BRIDGE_CROSSWALK_VERSION)
    return None


class MoonphaseReadback:
    """Resolve current snapshots through the same authorization checks for every view."""

    def __init__(self, app: FastAPI, demo_embedding_version: str) -> None:
        self.app = app
        self.demo_embedding_version = demo_embedding_version

    def snapshot_cells_evidence(
        self,
        repository: PostgresRepository,
        tenant_id: str,
        stored_snapshot_id: str,
        request_id: str,
        item_order: int,
        slot_ids: tuple[str, ...],
        **kwargs: object,
    ) -> dict[str, list[dict[str, object]] | None]:
        bulk_read = getattr(repository, "get_snapshot_cells_evidence", None)
        if not callable(bulk_read):
            raise HTTPException(404, "current Moonphase evidence is unavailable")
        return bulk_read(
            tenant_id,
            stored_snapshot_id,
            request_id,
            item_order,
            slot_ids,
            **kwargs,
        )

    def snapshot_cell_lineages(
        self,
        repository: PostgresRepository,
        tenant_id: str,
        stored_snapshot_id: str,
        request_id: str,
        item_order: int,
        targets: tuple[SnapshotLineageTarget, ...],
    ) -> tuple[dict[str, object] | None, ...]:
        bulk_read = getattr(repository, "get_snapshot_cell_lineages", None)
        if not callable(bulk_read):
            raise HTTPException(404, "current Moonphase lineage is unavailable")
        return bulk_read(
            tenant_id,
            stored_snapshot_id,
            request_id,
            item_order,
            targets,
        )

    def current_owner_local_provider(self):
        return owner_local_grant_provider(
            getattr(self.app.state, "owner_local_rights_config", None),
        )

    def authorized_current_item(
        self,
        principal: Principal,
        repository: PostgresRepository,
        request_id: str,
        item_order: int,
        expected_import_id: str | None = None,
    ) -> dict:
        request_meta = repository.get_request(principal.tenant_id, request_id)
        item = (
            next(
                (
                    row
                    for row in request_meta["items"]
                    if row["item_order"] == item_order
                ),
                None,
            )
            if request_meta is not None
            else None
        )
        if item is None or (
            expected_import_id is not None
            and str(item.get("import_id")) != str(expected_import_id)
        ):
            raise HTTPException(404, "current visible evidence is unavailable")
        source_id, source_revision = item.get("source_id"), item.get("source_revision")
        if not isinstance(source_id, str) or not source_id.startswith(
            "chatgpt-native:"
        ):
            stored = repository.get_request_import(
                principal.tenant_id, request_id, item_order
            )
            if (
                stored is None
                or str(stored["import"].get("import_id")) != str(item.get("import_id"))
                or (
                    expected_import_id is not None
                    and str(stored["import"].get("import_id"))
                    != str(expected_import_id)
                )
            ):
                raise HTTPException(404, "current visible evidence is unavailable")
            return stored
        source_sha256, source_locator = (
            item.get("source_sha256"),
            item.get("source_locator"),
        )
        if not all(
            isinstance(value, str) and value
            for value in (
                source_id,
                source_revision,
                source_sha256,
                source_locator,
            )
        ):
            raise HTTPException(404, "current visible evidence is unavailable")
        rights_bytes = getattr(self.app.state, "synthetic_rights_manifest", None)
        synthetic_allowed = application.is_authorized_native_source(
            rights_bytes,
            {"source_sha256": source_sha256, "source_locator": source_locator},
        ) or native_span_source_allowed(
            rights_bytes, "query", source_sha256, source_locator=source_locator
        )
        owner_provider = self.current_owner_local_provider()
        if not synthetic_allowed and not current_owner_local_operation_allowed(
            owner_provider,
            tenant_id=principal.tenant_id,
            source_id=source_id,
            source_sha256=source_sha256,
            operation="read",
            request_id=request_id,
            source_locator=source_locator,
        ):
            raise HTTPException(404, "current visible evidence is unavailable")
        stored = repository.get_request_import(
            principal.tenant_id, request_id, item_order
        )
        if (
            stored is None
            or (
                expected_import_id is not None
                and str(stored["import"]["import_id"]) != str(expected_import_id)
            )
            or str(stored["import"].get("import_id")) != str(item.get("import_id"))
            or stored.get("request_provenance", {}).get("source_sha256")
            != source_sha256
            or stored.get("request_provenance", {}).get("source_locator")
            != source_locator
            or (
                not synthetic_allowed
                and not current_owner_local_operation_allowed(
                    owner_provider,
                    tenant_id=principal.tenant_id,
                    source_id=source_id,
                    source_sha256=source_sha256,
                    operation="read",
                    request_id=request_id,
                    source_locator=source_locator,
                )
            )
        ):
            raise HTTPException(404, "current visible evidence is unavailable")
        return stored

    def resolve_visible_moonphase_snapshot(
        self,
        principal: Principal,
        repository: PostgresRepository,
        conversation_choice: int,
        selection_generation: int,
        start_utc: datetime | None,
        end_utc: datetime | None,
    ) -> tuple[str, str, int, Snapshot]:
        if not principal.visible_browser_session:
            raise HTTPException(403, "authorized browser selection required")
        if (start_utc is None) != (end_utc is None):
            raise HTTPException(422, "invalid UTC bounds")
        if start_utc is not None and (
            start_utc.utcoffset() is None
            or end_utc is None
            or end_utc.utcoffset() is None
            or end_utc <= start_utc
        ):
            raise HTTPException(422, "invalid UTC bounds")
        selection = repository.get_active_import_selection(principal.tenant_id)
        if (
            selection is None
            or selection.generation != selection_generation
            or conversation_choice > len(selection.aliases)
        ):
            raise HTTPException(404, "current visible selection is unavailable")
        request_id, item_order, selected_import_id = selection.aliases[
            conversation_choice - 1
        ]
        stored = self.authorized_current_item(
            principal,
            repository,
            request_id,
            item_order,
            str(selected_import_id),
        )
        source_id = stored["import"].get("source_id")
        source_sha256 = stored.get("request_provenance", {}).get("source_sha256")
        source_locator = stored.get("request_provenance", {}).get("source_locator")
        rights_bytes = getattr(self.app.state, "synthetic_rights_manifest", None)
        owner_provider = self.current_owner_local_provider()
        synthetic_allowed = application.is_authorized_native_source(
            rights_bytes,
            stored.get("request_provenance"),
        ) or native_span_source_allowed(
            rights_bytes, "query", source_sha256, source_locator=source_locator
        )
        source_revision = stored["import"].get("source_revision")
        stored_snapshot_id = repository.find_current_moonphase_snapshot_id(
            principal.tenant_id,
            request_id,
            item_order,
            str(selected_import_id),
            start_utc=start_utc,
            end_utc=end_utc,
            preferred_crosswalk_versions=preferred_snapshot_crosswalks(
                source_id,
                source_sha256,
                synthetic_allowed,
            ),
        )
        if stored_snapshot_id is None:
            raise HTTPException(404, "current Moonphase snapshot is unavailable")
        snapshot = repository.get_moonphase_snapshot(
            principal.tenant_id,
            stored_snapshot_id,
            request_id,
            item_order,
        )
        if snapshot is None:
            raise HTTPException(404, "current Moonphase snapshot is unavailable")
        if (
            snapshot.map_version == APPROVED_MAP_VERSION
            and snapshot.crosswalk_version
            in {
                BRIDGE_CROSSWALK_VERSION,
                CATALOG_CROSSWALK_VERSION,
                *SEMANTIC_AGGREGATE_CROSSWALK_VERSIONS,
            }
            and snapshot.geometry_version == APPROVED_GEOMETRY_VERSION
        ):
            if not synthetic_allowed and not current_owner_local_operation_allowed(
                owner_provider,
                tenant_id=principal.tenant_id,
                source_id=source_id,
                source_sha256=source_sha256,
                operation="read",
                request_id=request_id,
                source_locator=stored.get("request_provenance", {}).get(
                    "source_locator"
                ),
            ):
                raise HTTPException(404, "current visible evidence is unavailable")
            if snapshot.crosswalk_version in SEMANTIC_AGGREGATE_CROSSWALK_VERSIONS:
                # The aggregated result covers all selected aliases, not just the
                # selected conversation. Recheck each current grant using metadata
                # before summary release; exact source slices are checked on drill-down.
                if principal.pilot_user_session and not synthetic_allowed:
                    current = repository.read_owner_selection_metadata(
                        principal.tenant_id,
                        owner_local_rights_provider=owner_provider,
                    )
                    if (
                        current.generation != selection.generation
                        or current.selected_count != len(selection.aliases)
                        or tuple(
                            (alias.request_id, alias.item_order, alias.import_id)
                            for alias in current.aliases
                        )
                        != selection.aliases
                    ):
                        raise HTTPException(
                            404, "current visible evidence is unavailable"
                        )
                    return stored_snapshot_id, request_id, item_order, snapshot
                for alias_request, alias_order, alias_import in selection.aliases:
                    alias_meta = repository.get_request(
                        principal.tenant_id, alias_request
                    )
                    alias_item = (
                        next(
                            (
                                r
                                for r in alias_meta["items"]
                                if r["item_order"] == alias_order
                            ),
                            None,
                        )
                        if alias_meta
                        else None
                    )
                    if (
                        alias_item is None
                        or str(alias_item.get("import_id")) != str(alias_import)
                        or alias_item.get("item_status") != "accepted"
                    ):
                        raise HTTPException(
                            404, "current visible evidence is unavailable"
                        )
                    alias_synthetic = application.is_authorized_native_source(
                        rights_bytes, alias_item
                    ) or native_span_source_allowed(
                        rights_bytes,
                        "query",
                        alias_item.get("source_sha256"),
                        source_locator=alias_item.get("source_locator"),
                    )
                    if (
                        not alias_synthetic
                        and not current_owner_local_operation_allowed(
                            owner_provider,
                            tenant_id=principal.tenant_id,
                            source_id=alias_item.get("source_id"),
                            source_sha256=alias_item.get("source_sha256"),
                            operation="read",
                            request_id=alias_request,
                            source_locator=alias_item.get("source_locator"),
                        )
                    ):
                        raise HTTPException(
                            404, "current visible evidence is unavailable"
                        )
                return stored_snapshot_id, request_id, item_order, snapshot
            if not synthetic_allowed and not current_owner_local_operation_allowed(
                owner_provider,
                tenant_id=principal.tenant_id,
                source_id=source_id,
                source_sha256=source_sha256,
                operation="read",
                request_id=request_id,
                source_locator=stored.get("request_provenance", {}).get(
                    "source_locator"
                ),
            ):
                raise HTTPException(404, "current visible evidence is unavailable")
            evidence_by_slot = self.snapshot_cells_evidence(
                repository,
                principal.tenant_id,
                stored_snapshot_id,
                request_id,
                item_order,
                tuple(cell.slot_id for cell in snapshot.cell_states),
            )
            for cell in snapshot.cell_states:
                evidence = evidence_by_slot.get(cell.slot_id)
                if not evidence or (
                    cell.evidence_ids
                    and tuple(sorted(item["evidence_id"] for item in evidence))
                    != cell.evidence_ids
                ):
                    raise HTTPException(404, "current visible evidence is unavailable")
            return stored_snapshot_id, request_id, item_order, snapshot
        # The current approved dataset must never expose a historical fixture
        # snapshot, even if a prior version was persisted for that source.
        if (
            stored.get("request_provenance", {}).get("source_sha256")
            == application.E92_SOURCE_SHA256
        ):
            raise HTTPException(404, "current approved projection is unavailable")
        # A snapshot may cover every alias in the active selection, not only
        # the visible conversation. Recheck each native alias and every cell's
        # included spans against the current rights-bound index before exposing
        # any aggregate state.
        for alias_request_id, alias_item_order, alias_import_id in selection.aliases:
            alias_meta = repository.get_request(principal.tenant_id, alias_request_id)
            alias_item = (
                next(
                    (
                        row
                        for row in alias_meta["items"]
                        if row["item_order"] == alias_item_order
                    ),
                    None,
                )
                if alias_meta is not None
                else None
            )
            if (
                alias_meta is None
                or alias_item is None
                or str(alias_item.get("import_id")) != str(alias_import_id)
            ):
                raise HTTPException(404, "current visible selection is unavailable")
            alias_source_id = alias_item.get("source_id")
            if not isinstance(alias_source_id, str) or not alias_source_id.startswith(
                "chatgpt-native:"
            ):
                continue
            alias_revision, alias_sha256 = (
                alias_item.get("source_revision"),
                alias_item.get("source_sha256"),
            )
            alias_locator = alias_item.get("source_locator")
            if (
                not isinstance(alias_revision, str)
                or not isinstance(alias_sha256, str)
                or not isinstance(alias_locator, str)
            ):
                raise HTTPException(404, "current visible evidence is unavailable")
            alias_synthetic_allowed = application.is_authorized_native_source(
                rights_bytes,
                {"source_sha256": alias_sha256, "source_locator": alias_locator},
            ) or native_span_source_allowed(
                rights_bytes, "query", alias_sha256, source_locator=alias_locator
            )
            if (
                not alias_synthetic_allowed
                and not current_owner_local_operation_allowed(
                    owner_provider,
                    tenant_id=principal.tenant_id,
                    source_id=alias_source_id,
                    source_sha256=alias_sha256,
                    operation="read",
                    request_id=alias_request_id,
                    source_locator=alias_locator,
                )
            ):
                raise HTTPException(404, "current visible evidence is unavailable")
            alias_stored = repository.get_request_import(
                principal.tenant_id,
                alias_request_id,
                alias_item_order,
            )
            if (
                alias_stored is None
                or str(alias_stored["import"]["import_id"]) != str(alias_import_id)
                or alias_stored.get("request_provenance", {}).get("source_sha256")
                != alias_sha256
                or alias_stored.get("request_provenance", {}).get("source_locator")
                != alias_locator
            ):
                raise HTTPException(404, "current visible selection is unavailable")
            if (
                not alias_synthetic_allowed
                and not current_owner_local_operation_allowed(
                    owner_provider,
                    tenant_id=principal.tenant_id,
                    source_id=alias_source_id,
                    source_sha256=alias_sha256,
                    operation="read",
                    request_id=alias_request_id,
                    source_locator=alias_locator,
                )
            ):
                raise HTTPException(404, "current visible evidence is unavailable")
            if (
                repository.search_music_preference_evidence(
                    principal.tenant_id,
                    alias_request_id,
                    alias_item_order,
                    source_id=alias_source_id,
                    source_revision=alias_revision,
                    source_sha256=alias_sha256,
                    embedding_version=self.demo_embedding_version,
                    owner_local_rights_provider=owner_provider,
                )
                is None
            ):
                raise HTTPException(404, "current visible evidence is unavailable")
            cell_evidence_by_slot = self.snapshot_cells_evidence(
                repository,
                principal.tenant_id,
                stored_snapshot_id,
                alias_request_id,
                alias_item_order,
                tuple(cell.slot_id for cell in snapshot.cell_states),
            )
            for cell in snapshot.cell_states:
                cell_evidence = cell_evidence_by_slot.get(cell.slot_id)
                indexed = repository.search_music_preference_evidence(
                    principal.tenant_id,
                    alias_request_id,
                    alias_item_order,
                    source_id=alias_source_id,
                    source_revision=alias_revision,
                    source_sha256=alias_sha256,
                    slot_id=cell.slot_id,
                    embedding_version=self.demo_embedding_version,
                    start_utc=snapshot.start_utc,
                    end_utc=snapshot.end_utc,
                    owner_local_rights_provider=owner_provider,
                )
                if cell_evidence is None or indexed is None:
                    raise HTTPException(404, "current visible evidence is unavailable")
                indexed_ids = {span["evidence_id"] for span in indexed.evidence}
                cell_ids = {span["evidence_id"] for span in cell_evidence}
                if indexed_ids != cell_ids:
                    raise HTTPException(404, "current visible evidence is unavailable")
        return stored_snapshot_id, request_id, item_order, snapshot

    def verified_snapshot_events(
        self,
        principal: Principal,
        repository: PostgresRepository,
        stored_snapshot_id: str,
        request_id: str,
        item_order: int,
        snapshot: Snapshot,
        selection_generation: int,
    ) -> tuple[dict[str, object], ...]:
        whole_snapshot = (
            snapshot.crosswalk_version in SEMANTIC_AGGREGATE_CROSSWALK_VERSIONS
        )
        observed: dict[tuple[str, str], dict[str, object]] = {}
        evidence_by_slot = self.snapshot_cells_evidence(
            repository,
            principal.tenant_id,
            stored_snapshot_id,
            request_id,
            item_order,
            tuple(cell.slot_id for cell in snapshot.cell_states),
            **({"all_selected": True} if whole_snapshot else {}),
        )
        targets_by_alias: dict[
            tuple[str, int],
            list[tuple[SnapshotLineageTarget, object, dict[str, object]]],
        ] = {}
        for cell in snapshot.cell_states:
            evidence = evidence_by_slot.get(cell.slot_id)
            if evidence is None or (not evidence and snapshot.status != "no_data"):
                raise HTTPException(404, "current Moonphase lineage is unavailable")
            if (
                cell.evidence_ids
                and tuple(sorted(item["evidence_id"] for item in evidence))
                != cell.evidence_ids
            ):
                raise HTTPException(404, "current Moonphase lineage is unavailable")
            for item in evidence:
                alias = (
                    item.get("request_id", request_id),
                    item.get("item_order", item_order),
                )
                targets_by_alias.setdefault(alias, []).append(
                    (
                        SnapshotLineageTarget(
                            cell.slot_id,
                            item["evidence_id"],
                            item.get("observation_id"),
                        ),
                        cell,
                        item,
                    )
                )
        checked_lineages: list[
            tuple[object, dict[str, object], dict[str, object] | None]
        ] = []
        if whole_snapshot and targets_by_alias:
            # A whole snapshot must share one selection/rights fence, rather than
            # relocking every selected source for each individual alias.
            batch = [
                (request, order, target, cell, item)
                for (request, order), entries in targets_by_alias.items()
                for target, cell, item in entries
            ]
            read_all = getattr(
                repository, "get_snapshot_cell_lineages_for_aliases", None
            )
            if not callable(read_all):
                raise HTTPException(404, "current Moonphase lineage is unavailable")
            lineages = read_all(
                principal.tenant_id,
                stored_snapshot_id,
                tuple(
                    (request, order, target) for request, order, target, _, _ in batch
                ),
            )
            if len(lineages) != len(batch):
                raise HTTPException(404, "current Moonphase lineage is unavailable")
            checked_lineages.extend(
                (cell, item, lineage)
                for (_, _, _, cell, item), lineage in zip(batch, lineages)
            )
        else:
            for (
                alias_request_id,
                alias_item_order,
            ), entries in targets_by_alias.items():
                lineages = self.snapshot_cell_lineages(
                    repository,
                    principal.tenant_id,
                    stored_snapshot_id,
                    alias_request_id,
                    alias_item_order,
                    tuple(target for target, _, _ in entries),
                )
                if len(lineages) != len(entries):
                    raise HTTPException(404, "current Moonphase lineage is unavailable")
                checked_lineages.extend(
                    (cell, item, lineage)
                    for (_, cell, item), lineage in zip(entries, lineages)
                )
        for cell, item, lineage in checked_lineages:
            if not isinstance(lineage, dict):
                raise HTTPException(404, "current Moonphase lineage is unavailable")
            message, pdm, versions = (
                lineage.get("message"),
                lineage.get("pdm"),
                lineage.get("snapshot"),
            )
            if (
                not isinstance(message, dict)
                or not isinstance(pdm, dict)
                or not isinstance(versions, dict)
                or versions.get("active_selection_generation") != selection_generation
                or versions.get("snapshot_id") != snapshot.snapshot_id
                or versions.get("map_version") != snapshot.map_version
                or versions.get("crosswalk_version") != snapshot.crosswalk_version
                or versions.get("geometry_version") != snapshot.geometry_version
                or pdm.get("observation_id") != item.get("observation_id")
                or message.get("source_time_state") != pdm.get("observation_time_state")
                or message.get("source_time_utc") != pdm.get("observation_time_utc")
            ):
                raise HTTPException(404, "current Moonphase lineage is unavailable")
            event = {
                "slot_id": cell.slot_id,
                "observation_id": item["observation_id"],
                "evidence_id": item["evidence_id"],
                "source_time_state": pdm.get("observation_time_state"),
                "source_time_utc": pdm.get("observation_time_utc"),
                "membership_weight": pdm.get("membership_weight"),
                "cosine_similarity": pdm.get("cosine_similarity"),
            }
            key = (cell.slot_id, item["observation_id"])
            prior = observed.get(key)
            if prior is not None and prior != event:
                raise HTTPException(404, "current Moonphase lineage is unavailable")
            observed[key] = event
        return tuple(observed.values())
