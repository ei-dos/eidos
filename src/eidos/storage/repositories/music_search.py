"""Compatibility query for exact music preference evidence under the existing rights fences."""
from __future__ import annotations
from collections.abc import Callable, Sequence
from datetime import datetime, timezone
from hashlib import sha256
from typing import Any
from sqlalchemy import text
from eidos.hlm import CATALOG_VERSION, RESOLVER_VERSION
from eidos.pdm.crosswalk import (
    CROSSWALK_VERSION,
    MAP_VERSION,
    MUSIC_PREFERENCE_SLOT,
    OBSERVATION_RULE_VERSION,
)
from eidos.search import EvidenceSearchResult
from eidos.storage.repositories import common as _common
from eidos.storage.repositories.common import (
    _SPAN_SOURCE_RIGHTS_MANIFEST_BY_SHA256,
    SPAN_TO_INDEX_TRANSFORM_VERSION,
    _identified_evidence_search_result,
    _required_request_id,
    _required_tenant,
    _set_tenant,
)


class MusicPreferenceSearchRepository:
    """Internal responsibility composed into the existing repository facade."""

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
        owner_local_rights_provider: Callable[[], Any | None] | None = None,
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
        owner_grant = None
        owner_source_locator = None
        if source_id.startswith("chatgpt-native:"):
            source_rights_sha = _SPAN_SOURCE_RIGHTS_MANIFEST_BY_SHA256.get(source_sha256)
            if owner_local_rights_provider is not None:
                request_meta = self.get_request(tenant_id, request_id)
                owner_item = next((row for row in (request_meta or {}).get("items", [])
                                   if row.get("item_order") == item_order), None)
                owner_source_locator = owner_item.get("source_locator") if owner_item else None
                candidate_grant = owner_local_rights_provider()
                if (candidate_grant is not None and candidate_grant.permits(
                    tenant_id, source_id, source_sha256, "read", request_id=request_id,
                    source_locator=owner_source_locator,
                )):
                    owner_grant = candidate_grant
                    source_rights_sha = candidate_grant.manifest_sha256
            if source_rights_sha is None:
                return None
            if embedding_version is not None:
                if not isinstance(embedding_version, str) or not embedding_version.strip():
                    raise ValueError("embedding_version must be non-empty when provided")
                result = self._search_indexed_native_music_preference_evidence(
                    tenant_id, request_id, item_order, source_id=source_id, source_revision=source_revision,
                    source_sha256=source_sha256, embedding_version=embedding_version,
                    rights_shas=(source_rights_sha,),
                    slot_id=slot_id, expected_result_id=expected_result_id,
                    start_utc=start_utc, end_utc=end_utc,
                )
                if owner_grant is not None:
                    current_grant = owner_local_rights_provider()
                    if (current_grant is None
                            or current_grant.manifest_sha256 != owner_grant.manifest_sha256
                            or not current_grant.permits(
                                tenant_id, source_id, source_sha256, "read", request_id=request_id,
                                source_locator=owner_source_locator,
                            )):
                        return None
                return result
        with self._engine.begin() as connection:
            _set_tenant(connection, tenant_id)
            identities = connection.execute(text(
                "SELECT source_id,source_revision FROM eidos_import_request_items "
                "WHERE tenant_id=:tenant AND request_id=:request"
            ), {"tenant": tenant_id, "request": request_id}).mappings().all()
            if not identities:
                return None
            _common._lock_identities(connection, [(tenant_id, row["source_id"], row["source_revision"]) for row in identities])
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
            _common._lock_identities(connection, [(tenant_id, source_id, source_revision)])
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
