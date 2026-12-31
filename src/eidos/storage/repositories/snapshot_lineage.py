"""Read exact authorized evidence and provenance for stored Moonphase cells."""
from __future__ import annotations
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any
from sqlalchemy import text
from eidos.storage.evidence import _exact_evidence_slice_matches
from eidos.storage.repositories.common import (
    _lock_snapshot_request_aliases,
    _required_request_id,
    _required_tenant,
    _set_tenant,
    _snapshot_native_rights_are_current,
    _snapshot_selection_is_current,
    _snapshot_slots,
)


@dataclass(frozen=True, slots=True)
class SnapshotLineageTarget:
    """One requested cell/evidence lineage within a request item."""

    slot_id: str
    evidence_id: str
    observation_id: str | None = None


class SnapshotLineageRepository:
    """Internal responsibility composed into the existing repository facade."""

    def get_snapshot_cells_evidence(
        self,
        tenant_id: str,
        stored_snapshot_id: str,
        request_id: str,
        item_order: int,
        slot_ids: Sequence[str],
        *,
        all_selected: bool = False,
    ) -> dict[str, list[dict[str, Any]] | None]:
        """Read exact evidence for many cells with one shared authorization preflight."""
        tenant_id = _required_tenant(tenant_id)
        if not isinstance(stored_snapshot_id, str) or not stored_snapshot_id:
            raise ValueError("stored_snapshot_id must be a non-empty string")
        request_id = _required_request_id(request_id)
        if isinstance(item_order, bool) or not isinstance(item_order, int) or item_order < 0:
            raise ValueError("item_order must be a non-negative integer")
        if not isinstance(slot_ids, Sequence) or isinstance(slot_ids, (str, bytes)):
            raise ValueError("slot_ids must be a sequence of distinct non-empty strings")
        slots = tuple(slot_ids)
        if any(not isinstance(slot, str) or not slot for slot in slots) or len(set(slots)) != len(slots):
            raise ValueError("slot_ids must be a sequence of distinct non-empty strings")
        if not slots:
            return {}

        unavailable = {slot: None for slot in slots}
        with self._engine.begin() as connection:
            _set_tenant(connection, tenant_id)
            preflight = _lock_snapshot_request_aliases(
                connection, tenant_id, stored_snapshot_id, request_id, item_order
            )
            if preflight is None:
                return unavailable
            refs, selected_import_id = preflight
            snapshot = connection.execute(text(
                "SELECT map_version,crosswalk_version,geometry_version,active_selection_generation "
                "FROM eidos_moonphase_snapshots "
                "WHERE tenant_id=:tenant AND stored_snapshot_id=:id FOR SHARE"
            ), {"tenant": tenant_id, "id": stored_snapshot_id}).mappings().one_or_none()
            geometry_slots = None if snapshot is None else _snapshot_slots(snapshot)
            if (
                snapshot is None
                or geometry_slots is None
                or not _snapshot_selection_is_current(connection, tenant_id, snapshot, refs)
                or not _snapshot_native_rights_are_current(connection, tenant_id, stored_snapshot_id)
            ):
                return unavailable

            requested_cells = tuple(slot for slot in slots if slot in geometry_slots)
            if not requested_cells:
                return unavailable
            results: dict[str, list[dict[str, Any]] | None] = {
                slot: [] if slot in geometry_slots else None for slot in slots
            }

            active_import_ids = [ref["import_id"] for ref in refs]
            alias_join = "cell_ref.import_id" if all_selected else ":selected_import"
            rows = connection.execute(text(
                "SELECT cell_ref.slot_id,cell_ref.observation_id,cell_ref.import_id AS cell_import_id, "
                "cell_alias.observation_row_id AS cell_observation_row_id, "
                "selected_alias.observation_row_id AS selected_observation_row_id,selected_alias.evidence_id, "
                "o.source_id,o.source_revision,o.source_message_id,o.content_part_id,o.source_role, "
                "o.evidence_start,o.evidence_end,o.evidence_sha256_utf8, "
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
                f"AND selected_alias.import_id={alias_join} AND selected_alias.observation_id=cell_ref.observation_id "
                "AND selected_alias.observation_row_id=cell_alias.observation_row_id "
                "LEFT JOIN eidos_pdm_observations o ON o.tenant_id=cell_alias.tenant_id "
                "AND o.observation_row_id=cell_alias.observation_row_id "
                "LEFT JOIN eidos_pdm_memberships membership ON membership.tenant_id=cell_alias.tenant_id "
                "AND membership.observation_row_id=cell_alias.observation_row_id "
                "AND membership.slot_id=cell_ref.slot_id "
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
                "AND cell_ref.slot_id=ANY(:slots) AND cell_ref.import_id=ANY(:active_import_ids) "
                "ORDER BY cell_ref.slot_id,cell_ref.observation_id"
            ), {
                "tenant": tenant_id,
                "snapshot_id": stored_snapshot_id,
                "slots": list(requested_cells),
                "selected_import": selected_import_id,
                "active_import_ids": active_import_ids,
                "map_version": snapshot["map_version"],
                "crosswalk_version": snapshot["crosswalk_version"],
            }).mappings().all()

            refs_by_import = {}
            for ref in refs:
                refs_by_import.setdefault(str(ref["import_id"]), (ref["request_id"], ref["item_order"]))
            for row in rows:
                slot_id = row["slot_id"]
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
                if not _exact_evidence_slice_matches(row):
                    raise ValueError("stored cell evidence failed exact slice/digest validation")
                evidence = {
                    "observation_id": row["observation_id"],
                    "evidence_id": row["evidence_id"],
                    "source_message_id": row["source_message_id"],
                    "source_role": row["source_role"],
                    "content_part_id": row["content_part_id"],
                    "start_offset": row["start_offset"],
                    "end_offset": row["end_offset"],
                    "text_sha256": row["text_sha256"],
                    "exact_text": row["exact_text"],
                }
                if all_selected:
                    owner_alias = refs_by_import.get(str(row["cell_import_id"]))
                    if owner_alias is None:
                        raise ValueError("cell source is outside snapshot selection")
                    evidence.update(request_id=owner_alias[0], item_order=owner_alias[1])
                results[slot_id].append(evidence)
            return results

    def get_snapshot_cell_evidence(
        self,
        tenant_id: str,
        stored_snapshot_id: str,
        request_id: str,
        item_order: int,
        slot_id: str,
        *, all_selected: bool = False,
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

            alias_join = "cell_ref.import_id" if all_selected else ":selected_import"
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
                f"AND selected_alias.import_id={alias_join} AND selected_alias.observation_id=cell_ref.observation_id "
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
            refs_by_import = {}
            for ref in refs:
                refs_by_import.setdefault(str(ref["import_id"]), (ref["request_id"], ref["item_order"]))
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
                if all_selected:
                    owner_alias = refs_by_import.get(str(row["cell_import_id"]))
                    if owner_alias is None:
                        raise ValueError("cell source is outside snapshot selection")
                    evidence[-1].update(request_id=owner_alias[0], item_order=owner_alias[1])
            return evidence

    def get_snapshot_cell_lineages(
        self,
        tenant_id: str,
        stored_snapshot_id: str,
        request_id: str,
        item_order: int,
        targets: Sequence[SnapshotLineageTarget],
    ) -> tuple[dict[str, Any] | None, ...]:
        """Read lineages within one request/item through the shared snapshot read."""
        tenant_id = _required_tenant(tenant_id)
        if not isinstance(stored_snapshot_id, str) or not stored_snapshot_id:
            raise ValueError("stored_snapshot_id must be a non-empty string")
        request_id = _required_request_id(request_id)
        if isinstance(item_order, bool) or not isinstance(item_order, int) or item_order < 0:
            raise ValueError("item_order must be a non-negative integer")
        if not isinstance(targets, Sequence) or isinstance(targets, (str, bytes)):
            raise ValueError("targets must be a sequence of SnapshotLineageTarget values")
        if any(not isinstance(target, SnapshotLineageTarget) for target in targets):
            raise ValueError("targets must be a sequence of SnapshotLineageTarget values")
        if not targets:
            return ()
        return self.get_snapshot_cell_lineages_for_aliases(
            tenant_id, stored_snapshot_id, tuple((request_id, item_order, target) for target in targets),
        )

    def get_snapshot_cell_lineages_for_aliases(
        self,
        tenant_id: str,
        stored_snapshot_id: str,
        targets: Sequence[tuple[str, int, SnapshotLineageTarget]],
    ) -> tuple[dict[str, Any] | None, ...]:
        """Read a whole snapshot's lineages with one transaction and authorization fence."""
        tenant_id = _required_tenant(tenant_id)
        if not isinstance(stored_snapshot_id, str) or not stored_snapshot_id:
            raise ValueError("stored_snapshot_id must be a non-empty string")
        if not isinstance(targets, Sequence) or isinstance(targets, (str, bytes)):
            raise ValueError("targets must be a sequence")
        for request, order, target in targets:
            _required_request_id(request)
            if isinstance(order, bool) or not isinstance(order, int) or order < 0 or not isinstance(target, SnapshotLineageTarget):
                raise ValueError("invalid alias lineage target")
        if not targets:
            return ()
        results: list[dict[str, Any] | None] = [None] * len(targets)

        with self._engine.begin() as connection:
            _set_tenant(connection, tenant_id)
            preflight = _lock_snapshot_request_aliases(
                connection, tenant_id, stored_snapshot_id, targets[0][0], targets[0][1]
            )
            if preflight is None:
                return tuple(results)
            refs, _ = preflight
            imports_by_alias = {(ref["request_id"], ref["item_order"]): ref["import_id"] for ref in refs}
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
                return tuple(results)
            geometry_slots = _snapshot_slots(snapshot)
            if geometry_slots is None:
                return tuple(results)
            valid_targets = [
                (index, request, order, target) for index, (request, order, target) in enumerate(targets)
                if (request, order) in imports_by_alias and isinstance(target.slot_id, str) and target.slot_id in geometry_slots
                and isinstance(target.evidence_id, str) and target.evidence_id.strip()
                and (target.observation_id is None or (
                    isinstance(target.observation_id, str) and target.observation_id.strip()
                ))
            ]
            if not valid_targets:
                return tuple(results)

            params: dict[str, Any] = {
                "tenant": tenant_id,
                "snapshot_id": stored_snapshot_id,
                "active_import_ids": [row["import_id"] for row in refs],
                "map_version": snapshot["map_version"],
                "crosswalk_version": snapshot["crosswalk_version"],
                "indices": [index for index, _, _, _ in valid_targets],
                "requests": [request for _, request, _, _ in valid_targets],
                "orders": [order for _, _, order, _ in valid_targets],
                "imports": [imports_by_alias[request, order] for _, request, order, _ in valid_targets],
                "slots": [target.slot_id for _, _, _, target in valid_targets],
                "evidence": [target.evidence_id for _, _, _, target in valid_targets],
                "observations": [target.observation_id for _, _, _, target in valid_targets],
            }
            rows = connection.execute(text(
                "WITH targets AS (SELECT * FROM unnest("
                "CAST(:indices AS integer[]),CAST(:requests AS text[]),CAST(:orders AS integer[]),"
                "CAST(:imports AS uuid[]),CAST(:slots AS text[]),CAST(:evidence AS text[]),"
                "CAST(:observations AS text[])) AS t(target_index,request_id,item_order,import_id,slot_id,evidence_id,observation_id))"
                " SELECT targets.target_index,req.request_id,req.status AS request_status,"
                "item.item_order,item.import_id AS item_import_id,item.import_intent AS item_intent,"
                "item.source_id AS item_source_id,item.source_revision AS item_source_revision,"
                "item.source_sha256 AS item_source_sha256,item.identity_sha256 AS item_identity_sha256,"
                "item.source_locator AS item_source_locator,item.contract_version AS item_contract_version,"
                "item.parser_version AS item_parser_version,i.import_id,i.status AS import_status,i.import_intent,"
                "i.source_kind,i.source_id,i.source_revision,i.source_sha256,i.identity_sha256,"
                "i.contract_version,i.parser_version,selected_alias.observation_id,"
                "selected_alias.evidence_id AS alias_evidence_id,selected_alias.source_message_locator,"
                "selected_alias.hlm_resolution_id,o.observation_version,o.observation_type,"
                "o.source_id AS observation_source_id,o.source_revision AS observation_source_revision,"
                "o.source_message_id AS observation_message_id,o.content_part_id AS observation_part_id,"
                "o.source_role AS observation_role,o.evidence_start AS observation_start,"
                "o.evidence_end AS observation_end,o.evidence_sha256_utf8 AS observation_digest,"
                "o.source_time_state AS observation_time_state,o.source_time_original AS observation_time_original,"
                "o.source_time_zone AS observation_time_zone,o.source_time_utc AS observation_time_utc,"
                "o.hlm_catalog_version,o.hlm_resolver_version,o.hlm_decision,o.hlm_concept_id,"
                "o.hlm_candidate_ids,o.hlm_reason_code,membership.slot_id AS membership_slot_id,"
                "membership.map_version,membership.crosswalk_version,membership.reason AS membership_reason,"
                "membership.weight,membership.cosine_similarity,membership.model_revision,"
                "membership.embedding_version,membership.rule_sha256,e.evidence_id,"
                "e.source_message_id AS evidence_message_id,e.source_role AS evidence_role,"
                "e.content_part_id AS evidence_part_id,e.start_offset,e.end_offset,e.exact_text,e.text_sha256,"
                "msg.source_message_id AS message_source_id,msg.message_order,msg.role AS message_role,msg.locator,"
                "msg.source_time_state,msg.source_time_original,msg.source_time_zone,msg.source_time_utc,"
                "part.content_part_id AS part_id,part.part_type,part.text_content,"
                "snapshot.stored_snapshot_id,snapshot.content_snapshot_id,snapshot.active_selection_generation,"
                "snapshot.selection_version,snapshot.observation_rule_versions,"
                "snapshot.map_version AS snapshot_map_version,"
                "snapshot.crosswalk_version AS snapshot_crosswalk_version,snapshot.formula_version,snapshot.geometry_version "
                "FROM targets JOIN eidos_pdm_import_observation_refs selected_alias "
                "ON selected_alias.tenant_id=:tenant AND selected_alias.import_id=targets.import_id "
                "AND selected_alias.evidence_id=targets.evidence_id "
                "AND (targets.observation_id IS NULL OR targets.observation_id=selected_alias.observation_id) "
                "JOIN eidos_pdm_observations o ON o.tenant_id=selected_alias.tenant_id "
                "AND o.observation_row_id=selected_alias.observation_row_id "
                "JOIN eidos_pdm_memberships membership ON membership.tenant_id=o.tenant_id "
                "AND membership.observation_row_id=o.observation_row_id AND membership.slot_id=targets.slot_id "
                "AND membership.map_version=:map_version AND membership.crosswalk_version=:crosswalk_version "
                "AND membership.weight>0 "
                "JOIN eidos_evidence_spans e ON e.tenant_id=selected_alias.tenant_id "
                "AND e.import_id=selected_alias.import_id AND e.evidence_id=selected_alias.evidence_id "
                "JOIN eidos_messages msg ON msg.tenant_id=e.tenant_id AND msg.import_id=e.import_id "
                "AND msg.source_message_id=e.source_message_id "
                "JOIN eidos_content_parts part ON part.tenant_id=e.tenant_id AND part.import_id=e.import_id "
                "AND part.source_message_id=e.source_message_id AND part.content_part_id=e.content_part_id "
                "JOIN eidos_imports i ON i.tenant_id=selected_alias.tenant_id AND i.import_id=selected_alias.import_id "
                "JOIN eidos_import_request_items item ON item.tenant_id=selected_alias.tenant_id "
                "AND item.request_id=targets.request_id AND item.item_order=targets.item_order "
                "AND item.import_id=selected_alias.import_id "
                "JOIN eidos_import_requests req ON req.tenant_id=item.tenant_id AND req.request_id=item.request_id "
                "JOIN eidos_moonphase_snapshots snapshot ON snapshot.tenant_id=selected_alias.tenant_id "
                "AND snapshot.stored_snapshot_id=:snapshot_id "
                "WHERE membership.map_version=snapshot.map_version "
                "AND membership.crosswalk_version=snapshot.crosswalk_version "
                "AND EXISTS (SELECT 1 FROM eidos_moonphase_cell_observations cell_ref "
                "JOIN eidos_pdm_import_observation_refs cell_alias ON cell_alias.tenant_id=cell_ref.tenant_id "
                "AND cell_alias.import_id=cell_ref.import_id AND cell_alias.observation_id=cell_ref.observation_id "
                "WHERE cell_ref.tenant_id=:tenant AND cell_ref.stored_snapshot_id=:snapshot_id "
                "AND cell_ref.slot_id=targets.slot_id AND cell_ref.import_id=ANY(:active_import_ids) "
                "AND cell_ref.observation_id=selected_alias.observation_id "
                "AND cell_alias.observation_row_id=selected_alias.observation_row_id "
                "AND cell_alias.evidence_id=selected_alias.evidence_id "
                "AND cell_alias.source_message_locator=selected_alias.source_message_locator "
                "AND cell_alias.hlm_resolution_id IS NOT DISTINCT FROM selected_alias.hlm_resolution_id) "
                "ORDER BY targets.target_index"
            ), params).mappings().all()
            grouped: dict[int, list[Any]] = {}
            for row in rows:
                grouped.setdefault(row["target_index"], []).append(row)
            for index, request, order, target in valid_targets:
                target_rows = grouped.get(index, [])
                if len(target_rows) == 1:
                    results[index] = _snapshot_lineage_result(
                        target_rows[0], snapshot, refs, imports_by_alias[request, order], target.slot_id,
                    )
            return tuple(results)

    def get_snapshot_cell_lineage(
        self,
        tenant_id: str,
        stored_snapshot_id: str,
        request_id: str,
        item_order: int,
        slot_id: str,
        evidence_id: str,
        *,
        observation_id: str | None = None,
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
        if observation_id is not None and (
            not isinstance(observation_id, str) or not observation_id.strip()
        ):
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
            observation_filter = (
                "AND selected_alias.observation_id=:observation_id "
                if observation_id is not None else ""
            )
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
                "membership.cosine_similarity,membership.model_revision,membership.embedding_version,membership.rule_sha256,"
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
                f"{observation_filter}"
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
                **({"observation_id": observation_id} if observation_id is not None else {}),
                "slot": slot_id,
                "map_version": snapshot["map_version"],
                "crosswalk_version": snapshot["crosswalk_version"],
            }).mappings().all()
            if len(rows) != 1:
                return None
            return _snapshot_lineage_result(rows[0], snapshot, refs, selected_import_id, slot_id)


def _snapshot_lineage_result(row, snapshot, refs, selected_import_id, slot_id):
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
            "cosine_similarity": row["cosine_similarity"],
            "model_revision": row["model_revision"],
            "embedding_version": row["embedding_version"],
            "rule_sha256": row["rule_sha256"],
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
