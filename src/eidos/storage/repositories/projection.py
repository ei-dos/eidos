"""Internal repository responsibility: Persist and retrieve PDM observations, Moonphase snapshots and exact evidence lineage."""
from __future__ import annotations

from collections.abc import Sequence
from contextlib import nullcontext
from datetime import datetime, timezone
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import JSON, bindparam, text

from eidos.hlm import HLMResolution
from eidos.moonphase import CellState, Snapshot
from eidos.moonphase.geometry import APPROVED_GEOMETRY_VERSION
from eidos.pdm import Membership, Observation, Unassigned, validate_memberships
from eidos.pdm.crosswalk import CROSSWALK_VERSION, MAP_VERSION, CrosswalkProjection
from eidos.storage.evidence import _exact_evidence_slice_matches
from eidos.storage.repositories import common as _common
from eidos.storage.repositories.common import (
    PdmPersistenceResult,
    SnapshotPersistenceResult,
    _lock_active_snapshot_aliases,
    _lock_snapshot_request_aliases,
    _parse_utc,
    _pdm_observation_matches,
    _required_request_id,
    _required_tenant,
    _set_tenant,
    _snapshot_content,
    _snapshot_native_rights_are_current,
    _snapshot_selection_is_current,
    _snapshot_sha256,
    _snapshot_slots,
)


class ProjectionRepository:
    """Method group composed into PostgresRepository; not instantiated separately."""

    def persist_pdm_projection(
        self,
        tenant_id: str,
        import_id: UUID,
        projection: CrosswalkProjection,
        *,
        map_version: str,
        crosswalk_version: str,
        _connection=None,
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

        with (self._engine.begin() if _connection is None else nullcontext(_connection)) as connection:
            _set_tenant(connection, tenant_id)
            identity = connection.execute(text(
                "SELECT source_id,source_revision FROM eidos_imports WHERE tenant_id=:tenant AND import_id=:id"
            ), {"tenant": tenant_id, "id": import_id}).mappings().first()
            if identity is None:
                raise ValueError("projection import is missing or has been deleted")
            _common._lock_identities(connection, [(tenant_id, identity["source_id"], identity["source_revision"])])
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
                    "(tenant_id,import_id,observation_id,observation_row_id,evidence_id,source_message_locator,hlm_resolution_id,observation_version) "
                    "VALUES (:tenant,:import_id,:observation_id,:row_id,:evidence_id,:message_locator,:resolution_id,:observation_version) ON CONFLICT DO NOTHING "
                    "RETURNING observation_row_id"
                ), {"tenant": tenant_id, "import_id": import_id, "observation_id": observation.observation_id,
                    "row_id": row_id, "evidence_id": observation.evidence_id,
                    "observation_version": observation.observation_version,
                    "message_locator": observation.source_message_locator,
                    "resolution_id": observation.hlm_resolution.resolution_id if observation.hlm_resolution else None}).scalar_one_or_none()
                if ref is None:
                    existing_ref = connection.execute(text(
                        "SELECT observation_row_id,evidence_id,source_message_locator,hlm_resolution_id,observation_version FROM eidos_pdm_import_observation_refs "
                        "WHERE tenant_id=:tenant AND import_id=:import_id AND observation_id=:observation_id"
                    ), {"tenant": tenant_id, "import_id": import_id, "observation_id": observation.observation_id}).mappings().one_or_none()
                    if (existing_ref is None or existing_ref["observation_row_id"] != row_id
                        or existing_ref["evidence_id"] != observation.evidence_id
                        or existing_ref["observation_version"] != observation.observation_version
                        or existing_ref["source_message_locator"] != observation.source_message_locator
                        or existing_ref["hlm_resolution_id"] != (observation.hlm_resolution.resolution_id if observation.hlm_resolution else None)):
                        raise ValueError("per-import observation alias conflicts with stored evidence")
                else:
                    replayed = False

            for membership in memberships:
                if membership.observation_id not in row_ids:
                    raise ValueError("membership references an observation outside this projection")
                inserted = connection.execute(text(
                    "INSERT INTO eidos_pdm_memberships (tenant_id,observation_row_id,slot_id,map_version,crosswalk_version,reason,weight,cosine_similarity,model_revision,embedding_version,rule_sha256) "
                    "VALUES (:tenant,:row_id,:slot,:map,:crosswalk,:reason,:weight,:similarity,:model,:embedding,:rule) ON CONFLICT DO NOTHING RETURNING observation_row_id"
                ), {"tenant": tenant_id, "row_id": row_ids[membership.observation_id], "slot": membership.slot_id,
                    "map": membership.map_version, "crosswalk": membership.crosswalk_version,
                    "reason": membership.reason, "weight": float(membership.weight),
                    "similarity": membership.cosine_similarity, "model": membership.model_revision,
                    "embedding": membership.embedding_version, "rule": membership.rule_sha256}).scalar_one_or_none()
                if inserted is None:
                    stored = connection.execute(text(
                        "SELECT reason,weight,cosine_similarity,model_revision,embedding_version,rule_sha256 FROM eidos_pdm_memberships WHERE tenant_id=:tenant AND observation_row_id=:row_id "
                        "AND slot_id=:slot AND map_version=:map AND crosswalk_version=:crosswalk"
                    ), {"tenant": tenant_id, "row_id": row_ids[membership.observation_id], "slot": membership.slot_id,
                        "map": membership.map_version, "crosswalk": membership.crosswalk_version}).mappings().one_or_none()
                    if (stored is None or stored["reason"] != membership.reason or stored["weight"] != float(membership.weight)
                            or any(stored[key] != getattr(membership, key)
                                   for key in ("cosine_similarity", "model_revision", "embedding_version", "rule_sha256"))):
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
            _common._lock_identities(connection, [(tenant_id, identity["source_id"], identity["source_revision"])])
            active = connection.execute(text(
                "SELECT 1 FROM eidos_imports WHERE tenant_id=:tenant AND import_id=:id AND status='accepted'"
            ), {"tenant": tenant_id, "id": import_id}).first()
            if active is None:
                return None
            refs = connection.execute(text(
                "SELECT r.observation_id AS alias_id,r.evidence_id,r.source_message_locator,r.hlm_resolution_id,o.* "
                "FROM eidos_pdm_import_observation_refs r JOIN eidos_pdm_observations o USING(tenant_id,observation_row_id) "
                "WHERE r.tenant_id=:tenant AND r.import_id=:import_id AND ("
                "EXISTS (SELECT 1 FROM eidos_pdm_memberships m WHERE m.tenant_id=r.tenant_id AND m.observation_row_id=r.observation_row_id AND m.map_version=:map AND m.crosswalk_version=:crosswalk) OR "
                "EXISTS (SELECT 1 FROM eidos_pdm_unassigned u WHERE u.tenant_id=r.tenant_id AND u.observation_row_id=r.observation_row_id AND u.map_version=:map AND u.crosswalk_version=:crosswalk)) ORDER BY r.observation_id"
            ), {"tenant": tenant_id, "import_id": import_id, "map": map_version, "crosswalk": crosswalk_version}).mappings().all()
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
                    cosine_similarity=item["cosine_similarity"], model_revision=item["model_revision"],
                    embedding_version=item["embedding_version"], rule_sha256=item["rule_sha256"],
                ) for item in connection.execute(text(
                    "SELECT slot_id,map_version,crosswalk_version,reason,weight,cosine_similarity,model_revision,embedding_version,rule_sha256 FROM eidos_pdm_memberships "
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
