"""Persist and retrieve PDM observation projections."""
from __future__ import annotations
from contextlib import nullcontext
from uuid import UUID, uuid4
from sqlalchemy import JSON, bindparam, text
from eidos.hlm import HLMResolution
from eidos.pdm import Membership, Observation, Unassigned, validate_memberships
from eidos.pdm.crosswalk import CROSSWALK_VERSION, MAP_VERSION, CrosswalkProjection
from eidos.storage.repositories import common as _common
from eidos.storage.repositories.common import (
    PdmPersistenceResult,
    _parse_utc,
    _pdm_observation_matches,
    _required_tenant,
    _set_tenant,
)


class PdmProjectionRepository:
    """Internal responsibility composed into the existing repository facade."""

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
