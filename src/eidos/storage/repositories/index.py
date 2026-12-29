"""Evidence indexing, rights withdrawal and generic scoped search."""
from __future__ import annotations
from collections.abc import Callable, Sequence
import json
import re
from datetime import datetime, timezone
from hashlib import sha256
from typing import Any
from uuid import NAMESPACE_URL, UUID, uuid5
from sqlalchemy import text
from eidos.search import (
    LOCAL_LEXICAL_HASH_VERSION,
    KeywordVectorFusionResult,
    SpanIndexMatch,
    _query_lexical_terms,
    _local_lexical_hash_vector,
    fuse_keyword_vector_evidence,
)
from eidos.storage.repositories import common as _common
from eidos.storage.repositories.common import (
    _SPAN_SOURCE_RIGHTS_MANIFEST_BY_SHA256,
    SPAN_TO_INDEX_TRANSFORM_VERSION,
    SpanIndexWrite,
    SpanRightsWithdrawal,
    _required_request_id,
    _required_tenant,
    _set_tenant,
    _valid_index_evidence,
    _validate_native_span_rights,
    _validated_span_vector,
)
from eidos.storage.repositories.music_search import MusicPreferenceSearchRepository


class EvidenceIndexRepository(MusicPreferenceSearchRepository):
    """Existing repository interface; composed methods retain their original contracts."""

    def native_span_source_withdrawn(self, tenant_id: str, source_sha256: str) -> bool:
        """Fail closed for a selected source whose span rights were withdrawn."""
        with self._engine.begin() as connection:
            _set_tenant(connection, tenant_id)
            return connection.execute(text(
                "SELECT 1 FROM eidos_native_span_rights "
                "WHERE tenant_id=:tenant AND source_sha256=:source AND state='withdrawn' LIMIT 1"
            ), {"tenant": tenant_id, "source": source_sha256}).first() is not None

    def current_owner_local_selection_read_allowed(
        self, tenant_id, request_id, item_order, *, selection_generation,
        owner_local_rights_provider,
    ) -> bool:
        """Authorize one selected accepted alias without requiring any index hit."""
        provider = owner_local_rights_provider
        grant = provider() if provider is not None else None
        if grant is None:
            return False
        with self._engine.begin() as connection:
            _set_tenant(connection, tenant_id)
            source = connection.execute(text(
                "SELECT ri.source_id, ri.source_sha256, ri.source_locator "
                "FROM eidos_import_request_items ri JOIN eidos_import_requests r USING(tenant_id,request_id) "
                "JOIN eidos_imports i ON i.tenant_id=ri.tenant_id AND i.import_id=ri.import_id "
                "JOIN eidos_active_import_selections sel ON sel.tenant_id=ri.tenant_id "
                "JOIN eidos_active_import_selection_refs ar ON ar.tenant_id=ri.tenant_id "
                "AND ar.request_id=ri.request_id AND ar.item_order=ri.item_order AND ar.import_id=ri.import_id "
                "WHERE ri.tenant_id=:tenant AND ri.request_id=:request AND ri.item_order=:order "
                "AND sel.generation=:generation AND i.status='accepted' "
                "AND i.source_id=ri.source_id AND i.source_revision=ri.source_revision "
                # Exact file provenance belongs to the alias, while the canonical
                # import identity may be shared by overlapping export files.
                "AND i.source_kind='person_provided' AND i.identity_sha256=ri.identity_sha256 "
                "AND r.status IN ('completed','completed_with_errors') "
                "AND NOT EXISTS (SELECT 1 FROM eidos_native_span_rights nr "
                "WHERE nr.tenant_id=ri.tenant_id AND nr.source_sha256=ri.source_sha256 "
                "AND nr.state='withdrawn') FOR SHARE OF sel,i"
            ), {"tenant":tenant_id,"request":request_id,"order":item_order,
                "generation":selection_generation}).mappings().one_or_none()
            if source is None:
                return False
            current = provider()
            return bool(current is not None and current.manifest_sha256 == grant.manifest_sha256
                        and current.permits(tenant_id,source["source_id"],source["source_sha256"],
                            "read",request_id=request_id,source_locator=source["source_locator"]))

    def read_owner_projection_vectors(self,tenant_id,request_id,item_order,*,embedding_version,expected_hashes,owner_local_rights_provider):
        """Return exact current-grant vectors, or None if alias cannot be cached.

        The application has already validated the exact source spans. No raw
        text enters this read; the index FK, source hash, and digest are checked.
        """
        from eidos.hlm.embedding import validated_embedding
        provider=owner_local_rights_provider; grant=provider() if provider is not None else None
        if grant is None: return None
        with self._engine.begin() as connection:
            _set_tenant(connection,tenant_id)
            source=connection.execute(text("SELECT ri.source_id,ri.source_sha256,ri.source_locator,ri.import_id,sel.generation "
                "FROM eidos_import_request_items ri JOIN eidos_import_requests r USING(tenant_id,request_id) "
                "JOIN eidos_imports i ON i.tenant_id=ri.tenant_id AND i.import_id=ri.import_id "
                "JOIN eidos_active_import_selections sel ON sel.tenant_id=ri.tenant_id "
                "JOIN eidos_active_import_selection_refs ar ON ar.tenant_id=ri.tenant_id AND ar.request_id=ri.request_id AND ar.item_order=ri.item_order AND ar.import_id=ri.import_id "
                "WHERE ri.tenant_id=:tenant AND ri.request_id=:request AND ri.item_order=:order AND i.status='accepted' AND r.status IN ('completed','completed_with_errors') FOR SHARE OF sel"),
                {'tenant':tenant_id,'request':request_id,'order':item_order}).mappings().one_or_none()
            if source is None or not grant.permits(tenant_id,source['source_id'],source['source_sha256'],'index',request_id=request_id,source_locator=source['source_locator']): return None
            if connection.execute(text("SELECT 1 FROM eidos_native_span_rights WHERE tenant_id=:tenant AND source_sha256=:source AND state='withdrawn'"),{'tenant':tenant_id,'source':source['source_sha256']}).first(): return None
            if not expected_hashes: return {}
            rows=connection.execute(text("SELECT x.evidence_id,e.text_sha256,x.embedding::text AS vector FROM eidos_native_span_index x "
                "JOIN eidos_evidence_spans e ON e.tenant_id=x.tenant_id AND e.import_id=x.import_id AND e.evidence_id=x.evidence_id AND e.source_message_id=x.source_message_id "
                "JOIN eidos_native_span_rights r ON r.tenant_id=x.tenant_id AND r.source_sha256=x.source_sha256 AND r.rights_manifest_sha256=x.rights_manifest_sha256 AND r.state='active' "
                "WHERE x.tenant_id=:tenant AND x.request_id=:request AND x.item_order=:order AND x.import_id=:import_id AND x.source_sha256=:source AND x.source_locator=:locator AND x.selection_generation=:generation AND x.embedding_version=:version AND x.span_transform_version=:transform AND x.rights_manifest_sha256=:rights AND e.source_role='user' AND x.evidence_id=ANY(:ids)"),
                {'tenant':tenant_id,'request':request_id,'order':item_order,'import_id':source['import_id'],'source':source['source_sha256'],'locator':source['source_locator'],'generation':source['generation'],'version':embedding_version,'transform':SPAN_TO_INDEX_TRANSFORM_VERSION,'rights':grant.manifest_sha256,'ids':list(expected_hashes)}).mappings().all()
            fresh=provider()
            if fresh is None or fresh.manifest_sha256!=grant.manifest_sha256 or not fresh.permits(tenant_id,source['source_id'],source['source_sha256'],'index',request_id=request_id,source_locator=source['source_locator']): raise LookupError("owner-local cache rights changed")
            return {r['evidence_id']:validated_embedding(json.loads(r['vector'])) for r in rows if expected_hashes.get(r['evidence_id'])==r['text_sha256']}

    def index_evidence_span(
        self, tenant_id: str, request_id: str, item_order: int, evidence_id: str, *,
        embedding_version: str, vector: Sequence[float] | Callable[[], Sequence[float]],
        rights_manifest_bytes: bytes | None,
        span_transform_version: str = SPAN_TO_INDEX_TRANSFORM_VERSION,
        owner_local_rights_provider: Callable[[], Any | None] | None = None,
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
        static_rights: tuple[str, tuple[str, ...]] | None = None
        if rights_manifest_bytes is not None:
            try:
                static_rights = _validate_native_span_rights(rights_manifest_bytes, "index")
            except ValueError:
                if owner_local_rights_provider is None:
                    raise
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
            _common._lock_identities(connection, [(tenant_id, identity["source_id"], identity["source_revision"])])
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
            static_allowed = (
                static_rights is not None and item["source_sha256"] in static_rights[1]
            )
            owner_grant = (
                owner_local_rights_provider() if owner_local_rights_provider is not None else None
            )
            owner_allowed = bool(
                owner_grant is not None
                and owner_grant.permits(
                    tenant_id, identity["source_id"], item["source_sha256"], "index",
                    request_id=request_id, source_locator=item["source_locator"],
                )
            )
            if active is None or not (static_allowed or owner_allowed):
                raise ValueError("span index source is not authorized and currently selected")
            rights_sha = static_rights[0] if static_allowed else owner_grant.manifest_sha256
            if owner_allowed and not static_allowed:
                current_grant = owner_local_rights_provider()
                if (current_grant is None or current_grant.manifest_sha256 != rights_sha
                        or not current_grant.permits(
                            tenant_id, identity["source_id"], item["source_sha256"], "index",
                            request_id=request_id, source_locator=item["source_locator"],
                        )):
                    raise ValueError("owner-local rights changed before indexing")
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
            if owner_allowed and not static_allowed:
                current_grant = owner_local_rights_provider()
                if (current_grant is None or current_grant.manifest_sha256 != rights_sha
                        or not current_grant.permits(
                            tenant_id, identity["source_id"], item["source_sha256"], "index",
                            request_id=request_id, source_locator=item["source_locator"],
                        )):
                    raise ValueError("owner-local rights changed before indexing")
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
        rights_manifest_bytes: bytes | None, span_transform_version: str = SPAN_TO_INDEX_TRANSFORM_VERSION,
        limit: int = 10, request_id: str | None = None, item_order: int | None = None,
        start_utc: datetime | None = None, end_utc: datetime | None = None,
        lexical_terms: Sequence[str] = (),
        lexical_only: bool = False,
        owner_local_rights_provider: Callable[[], Any | None] | None = None,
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
        if (start_utc is None) != (end_utc is None):
            raise ValueError("start_utc and end_utc must be provided together")
        if (isinstance(lexical_terms, (str, bytes))
                or not isinstance(lexical_terms, Sequence)
                or any(not isinstance(term, str) or not re.fullmatch(r"[^\W_]+", term, flags=re.UNICODE)
                       for term in lexical_terms)):
            raise ValueError("lexical_terms must be normalized Unicode word tokens")
        lexical_terms = tuple(dict.fromkeys(lexical_terms))
        if not isinstance(lexical_only, bool) or (lexical_only and not lexical_terms):
            raise ValueError("lexical_only requires lexical terms")
        if start_utc is not None:
            if (start_utc.tzinfo is None or start_utc.utcoffset() is None
                    or end_utc is None or end_utc.tzinfo is None or end_utc.utcoffset() is None):
                raise ValueError("UTC bounds must be timezone-aware")
            start_utc, end_utc = start_utc.astimezone(timezone.utc), end_utc.astimezone(timezone.utc)
            if end_utc <= start_utc:
                raise ValueError("end_utc must be later than start_utc")
        if request_id is not None:
            request_id = _required_request_id(request_id)
            if isinstance(item_order, bool) or not isinstance(item_order, int) or item_order < 0:
                raise ValueError("item_order must be a non-negative integer")
        static_rights: tuple[str, tuple[str, ...]] | None = None
        if rights_manifest_bytes is not None:
            try:
                static_rights = _validate_native_span_rights(rights_manifest_bytes, "query")
            except ValueError:
                if owner_local_rights_provider is None:
                    raise
        if static_rights is None and (owner_local_rights_provider is None or request_id is None):
            raise ValueError("current owner-local source rights are required")
        _vector_value, vector_literal = _validated_span_vector(query_vector)
        with self._engine.begin() as connection:
            _set_tenant(connection, tenant_id)
            selection = connection.execute(text(
                "SELECT generation FROM eidos_active_import_selections WHERE tenant_id=:tenant FOR SHARE"
            ), {"tenant": tenant_id}).mappings().one_or_none()
            if selection is None:
                return []
            owner_grant = None
            owner_source_id = None
            owner_source_sha256 = None
            if request_id is not None and owner_local_rights_provider is not None:
                identity = connection.execute(text(
                    "SELECT source_id,source_sha256,source_locator FROM eidos_import_request_items "
                    "WHERE tenant_id=:tenant AND request_id=:request AND item_order=:order"
                ), {"tenant": tenant_id, "request": request_id, "order": item_order}).mappings().one_or_none()
                if identity is None:
                    return []
                owner_source_id, owner_source_sha256 = identity["source_id"], identity["source_sha256"]
                owner_source_locator = identity["source_locator"]
                static_allowed = (
                    static_rights is not None
                    and owner_source_sha256 in static_rights[1]
                )
                if not static_allowed:
                    owner_grant = owner_local_rights_provider()
                    if (owner_grant is None or not owner_grant.permits(
                        tenant_id, owner_source_id, owner_source_sha256, "read",
                        request_id=request_id, source_locator=owner_source_locator,
                    )):
                        return []
                    rights_sha = owner_grant.manifest_sha256
                    allowed_source_hashes = (owner_source_sha256,)
                else:
                    rights_sha, allowed_source_hashes = static_rights
            elif static_rights is not None:
                rights_sha, allowed_source_hashes = static_rights
            else:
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
                "start_utc": start_utc, "end_utc": end_utc,
            }
            if lexical_terms:
                lexical_predicate = (
                    "(SELECT bool_and(e.exact_text ~* ('(^|[^[:alnum:]_])' || lexical.term "
                    "|| '([^[:alnum:]_]|$)')) FROM unnest(CAST(:lexical_terms AS TEXT[])) "
                    "AS lexical(term))"
                )
                lexical_select = lexical_predicate + " AS exact_lexical_match"
                query_params["lexical_terms"] = list(lexical_terms)
            else:
                lexical_predicate = "FALSE"
                lexical_select = "FALSE AS exact_lexical_match"
            if request_id is not None:
                request_filter = "AND x.request_id=:request_id AND x.item_order=:item_order "
                query_params.update({"request_id": request_id, "item_order": item_order})
            rows = connection.execute(text(
                "SELECT x.tenant_id,x.index_id,x.request_id,x.item_order,x.import_id,x.evidence_id,"
                "x.source_message_id,x.source_sha256,x.source_locator,x.rights_manifest_sha256,"
                "x.embedding_version,x.span_transform_version,x.selection_generation,"
                "x.embedding <=> CAST(:vector AS vector) AS distance,"
                + lexical_select + ","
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
                "AND (CAST(:start_utc AS TIMESTAMPTZ) IS NULL OR "
                "(m.source_time_state='known' AND m.source_time_utc>=CAST(:start_utc AS TIMESTAMPTZ) "
                "AND m.source_time_utc<CAST(:end_utc AS TIMESTAMPTZ))) "
                + ("AND " + lexical_predicate + " " if lexical_only else "") +
                "AND substring(p.text_content FROM e.start_offset+1 FOR e.end_offset-e.start_offset)=e.exact_text "
                "ORDER BY distance,x.request_id,x.item_order,x.evidence_id LIMIT :limit"
            ), query_params).mappings().all()
            valid_rows = [row for row in rows if row["text_sha256"] == sha256(
                row["exact_text"].encode("utf-8")
            ).hexdigest() and row["text_content"][row["start_offset"]:row["end_offset"]] == row["exact_text"]]
            if owner_grant is not None:
                current_grant = owner_local_rights_provider()
                if (current_grant is None
                        or current_grant.manifest_sha256 != owner_grant.manifest_sha256
                        or not current_grant.permits(
                            tenant_id, owner_source_id, owner_source_sha256, "read",
                            request_id=request_id, source_locator=owner_source_locator,
                        )):
                    return []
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
        embedding_version: str, rights_manifest_bytes: bytes | None,
        query_vector: Sequence[float] | None = None,
        start_utc: datetime | None = None, end_utc: datetime | None = None,
        owner_local_rights_provider: Callable[[], Any | None] | None = None,
    ) -> KeywordVectorFusionResult:
        """Union current supported keyword evidence with valid vector candidates."""
        if not isinstance(embedding_version, str) or not embedding_version.strip():
            raise ValueError("embedding_version is required")
        if query_vector is None and embedding_version != LOCAL_LEXICAL_HASH_VERSION:
            raise ValueError("keyword/vector fusion requires local-lexical-hash-v1")
        if query_vector is None:
            query_vector = _local_lexical_hash_vector(query_text, embedding_version)
        else:
            query_vector, _ = _validated_span_vector(query_vector)
        if query_vector is None:
            return KeywordVectorFusionResult("abstain", ())

        # A single fusion request cannot regain authority after any constituent
        # read observes the grant missing or replaced. The final check must
        # bind all branches to the same current grant, not just the last read.
        grant_lost = False
        grant_digest = None
        if (owner_local_rights_provider is not None
                and source_sha256 not in _SPAN_SOURCE_RIGHTS_MANIFEST_BY_SHA256):
            original_provider = owner_local_rights_provider

            def stable_grant():
                nonlocal grant_lost, grant_digest
                if grant_lost:
                    return None
                grant = original_provider()
                if grant is None or (grant_digest is not None and grant.manifest_sha256 != grant_digest):
                    grant_lost = True
                    return None
                grant_digest = grant.manifest_sha256
                return grant

            owner_local_rights_provider = stable_grant

        # The old fixed music lookup exists solely for frozen synthetic
        # compatibility tests. Real accounts use generic lexical/vector search.
        keyword = None
        if rights_manifest_bytes is not None:
            keyword = self.search_music_preference_evidence(
                tenant_id, request_id, item_order, source_id=source_id,
                source_revision=source_revision, source_sha256=source_sha256,
                start_utc=start_utc, end_utc=end_utc,
                owner_local_rights_provider=owner_local_rights_provider,
            )
        keyword_rows = (
            () if keyword is None or keyword.decision != "supported" else
            (*keyword.evidence, *keyword.unknown_time_evidence) if start_utc is None else keyword.evidence
        )
        vector_hits = self.search_indexed_spans(
            tenant_id, query_vector, embedding_version=embedding_version,
            rights_manifest_bytes=rights_manifest_bytes, limit=100,
            request_id=request_id, item_order=item_order,
            start_utc=start_utc, end_utc=end_utc,
            owner_local_rights_provider=owner_local_rights_provider,
        )
        lexical_terms = _query_lexical_terms(query_text)
        if lexical_terms:
            lexical_hits = self.search_indexed_spans(
                tenant_id, query_vector, embedding_version=embedding_version,
                rights_manifest_bytes=rights_manifest_bytes, limit=100,
                request_id=request_id, item_order=item_order,
                start_utc=start_utc, end_utc=end_utc,
                lexical_terms=lexical_terms, lexical_only=True,
                owner_local_rights_provider=owner_local_rights_provider,
            )
            by_evidence_id = {hit.evidence_id: hit for hit in (*vector_hits, *lexical_hits)}
            vector_hits = list(by_evidence_id.values())
        if grant_lost:
            return KeywordVectorFusionResult("abstain", ())
        request_evidence = self.get_request_evidence(tenant_id, request_id, item_order) or []
        stored_import = self.get_request_import(tenant_id, request_id, item_order)
        if stored_import is None:
            return KeywordVectorFusionResult("abstain", ())
        import_id = UUID(str(stored_import["import"]["import_id"]))
        result = fuse_keyword_vector_evidence(
            tenant_id=tenant_id, request_id=request_id, item_order=item_order,
            source_id=source_id, source_revision=source_revision, source_sha256=source_sha256,
            query_text=query_text, embedding_version=embedding_version,
            start_utc=start_utc, end_utc=end_utc, keyword=keyword, keyword_rows=keyword_rows,
            vector_hits=vector_hits, request_evidence=request_evidence,
            stored_import=stored_import, import_id=import_id,
        )
        if (owner_local_rights_provider is not None
                and source_sha256 not in _SPAN_SOURCE_RIGHTS_MANIFEST_BY_SHA256):
            current_grant = owner_local_rights_provider()
            if (current_grant is None or not current_grant.permits(
                tenant_id, source_id, source_sha256, "read",
                request_id=request_id,
                source_locator=stored_import.get("request_provenance", {}).get("source_locator"),
            )):
                return KeywordVectorFusionResult("abstain", ())
        return result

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
            _common._lock_identities(connection, [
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
