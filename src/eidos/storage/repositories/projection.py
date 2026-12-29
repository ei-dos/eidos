"""Moonphase snapshot persistence and current-selection readback."""
from __future__ import annotations
from collections.abc import Sequence
from contextlib import nullcontext
from datetime import datetime, timezone
from typing import Any
from uuid import UUID
from sqlalchemy import JSON, bindparam, text
from eidos.moonphase import CellState, Snapshot
from eidos.moonphase.geometry import APPROVED_GEOMETRY_VERSION
from eidos.pdm import Unassigned
from eidos.storage.repositories import common as _common
from eidos.storage.repositories.common import (
    SnapshotPersistenceResult,
    _lock_active_snapshot_aliases,
    _required_request_id,
    _required_tenant,
    _set_tenant,
    _snapshot_content,
    _snapshot_native_rights_are_current,
    _snapshot_selection_is_current,
    _snapshot_sha256,
)
from eidos.storage.repositories.pdm_projection import PdmProjectionRepository
from eidos.storage.repositories.snapshot_lineage import SnapshotLineageRepository


class ProjectionRepository(PdmProjectionRepository, SnapshotLineageRepository):
    """Existing repository interface; composed methods retain their original contracts."""

    def persist_moonphase_snapshot(
        self, tenant_id: str, snapshot: Snapshot, request_items: Sequence[tuple[str, int]], *, _connection=None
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
        with (self._engine.begin() if _connection is None else nullcontext(_connection)) as connection:
            _set_tenant(connection, tenant_id)
            identities = connection.execute(text(
                "SELECT source_id,source_revision FROM eidos_import_request_items "
                "WHERE tenant_id=:tenant AND request_id=ANY(:requests)"
            ), {"tenant": tenant_id, "requests": sorted({r for r, _ in aliases})}).mappings().all()
            _common._lock_identities(connection, [(tenant_id, r["source_id"], r["source_revision"]) for r in identities])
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

    def publish_native_batch_snapshot(self, tenant_id, snapshot, request_items, projections, *, expected_generation):
        """Publish selection, PDM state and final snapshot as one transaction."""
        with self._engine.begin() as connection:
            self.set_active_import_selection(tenant_id, request_items, _connection=connection,
                                             _expected_generation=expected_generation)
            for import_id, projection in projections:
                self.persist_pdm_projection(tenant_id, import_id, projection,
                    map_version=snapshot.map_version, crosswalk_version=snapshot.crosswalk_version,
                    _connection=connection)
            return self.persist_moonphase_snapshot(tenant_id, snapshot, request_items, _connection=connection)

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
            _common._lock_identities(connection, [(tenant_id, r["source_id"], r["source_revision"]) for r in identities])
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
        crosswalk_version: str | None = None,
        preferred_crosswalk_versions: tuple[str, ...] | None = None,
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
            if preferred_crosswalk_versions is not None and (crosswalk_version is not None or not preferred_crosswalk_versions or len(set(preferred_crosswalk_versions)) != len(preferred_crosswalk_versions)):
                raise ValueError("invalid crosswalk preference")
            versions = preferred_crosswalk_versions if preferred_crosswalk_versions is not None else (crosswalk_version,)
            for version in versions:
                version_sql = " AND snapshot.crosswalk_version=:crosswalk" if version is not None else ""
                query_params = dict(params, crosswalk=version) if version is not None else params
                matches = connection.execute(text(
                    "SELECT snapshot.stored_snapshot_id FROM eidos_moonphase_snapshots snapshot "
                    "JOIN eidos_moonphase_selection_refs ref ON ref.tenant_id=snapshot.tenant_id "
                    "AND ref.stored_snapshot_id=snapshot.stored_snapshot_id "
                    "WHERE snapshot.tenant_id=:tenant AND snapshot.active_selection_generation=:generation "
                    "AND ref.request_id=:request AND ref.item_order=:item_order AND ref.import_id=:import_id "
                    f"{bounds_sql}{version_sql} ORDER BY snapshot.stored_snapshot_id LIMIT 2"
                ), query_params).scalars().all()
                # Do not fall back to older semantics if the preferred version is ambiguous.
                if matches:
                    return str(matches[0]) if len(matches) == 1 else None
            return None
