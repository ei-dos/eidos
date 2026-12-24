"""Internal repository responsibility: Cancellation, source deletion, lifecycle and derived data invalidation."""
from __future__ import annotations

from typing import Any
from uuid import UUID

from sqlalchemy import JSON, bindparam, text

from eidos.storage.repositories import common as _common
from eidos.storage.repositories.common import (
    _required_request_id,
    _required_tenant,
    _set_tenant,
)


class DeletionRepository:
    """Method group composed into PostgresRepository; not instantiated separately."""

    def cancel_request(self, tenant_id: str, request_id: str) -> bool:
        tenant_id, request_id = _required_tenant(tenant_id), _required_request_id(request_id)
        with self._engine.begin() as connection:
            _set_tenant(connection, tenant_id)
            identities = connection.execute(text(
                "SELECT source_id,source_revision FROM eidos_import_request_items "
                "WHERE tenant_id=:tenant AND request_id=:request ORDER BY source_id,source_revision"
            ), {"tenant": tenant_id, "request": request_id}).mappings().all()
            _common._lock_identities(connection, [(tenant_id, r["source_id"], r["source_revision"]) for r in identities])
            row = connection.execute(text(
                "SELECT status FROM eidos_import_requests WHERE tenant_id=:tenant AND request_id=:request FOR UPDATE"
            ), {"tenant": tenant_id, "request": request_id}).mappings().first()
            if row is None or row["status"] != "received":
                return False
            job = connection.execute(text(
                "SELECT state FROM eidos_import_jobs WHERE tenant_id=:tenant AND request_id=:request FOR UPDATE"
            ), {"tenant": tenant_id, "request": request_id}).mappings().first()
            if job and job["state"] != "claimed":
                return False
            connection.execute(text(
                "UPDATE eidos_import_requests SET status='cancelled',updated_at=now() WHERE tenant_id=:tenant AND request_id=:request"
            ), {"tenant": tenant_id, "request": request_id})
            if job:
                connection.execute(text(
                    "UPDATE eidos_import_jobs SET state='cancelled',lease_token=NULL,lease_expires_at=NULL,"
                    "updated_at=clock_timestamp() WHERE tenant_id=:tenant AND request_id=:request"
                ), {"tenant": tenant_id, "request": request_id})
            return True

    def delete_request(self, tenant_id: str, request_id: str) -> bool:
        tenant_id, request_id = _required_tenant(tenant_id), _required_request_id(request_id)
        with self._engine.begin() as connection:
            _set_tenant(connection, tenant_id)
            snapshot = connection.execute(text(
                "SELECT source_id,source_revision FROM eidos_import_request_items WHERE tenant_id=:tenant AND request_id=:request"
            ), {"tenant": tenant_id, "request": request_id}).mappings().all()
            _common._lock_identities(connection, [(tenant_id, r["source_id"], r["source_revision"]) for r in snapshot])
            request = connection.execute(text(
                "SELECT status FROM eidos_import_requests WHERE tenant_id=:tenant AND request_id=:request FOR UPDATE"
            ), {"tenant": tenant_id, "request": request_id}).mappings().first()
            if request is None or request["status"] in {"deleted", "source_deleted"}:
                return False
            job = connection.execute(text(
                "SELECT state FROM eidos_import_jobs WHERE tenant_id=:tenant AND request_id=:request FOR UPDATE"
            ), {"tenant": tenant_id, "request": request_id}).mappings().first()
            if job and job["state"] == "claimed":
                connection.execute(text(
                    "UPDATE eidos_import_jobs SET state='cancelled',lease_token=NULL,lease_expires_at=NULL,"
                    "updated_at=clock_timestamp() WHERE tenant_id=:tenant AND request_id=:request"
                ), {"tenant": tenant_id, "request": request_id})
            candidate_rows = connection.execute(text(
                "SELECT item_order,source_id,source_revision,import_id,quarantine_record_id FROM eidos_import_request_items "
                "WHERE tenant_id=:tenant AND request_id=:request ORDER BY item_order"
            ), {"tenant": tenant_id, "request": request_id}).mappings().all()
            self._lock_import_and_quarantine_rows(connection, tenant_id, candidate_rows)
            rows = connection.execute(text(
                "SELECT item_order,source_id,source_revision,import_id,quarantine_record_id FROM eidos_import_request_items "
                "WHERE tenant_id=:tenant AND request_id=:request ORDER BY item_order FOR UPDATE"
            ), {"tenant": tenant_id, "request": request_id}).mappings().all()
            self._remove_active_selection_refs(connection, tenant_id, request_id=request_id)
            connection.execute(text(
                "UPDATE eidos_import_requests SET status='deleted',updated_at=now() WHERE tenant_id=:tenant AND request_id=:request"
            ), {"tenant": tenant_id, "request": request_id})
            connection.execute(text(
                "DELETE FROM eidos_native_span_index WHERE tenant_id=:tenant AND request_id=:request"
            ), {"tenant": tenant_id, "request": request_id})
            imports = [r["import_id"] for r in rows if r["import_id"]]
            quarantines = [r["quarantine_record_id"] for r in rows if r["quarantine_record_id"]]
            connection.execute(text(
                "UPDATE eidos_import_request_items SET import_id=NULL,quarantine_record_id=NULL WHERE tenant_id=:tenant AND request_id=:request"
            ), {"tenant": tenant_id, "request": request_id})
            for import_id in imports:
                remaining = connection.execute(text(
                    "SELECT 1 FROM eidos_import_request_items i JOIN eidos_import_requests r USING(tenant_id,request_id) "
                    "WHERE i.tenant_id=:tenant AND i.import_id=:id AND r.status IN ('received','completed','completed_with_errors','quarantined') LIMIT 1"
                ), {"tenant": tenant_id, "id": import_id}).first()
                if not remaining:
                    self._delete_import_and_purge_pdm(connection, tenant_id, import_id)
            for record_id in quarantines:
                remaining = connection.execute(text(
                    "SELECT 1 FROM eidos_import_request_items i JOIN eidos_import_requests r USING(tenant_id,request_id) "
                    "WHERE i.tenant_id=:tenant AND i.quarantine_record_id=:id AND r.status IN ('received','completed','completed_with_errors','quarantined') LIMIT 1"
                ), {"tenant": tenant_id, "id": record_id}).first()
                if not remaining:
                    connection.execute(text("DELETE FROM eidos_parser_quarantine_records WHERE tenant_id=:tenant AND quarantine_record_id=:id"),
                                       {"tenant": tenant_id, "id": record_id})
            for source_id, revision in sorted({(r["source_id"], r["source_revision"]) for r in rows
                                                if r["source_id"] and r["source_revision"]}):
                self._clear_empty_fence(connection, tenant_id, source_id, revision)
            connection.execute(text(
                "DELETE FROM eidos_import_request_items WHERE tenant_id=:tenant AND request_id=:request"
            ), {"tenant": tenant_id, "request": request_id})
            connection.execute(text(
                "UPDATE eidos_import_outbox SET state='revoked' WHERE tenant_id=:tenant AND request_id=:request AND state='pending'"
            ), {"tenant": tenant_id, "request": request_id})
            return True

    def delete_request_item(self, tenant_id: str, request_id: str, item_order: int) -> bool:
        """Delete one completed request item while preserving its sibling items.

        The tenant and request boundary are checked in every query. A missing,
        foreign, already deleted, or non-completed item returns ``False``.
        Removing an active alias advances the tenant selection generation so
        snapshots made against the previous selection cannot be read.
        """
        tenant_id, request_id = _required_tenant(tenant_id), _required_request_id(request_id)
        if isinstance(item_order, bool) or not isinstance(item_order, int) or item_order < 0:
            raise ValueError("item_order must be a non-negative integer")
        with self._engine.begin() as connection:
            _set_tenant(connection, tenant_id)
            initial = connection.execute(text(
                "SELECT source_id,source_revision,import_id,quarantine_record_id "
                "FROM eidos_import_request_items "
                "WHERE tenant_id=:tenant AND request_id=:request AND item_order=:order"
            ), {"tenant": tenant_id, "request": request_id, "order": item_order}).mappings().one_or_none()
            if initial is None:
                return False
            if initial["source_id"] and initial["source_revision"]:
                _common._lock_identities(connection, [(tenant_id, initial["source_id"], initial["source_revision"])])
            request = connection.execute(text(
                "SELECT status FROM eidos_import_requests "
                "WHERE tenant_id=:tenant AND request_id=:request FOR UPDATE"
            ), {"tenant": tenant_id, "request": request_id}).mappings().one_or_none()
            if request is None or request["status"] not in {"completed", "completed_with_errors", "quarantined"}:
                return False
            job = connection.execute(text(
                "SELECT state,result_ids FROM eidos_import_jobs "
                "WHERE tenant_id=:tenant AND request_id=:request FOR UPDATE"
            ), {"tenant": tenant_id, "request": request_id}).mappings().one_or_none()
            self._lock_import_and_quarantine_rows(connection, tenant_id, [initial])
            item = connection.execute(text(
                "SELECT source_id,source_revision,import_id,quarantine_record_id "
                "FROM eidos_import_request_items "
                "WHERE tenant_id=:tenant AND request_id=:request AND item_order=:order FOR UPDATE"
            ), {"tenant": tenant_id, "request": request_id, "order": item_order}).mappings().one_or_none()
            if item is None:
                return False
            if any(item[key] != initial[key] for key in (
                "source_id", "source_revision", "import_id", "quarantine_record_id"
            )):
                raise RuntimeError("request item changed while deletion was acquiring locks; retry deletion")

            self._remove_active_selection_refs(
                connection, tenant_id, request_id=request_id, item_order=item_order,
            )
            if job is not None and job["result_ids"] is not None:
                retained_job_results = [
                    result for result in job["result_ids"]
                    if result.get("item_order") != item_order
                ]
                if len(retained_job_results) != len(job["result_ids"]):
                    connection.execute(text(
                        "UPDATE eidos_import_jobs SET result_ids=:result_ids "
                        "WHERE tenant_id=:tenant AND request_id=:request"
                    ).bindparams(bindparam("result_ids", type_=JSON)), {
                        "tenant": tenant_id, "request": request_id,
                        "result_ids": retained_job_results,
                    })
            outbox = connection.execute(text(
                "SELECT state,result_ids FROM eidos_import_outbox "
                "WHERE tenant_id=:tenant AND request_id=:request FOR UPDATE"
            ), {"tenant": tenant_id, "request": request_id}).mappings().one_or_none()
            if outbox is not None and outbox["state"] == "pending":
                retained_results = [
                    result for result in outbox["result_ids"]
                    if result.get("item_order") != item_order
                ]
                if len(retained_results) != len(outbox["result_ids"]):
                    connection.execute(text(
                        "UPDATE eidos_import_outbox SET result_ids=:result_ids "
                        "WHERE tenant_id=:tenant AND request_id=:request AND state='pending'"
                    ).bindparams(bindparam("result_ids", type_=JSON)), {
                        "tenant": tenant_id, "request": request_id, "result_ids": retained_results,
                    })
            connection.execute(text(
                "DELETE FROM eidos_import_request_items "
                "WHERE tenant_id=:tenant AND request_id=:request AND item_order=:order"
            ), {"tenant": tenant_id, "request": request_id, "order": item_order})

            if item["import_id"]:
                live_import = connection.execute(text(
                    "SELECT 1 FROM eidos_import_request_items i "
                    "JOIN eidos_import_requests r USING(tenant_id,request_id) "
                    "WHERE i.tenant_id=:tenant AND i.import_id=:id "
                    "AND r.status IN ('received','completed','completed_with_errors','quarantined') LIMIT 1"
                ), {"tenant": tenant_id, "id": item["import_id"]}).first()
                if not live_import:
                    self._delete_import_and_purge_pdm(connection, tenant_id, item["import_id"])
            if item["quarantine_record_id"]:
                live_quarantine = connection.execute(text(
                    "SELECT 1 FROM eidos_import_request_items i "
                    "JOIN eidos_import_requests r USING(tenant_id,request_id) "
                    "WHERE i.tenant_id=:tenant AND i.quarantine_record_id=:id "
                    "AND r.status IN ('received','completed','completed_with_errors','quarantined') LIMIT 1"
                ), {"tenant": tenant_id, "id": item["quarantine_record_id"]}).first()
                if not live_quarantine:
                    connection.execute(text(
                        "DELETE FROM eidos_parser_quarantine_records "
                        "WHERE tenant_id=:tenant AND quarantine_record_id=:id"
                    ), {"tenant": tenant_id, "id": item["quarantine_record_id"]})
            self._clear_empty_fence(
                connection, tenant_id, item["source_id"], item["source_revision"],
            )
            return True

    def delete_source(self, tenant_id: str, source_id: str, source_revision: str) -> bool:
        for attempt in range(5):
            try:
                return self._delete_source_once(tenant_id, source_id, source_revision)
            except RuntimeError as exc:
                if "source deletion raced with a request" not in str(exc) or attempt == 4:
                    raise
        raise AssertionError("unreachable")

    def _delete_source_once(self, tenant_id: str, source_id: str, source_revision: str) -> bool:
        tenant_id = _required_tenant(tenant_id)
        if not source_id or not source_revision:
            raise ValueError("source identity must be recoverable")
        if source_id.startswith("chatgpt-native:"):
            return self._delete_native_source_once(tenant_id, source_id, source_revision)
        with self._engine.begin() as connection:
            _set_tenant(connection, tenant_id)
            initial_request_ids = connection.execute(text(
                "SELECT DISTINCT request_id FROM eidos_import_request_items WHERE tenant_id=:tenant AND source_id=:source AND source_revision=:revision ORDER BY request_id"
            ), {"tenant": tenant_id, "source": source_id, "revision": source_revision}).scalars().all()
            all_identities = connection.execute(text(
                "SELECT DISTINCT source_id,source_revision FROM eidos_import_request_items "
                "WHERE tenant_id=:tenant AND request_id=ANY(:ids) ORDER BY source_id,source_revision"
            ), {"tenant": tenant_id, "ids": initial_request_ids}).mappings().all() if initial_request_ids else []
            _common._lock_identities(connection, [(tenant_id, source_id, source_revision),
                *((tenant_id, row["source_id"], row["source_revision"]) for row in all_identities)])
            request_ids = connection.execute(text(
                "SELECT DISTINCT request_id FROM eidos_import_request_items WHERE tenant_id=:tenant AND source_id=:source AND source_revision=:revision ORDER BY request_id"
            ), {"tenant": tenant_id, "source": source_id, "revision": source_revision}).scalars().all()
            if request_ids != initial_request_ids:
                raise RuntimeError("source deletion raced with a request; retry the deletion")
            if request_ids:
                refs = connection.execute(text(
                    "SELECT DISTINCT import_id,quarantine_record_id,source_id,source_revision "
                    "FROM eidos_import_request_items WHERE tenant_id=:tenant AND request_id=ANY(:ids)"
                ), {"tenant": tenant_id, "ids": request_ids}).mappings().all()
                connection.execute(text(
                    "SELECT request_id FROM eidos_import_requests WHERE tenant_id=:tenant AND request_id=ANY(:ids) ORDER BY request_id FOR UPDATE"
                ), {"tenant": tenant_id, "ids": request_ids}).all()
                connection.execute(text(
                    "SELECT request_id FROM eidos_import_jobs WHERE tenant_id=:tenant AND request_id=ANY(:ids) ORDER BY request_id FOR UPDATE"
                ), {"tenant": tenant_id, "ids": request_ids}).all()
                connection.execute(text(
                    "UPDATE eidos_import_jobs SET state='cancelled',lease_token=NULL,lease_expires_at=NULL,"
                    "updated_at=clock_timestamp() WHERE tenant_id=:tenant AND request_id=ANY(:ids) AND state='claimed'"
                ), {"tenant": tenant_id, "ids": request_ids})
                self._lock_import_and_quarantine_rows(connection, tenant_id, refs)
                connection.execute(text(
                    "SELECT request_id,item_order FROM eidos_import_request_items "
                    "WHERE tenant_id=:tenant AND request_id=ANY(:ids) ORDER BY request_id,item_order FOR UPDATE"
                ), {"tenant": tenant_id, "ids": request_ids}).all()
                self._remove_active_selection_refs(connection, tenant_id, request_ids=request_ids)
                connection.execute(text(
                    "UPDATE eidos_import_requests SET status='source_deleted',updated_at=now() WHERE tenant_id=:tenant AND request_id=ANY(:ids)"
                ), {"tenant": tenant_id, "ids": request_ids})
                # A revoked multi-item request loses every read/reference handle.
                connection.execute(text(
                    "DELETE FROM eidos_import_request_items WHERE tenant_id=:tenant AND request_id=ANY(:ids)"
                ), {"tenant": tenant_id, "ids": request_ids})
                connection.execute(text(
                    "UPDATE eidos_import_outbox SET state='revoked' WHERE tenant_id=:tenant "
                    "AND request_id=ANY(:ids) AND state='pending'"
                ), {"tenant": tenant_id, "ids": request_ids})
                for ref in refs:
                    if ref["import_id"]:
                        live = connection.execute(text(
                            "SELECT 1 FROM eidos_import_request_items i JOIN eidos_import_requests r USING(tenant_id,request_id) "
                            "WHERE i.tenant_id=:tenant AND i.import_id=:id AND r.status IN ('received','completed','completed_with_errors','quarantined') LIMIT 1"
                        ), {"tenant": tenant_id, "id": ref["import_id"]}).first()
                        if not live and (ref["source_id"], ref["source_revision"]) != (source_id, source_revision):
                            self._delete_import_and_purge_pdm(connection, tenant_id, ref["import_id"])
                    if ref["quarantine_record_id"]:
                        live = connection.execute(text(
                            "SELECT 1 FROM eidos_import_request_items i JOIN eidos_import_requests r USING(tenant_id,request_id) "
                            "WHERE i.tenant_id=:tenant AND i.quarantine_record_id=:id AND r.status IN ('received','completed','completed_with_errors','quarantined') LIMIT 1"
                        ), {"tenant": tenant_id, "id": ref["quarantine_record_id"]}).first()
                        if not live and (ref["source_id"], ref["source_revision"]) != (source_id, source_revision):
                            connection.execute(text("DELETE FROM eidos_parser_quarantine_records WHERE tenant_id=:tenant AND quarantine_record_id=:id"),
                                               {"tenant": tenant_id, "id": ref["quarantine_record_id"]})
            identity_imports = connection.execute(text(
                "SELECT import_id FROM eidos_imports WHERE tenant_id=:tenant AND source_id=:source AND source_revision=:revision "
                "ORDER BY import_id"
            ), {"tenant": tenant_id, "source": source_id, "revision": source_revision}).scalars().all()
            for current_import_id in identity_imports:
                self._delete_import_and_purge_pdm(connection, tenant_id, current_import_id)
            connection.execute(text(
                "DELETE FROM eidos_parser_quarantine_records WHERE tenant_id=:tenant AND source_id=:source AND source_revision=:revision"
            ), {"tenant": tenant_id, "source": source_id, "revision": source_revision})
            connection.execute(text(
                "DELETE FROM eidos_source_identity_fences WHERE tenant_id=:tenant AND source_id=:source AND source_revision=:revision"
            ), {"tenant": tenant_id, "source": source_id, "revision": source_revision})
            for identity in all_identities:
                self._clear_empty_fence(connection, tenant_id, identity["source_id"], identity["source_revision"])
            return True

    def _delete_native_source_once(self, tenant_id: str, source_id: str, source_revision: str) -> bool:
        """Atomically remove every native alias while preserving request siblings."""
        with self._engine.begin() as connection:
            _set_tenant(connection, tenant_id)
            initial_aliases = connection.execute(text(
                "SELECT request_id,item_order FROM eidos_import_request_items "
                "WHERE tenant_id=:tenant AND source_id=:source AND source_revision=:revision "
                "ORDER BY request_id,item_order"
            ), {"tenant": tenant_id, "source": source_id, "revision": source_revision}).mappings().all()
            request_ids = sorted({row["request_id"] for row in initial_aliases})
            other_identities = connection.execute(text(
                "SELECT DISTINCT source_id,source_revision FROM eidos_import_request_items "
                "WHERE tenant_id=:tenant AND request_id=ANY(:requests) "
                "ORDER BY source_id,source_revision"
            ), {"tenant": tenant_id, "requests": request_ids}).mappings().all() if request_ids else []
            _common._lock_identities(connection, [
                (tenant_id, source_id, source_revision),
                *((tenant_id, row["source_id"], row["source_revision"]) for row in other_identities),
            ])
            aliases = connection.execute(text(
                "SELECT request_id,item_order FROM eidos_import_request_items "
                "WHERE tenant_id=:tenant AND source_id=:source AND source_revision=:revision "
                "ORDER BY request_id,item_order"
            ), {"tenant": tenant_id, "source": source_id, "revision": source_revision}).mappings().all()
            if [(row["request_id"], row["item_order"]) for row in aliases] != [
                (row["request_id"], row["item_order"]) for row in initial_aliases
            ]:
                raise RuntimeError("source deletion raced with a request; retry the deletion")

            request_rows = connection.execute(text(
                "SELECT request_id,status FROM eidos_import_requests "
                "WHERE tenant_id=:tenant AND request_id=ANY(:requests) ORDER BY request_id FOR UPDATE"
            ), {"tenant": tenant_id, "requests": request_ids}).mappings().all() if request_ids else []
            if any(row["status"] not in {
                "completed", "completed_with_errors", "quarantined", "cancelled"
            } for row in request_rows):
                raise ValueError("native source deletion requires completed or cancelled requests")
            jobs = connection.execute(text(
                "SELECT request_id,state,result_ids FROM eidos_import_jobs "
                "WHERE tenant_id=:tenant AND request_id=ANY(:requests) ORDER BY request_id FOR UPDATE"
            ), {"tenant": tenant_id, "requests": request_ids}).mappings().all() if request_ids else []
            if any(row["state"] == "claimed" for row in jobs):
                raise ValueError("native source deletion cannot race an active import lease")

            target_items = connection.execute(text(
                "SELECT request_id,item_order,import_id,quarantine_record_id,source_id,source_revision "
                "FROM eidos_import_request_items WHERE tenant_id=:tenant AND source_id=:source "
                "AND source_revision=:revision ORDER BY request_id,item_order"
            ), {"tenant": tenant_id, "source": source_id,
                "revision": source_revision}).mappings().all()
            self._lock_import_and_quarantine_rows(connection, tenant_id, target_items)
            locked_items = connection.execute(text(
                "SELECT request_id,item_order,import_id,quarantine_record_id,source_id,source_revision "
                "FROM eidos_import_request_items WHERE tenant_id=:tenant AND source_id=:source "
                "AND source_revision=:revision ORDER BY request_id,item_order FOR UPDATE"
            ), {"tenant": tenant_id, "source": source_id,
                "revision": source_revision}).mappings().all()
            if [(row["request_id"], row["item_order"], row["import_id"], row["quarantine_record_id"])
                for row in locked_items] != [
                (row["request_id"], row["item_order"], row["import_id"], row["quarantine_record_id"])
                for row in target_items
            ]:
                raise RuntimeError("source deletion raced with a request; retry the deletion")

            items_by_request: dict[str, set[int]] = {}
            for row in locked_items:
                items_by_request.setdefault(row["request_id"], set()).add(row["item_order"])
                self._remove_active_selection_refs(
                    connection, tenant_id, request_id=row["request_id"], item_order=row["item_order"],
                )
            jobs_by_request = {row["request_id"]: row for row in jobs}
            for request_id, orders in items_by_request.items():
                job = jobs_by_request.get(request_id)
                if job is not None and job["result_ids"] is not None:
                    results = [item for item in job["result_ids"] if item.get("item_order") not in orders]
                    connection.execute(text(
                        "UPDATE eidos_import_jobs SET result_ids=:results "
                        "WHERE tenant_id=:tenant AND request_id=:request"
                    ).bindparams(bindparam("results", type_=JSON)), {
                        "tenant": tenant_id, "request": request_id, "results": results,
                    })
                outbox = connection.execute(text(
                    "SELECT state,result_ids FROM eidos_import_outbox "
                    "WHERE tenant_id=:tenant AND request_id=:request FOR UPDATE"
                ), {"tenant": tenant_id, "request": request_id}).mappings().one_or_none()
                if outbox is not None and outbox["state"] == "pending":
                    results = [item for item in outbox["result_ids"] if item.get("item_order") not in orders]
                    connection.execute(text(
                        "UPDATE eidos_import_outbox SET result_ids=:results, "
                        "state=CASE WHEN :empty THEN 'revoked' ELSE state END "
                        "WHERE tenant_id=:tenant AND request_id=:request AND state='pending'"
                    ).bindparams(bindparam("results", type_=JSON)), {
                        "tenant": tenant_id, "request": request_id, "results": results, "empty": not results,
                    })

            connection.execute(text(
                "DELETE FROM eidos_import_request_items WHERE tenant_id=:tenant "
                "AND source_id=:source AND source_revision=:revision"
            ), {"tenant": tenant_id, "source": source_id, "revision": source_revision})

            import_ids = sorted({row["import_id"] for row in locked_items if row["import_id"]}, key=str)
            quarantine_ids = sorted({row["quarantine_record_id"] for row in locked_items
                                     if row["quarantine_record_id"]}, key=str)
            for import_id in import_ids:
                live = connection.execute(text(
                    "SELECT 1 FROM eidos_import_request_items i JOIN eidos_import_requests r "
                    "USING(tenant_id,request_id) WHERE i.tenant_id=:tenant AND i.import_id=:id "
                    "AND r.status IN ('received','completed','completed_with_errors','quarantined') LIMIT 1"
                ), {"tenant": tenant_id, "id": import_id}).first()
                if not live:
                    self._delete_import_and_purge_pdm(connection, tenant_id, import_id)
            for record_id in quarantine_ids:
                live = connection.execute(text(
                    "SELECT 1 FROM eidos_import_request_items i JOIN eidos_import_requests r "
                    "USING(tenant_id,request_id) WHERE i.tenant_id=:tenant AND i.quarantine_record_id=:id "
                    "AND r.status IN ('received','completed','completed_with_errors','quarantined') LIMIT 1"
                ), {"tenant": tenant_id, "id": record_id}).first()
                if not live:
                    connection.execute(text(
                        "DELETE FROM eidos_parser_quarantine_records "
                        "WHERE tenant_id=:tenant AND quarantine_record_id=:id"
                    ), {"tenant": tenant_id, "id": record_id})
            connection.execute(text(
                "DELETE FROM eidos_imports WHERE tenant_id=:tenant AND source_id=:source AND source_revision=:revision"
            ), {"tenant": tenant_id, "source": source_id, "revision": source_revision})
            connection.execute(text(
                "DELETE FROM eidos_parser_quarantine_records WHERE tenant_id=:tenant "
                "AND source_id=:source AND source_revision=:revision"
            ), {"tenant": tenant_id, "source": source_id, "revision": source_revision})
            connection.execute(text(
                "DELETE FROM eidos_source_identity_fences WHERE tenant_id=:tenant "
                "AND source_id=:source AND source_revision=:revision"
            ), {"tenant": tenant_id, "source": source_id, "revision": source_revision})
            return True

    @staticmethod
    def _clear_empty_fence(connection: Any, tenant_id: str, source_id: str | None, revision: str | None) -> None:
        if not source_id or not revision:
            return
        remaining = connection.execute(text(
            "SELECT EXISTS(SELECT 1 FROM eidos_imports WHERE tenant_id=:tenant AND source_id=:source AND source_revision=:revision) "
            "OR EXISTS(SELECT 1 FROM eidos_parser_quarantine_records WHERE tenant_id=:tenant AND source_id=:source AND source_revision=:revision)"
        ), {"tenant": tenant_id, "source": source_id, "revision": revision}).scalar_one()
        if not remaining:
            connection.execute(text(
                "DELETE FROM eidos_source_identity_fences WHERE tenant_id=:tenant AND source_id=:source AND source_revision=:revision"
            ), {"tenant": tenant_id, "source": source_id, "revision": revision})

    @staticmethod
    def _delete_import_and_purge_pdm(connection: Any, tenant_id: str, import_id: UUID) -> bool:
        connection.execute(text(
            "DELETE FROM eidos_moonphase_snapshots WHERE tenant_id=:tenant AND stored_snapshot_id IN "
            "(SELECT stored_snapshot_id FROM eidos_moonphase_selection_refs WHERE tenant_id=:tenant AND import_id=:import_id)"
        ), {"tenant": tenant_id, "import_id": import_id})
        observation_ids = connection.execute(text(
            "SELECT observation_row_id FROM eidos_pdm_import_observation_refs "
            "WHERE tenant_id=:tenant AND import_id=:import_id"
        ), {"tenant": tenant_id, "import_id": import_id}).scalars().all()
        deleted = connection.execute(text(
            "DELETE FROM eidos_imports WHERE tenant_id=:tenant AND import_id=:import_id"
        ), {"tenant": tenant_id, "import_id": import_id})
        for observation_id in observation_ids:
            referenced = connection.execute(text(
                "SELECT 1 FROM eidos_pdm_import_observation_refs WHERE tenant_id=:tenant AND observation_row_id=:id LIMIT 1"
            ), {"tenant": tenant_id, "id": observation_id}).first()
            if referenced is None:
                connection.execute(text(
                    "DELETE FROM eidos_pdm_observations WHERE tenant_id=:tenant AND observation_row_id=:id"
                ), {"tenant": tenant_id, "id": observation_id})
        return deleted.rowcount == 1

    def delete_parser_quarantine(self, tenant_id: str, record_id: UUID) -> bool:
        """Delete one parser quarantine under the same tenant boundary."""
        tenant_id = _required_tenant(tenant_id)
        with self._engine.begin() as connection:
            _set_tenant(connection, tenant_id)
            identity = connection.execute(text(
                "SELECT source_id,source_revision FROM eidos_parser_quarantine_records "
                "WHERE tenant_id=:tenant AND quarantine_record_id=:id"
            ), {"tenant": tenant_id, "id": record_id}).mappings().first()
            if identity:
                _common._lock_identities(connection, [(tenant_id, identity["source_id"], identity["source_revision"] )])
            deleted = connection.execute(
                text(
                    "DELETE FROM eidos_parser_quarantine_records "
                    "WHERE tenant_id = :tenant_id AND quarantine_record_id = :record_id"
                ),
                {"tenant_id": tenant_id, "record_id": record_id},
            )
            if deleted.rowcount and identity:
                self._clear_empty_fence(connection, tenant_id, identity["source_id"], identity["source_revision"])
            return deleted.rowcount == 1

    def delete_import(self, tenant_id: str, import_id: UUID) -> bool:
        tenant_id = _required_tenant(tenant_id)
        with self._engine.begin() as connection:
            _set_tenant(connection, tenant_id)
            identity = connection.execute(text(
                "SELECT source_id,source_revision FROM eidos_imports WHERE tenant_id=:tenant AND import_id=:id"
            ), {"tenant": tenant_id, "id": import_id}).mappings().first()
            if identity:
                _common._lock_identities(connection, [(tenant_id, identity["source_id"], identity["source_revision"] )])
            deleted = self._delete_import_and_purge_pdm(connection, tenant_id, import_id)
            if deleted and identity:
                self._clear_empty_fence(connection, tenant_id, identity["source_id"], identity["source_revision"])
            return deleted
