"""Internal repository responsibility: Active selection and concurrency-checked alias management."""
from __future__ import annotations

from collections.abc import Sequence
from contextlib import nullcontext
from dataclasses import dataclass
from datetime import date
from typing import Any
from uuid import UUID

from sqlalchemy import text

from eidos.storage.repositories import common as _common
from eidos.storage.repositories.common import (
    ActiveImportSelection,
    _eligible_selection_evidence,
    _required_tenant,
    _set_tenant,
)


_ANY_GENERATION = object()


# The same alias identity and rights-fence predicates govern both a single
# authorization and the metadata-only bulk selection read. Alias provenance
# can differ from canonical import provenance after overlapping file imports.
_OWNER_SELECTED_ALIAS_SQL = (
    "FROM eidos_import_request_items ri JOIN eidos_import_requests r USING(tenant_id,request_id) "
    "JOIN eidos_imports i ON i.tenant_id=ri.tenant_id AND i.import_id=ri.import_id "
    "JOIN eidos_active_import_selections sel ON sel.tenant_id=ri.tenant_id "
    "JOIN eidos_active_import_selection_refs ar ON ar.tenant_id=ri.tenant_id "
    "AND ar.request_id=ri.request_id AND ar.item_order=ri.item_order AND ar.import_id=ri.import_id "
    "WHERE ri.tenant_id=:tenant AND sel.generation=:generation AND i.status='accepted' "
    "AND i.source_id=ri.source_id AND i.source_revision=ri.source_revision "
    "AND i.source_kind='person_provided' AND i.identity_sha256=ri.identity_sha256 "
    "AND r.status IN ('completed','completed_with_errors') "
    "AND NOT EXISTS (SELECT 1 FROM eidos_native_span_rights nr "
    "WHERE nr.tenant_id=ri.tenant_id AND nr.source_sha256=ri.source_sha256 "
    "AND nr.state='withdrawn') "
)


@dataclass(frozen=True, slots=True)
class OwnerSelectionAlias:
    choice: int
    request_id: str
    item_order: int
    import_id: UUID
    known_utc_days: tuple[date, ...] = ()


@dataclass(frozen=True, slots=True)
class OwnerSelectionMetadata:
    generation: int
    selected_count: int
    aliases: tuple[OwnerSelectionAlias, ...]


class SelectionRepository:
    """Method group composed into PostgresRepository; not instantiated separately."""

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
                + _OWNER_SELECTED_ALIAS_SQL
                + "AND ri.request_id=:request AND ri.item_order=:order FOR SHARE OF sel,i"
            ), {"tenant": tenant_id, "request": request_id, "order": item_order,
                "generation": selection_generation}).mappings().one_or_none()
            if source is None:
                return False
            current = provider()
            return bool(current is not None and current.manifest_sha256 == grant.manifest_sha256
                        and current.permits(tenant_id,source["source_id"],source["source_sha256"],
                            "read",request_id=request_id,source_locator=source["source_locator"]))

    def read_owner_selection_metadata(
        self, tenant_id: str, *, owner_local_rights_provider, include_days: bool = False,
    ) -> OwnerSelectionMetadata:
        """Read the selected authorized aliases without loading conversation text.

        Preserve the canonical choice number even when an earlier alias is denied.
        The selection share lock keeps its generation stable while reading. Do
        not acquire import/request locks after that lock: deletion acquires those
        before updating the selection. No source text or vector columns are read.
        """
        tenant_id = _required_tenant(tenant_id)
        provider = owner_local_rights_provider
        grant = provider() if provider is not None else None
        with self._engine.begin() as connection:
            _set_tenant(connection, tenant_id)
            generation = connection.execute(text(
                "SELECT generation FROM eidos_active_import_selections "
                "WHERE tenant_id=:tenant FOR SHARE"
            ), {"tenant": tenant_id}).scalar_one_or_none()
            if generation is None:
                return OwnerSelectionMetadata(0, 0, ())
            refs = connection.execute(text(
                "SELECT request_id,item_order,import_id FROM eidos_active_import_selection_refs "
                "WHERE tenant_id=:tenant ORDER BY request_id,item_order"
            ), {"tenant": tenant_id}).all()
            empty = OwnerSelectionMetadata(generation, len(refs), ())
            if grant is None or not refs:
                return empty
            positions = {tuple(row): choice for choice, row in enumerate(refs, 1)}
            rows = connection.execute(text(
                "SELECT ri.request_id,ri.item_order,ri.import_id,ri.source_id,"
                "ri.source_sha256,ri.source_locator " + _OWNER_SELECTED_ALIAS_SQL
                + "ORDER BY ri.request_id,ri.item_order"
            ), {"tenant": tenant_id, "generation": generation}).mappings().all()

            def permitted(candidate, current):
                return all(isinstance(candidate[field], str) and candidate[field] for field in (
                    "source_id", "source_sha256", "source_locator",
                )) and current.permits(
                    tenant_id, candidate["source_id"], candidate["source_sha256"], "read",
                    request_id=candidate["request_id"], source_locator=candidate["source_locator"],
                )

            authorized = [row for row in rows if permitted(row, grant)]
            if not authorized:
                return empty
            days: dict[UUID, list[date]] = {}
            if include_days:
                import_ids = list({row["import_id"] for row in authorized})
                for item in connection.execute(text(
                    "SELECT DISTINCT import_id, (source_time_utc AT TIME ZONE 'UTC')::date AS day "
                    "FROM eidos_messages WHERE tenant_id=:tenant AND import_id=ANY(:imports) "
                    "AND source_time_state='known' AND source_time_utc IS NOT NULL ORDER BY import_id,day"
                ), {"tenant": tenant_id, "imports": import_ids}).mappings():
                    days.setdefault(item["import_id"], []).append(item["day"])
            # Catch a withdrawal that committed after the first SELECT. The
            # exact private grant is reread at the same release boundary.
            withdrawn = set(connection.execute(text(
                "SELECT DISTINCT source_sha256 FROM eidos_native_span_rights "
                "WHERE tenant_id=:tenant AND source_sha256=ANY(:digests) AND state='withdrawn'"
            ), {"tenant": tenant_id, "digests": list({row["source_sha256"] for row in authorized})}).scalars())
            current = provider()
            if current is None or current.manifest_sha256 != grant.manifest_sha256:
                return empty
            return OwnerSelectionMetadata(generation, len(refs), tuple(
                OwnerSelectionAlias(
                    positions[(row["request_id"], row["item_order"], row["import_id"])],
                    row["request_id"], row["item_order"], row["import_id"],
                    tuple(days.get(row["import_id"], ())),
                ) for row in authorized
                if row["source_sha256"] not in withdrawn and permitted(row, current)
            ))

    def set_active_import_selection(
        self, tenant_id: str, request_items: Sequence[tuple[str, int]], *,
        _connection=None, _expected_generation=_ANY_GENERATION,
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
        with (self._engine.begin() if _connection is None else nullcontext(_connection)) as connection:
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
            _common._lock_identities(connection, [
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
            if _expected_generation is not _ANY_GENERATION:
                observed_generation = None if initialized else current["generation"]
                if observed_generation != _expected_generation:
                    raise ValueError("active selection changed during batch projection")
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
