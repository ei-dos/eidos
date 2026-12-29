"""Tenant-scoped file and all-data deletion fences for the local pilot."""
from __future__ import annotations

import hashlib
import json
import re
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any
from uuid import uuid4

from sqlalchemy import JSON, bindparam, text

from eidos.storage.external_deletion_ledger import ExternalDeletionLedger
from eidos.storage.repositories import common as _common
from eidos.storage.repositories.common import _required_tenant, _set_tenant


_SHA256 = re.compile(r"^[0-9a-f]{64}$")
_CONFIRMATION_GENERATION = re.compile(r"^[0-9a-f]{64}$")


class PilotDeletionLedgerUnavailable(RuntimeError):
    """Deletion must stop if the external restoration fence cannot be verified."""


@contextmanager
def _external_ledger_for_deletion():
    try:
        yield ExternalDeletionLedger.from_environment()
    except (OSError, RuntimeError, ValueError) as exc:
        raise PilotDeletionLedgerUnavailable("external deletion fence unavailable") from exc


@dataclass(frozen=True)
class DeletionImpactPreview:
    scope: str
    file_count: int
    request_count: int
    request_item_count: int
    import_count: int
    retained_import_count: int
    quarantine_count: int
    active_item_count: int
    job_count: int
    pending_outbox_count: int
    confirmation_generation: str


@dataclass(frozen=True)
class DeletionFileTarget:
    source_sha256: str
    source_locator: str | None


def _lock_tenant_deletion_scope(connection: Any, tenant_id: str) -> None:
    connection.execute(text(
        "SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"
    ), {"key": f"eidos-deletion-ledger:{tenant_id}"})


def _lock_selection_generation(connection: Any, tenant_id: str) -> int | None:
    """Lock the selection row after identity/request locks and before final token reads."""
    return connection.execute(text(
        "SELECT generation FROM eidos_active_import_selections WHERE tenant_id=:tenant FOR UPDATE"
    ), {"tenant": tenant_id}).scalar_one_or_none()


class PilotDeletionRepository:
    """Methods composed into the single PostgreSQL repository facade."""

    def list_pilot_deletion_files(self, tenant_id: str) -> tuple[DeletionFileTarget, ...]:
        """List live file identities for one authenticated tenant, without payload text."""
        tenant_id = _required_tenant(tenant_id)
        with self._engine.begin() as connection:
            _set_tenant(connection, tenant_id)
            rows = connection.execute(text(
                "WITH source_files AS ("
                "SELECT ri.source_sha256 AS digest,ri.source_locator FROM eidos_import_request_items ri "
                "JOIN eidos_import_requests r USING(tenant_id,request_id) "
                "WHERE ri.tenant_id=:tenant AND r.status NOT IN ('deleted','source_deleted') "
                "UNION ALL SELECT i.source_sha256 AS digest,i.source_locator FROM eidos_imports i "
                "WHERE i.tenant_id=:tenant "
                "UNION ALL SELECT q.source_sha256_utf8 AS digest,NULL::text AS source_locator "
                "FROM eidos_parser_quarantine_records q WHERE q.tenant_id=:tenant) "
                "SELECT f.digest AS source_sha256,min(f.source_locator) AS source_locator "
                "FROM source_files f WHERE f.digest ~ '^[0-9a-f]{64}$' "
                "AND NOT EXISTS (SELECT 1 FROM eidos_deletion_ledger d WHERE d.tenant_id=:tenant "
                "AND d.scope='file' AND d.source_sha256=f.digest) "
                "GROUP BY f.digest ORDER BY f.digest"
            ), {"tenant": tenant_id}).mappings().all()
        return tuple(DeletionFileTarget(
            source_sha256=row["source_sha256"], source_locator=row["source_locator"],
        ) for row in rows)

    def preview_file_deletion(
        self, tenant_id: str, *, source_sha256: str,
    ) -> DeletionImpactPreview | None:
        """Return owner-scoped file impact and an opaque current-state confirmation token."""
        tenant_id = _required_tenant(tenant_id)
        if not isinstance(source_sha256, str) or not _SHA256.fullmatch(source_sha256):
            raise ValueError("source_sha256 must be a lowercase SHA-256 digest")
        with self._engine.begin() as connection:
            _set_tenant(connection, tenant_id)
            _lock_tenant_deletion_scope(connection, tenant_id)
            preview = self._deletion_impact_preview(
                connection, tenant_id, scope="file", source_sha256=source_sha256,
            )
        return preview if preview.file_count else None

    def preview_all_data_deletion(self, tenant_id: str) -> DeletionImpactPreview:
        """Return tenant-only all-data impact and an opaque current-state token."""
        tenant_id = _required_tenant(tenant_id)
        with self._engine.begin() as connection:
            _set_tenant(connection, tenant_id)
            _lock_tenant_deletion_scope(connection, tenant_id)
            return self._deletion_impact_preview(connection, tenant_id, scope="all_data")

    def confirm_file_deletion(
        self, tenant_id: str, *, source_sha256: str, expected_generation: str,
    ) -> bool:
        """Delete a file only while its preview generation still matches."""
        if not isinstance(expected_generation, str) or not _CONFIRMATION_GENERATION.fullmatch(
            expected_generation
        ):
            return False
        return self.delete_file(
            tenant_id, source_sha256=source_sha256, expected_generation=expected_generation,
        )

    def confirm_all_data_deletion(self, tenant_id: str, *, expected_generation: str) -> bool:
        """Delete tenant data only while its preview generation still matches."""
        if not isinstance(expected_generation, str) or not _CONFIRMATION_GENERATION.fullmatch(
            expected_generation
        ):
            return False
        return self.delete_all_data(tenant_id, expected_generation=expected_generation)

    def _deletion_impact_preview(
        self, connection: Any, tenant_id: str, *, scope: str, source_sha256: str | None = None,
    ) -> DeletionImpactPreview:
        file_filter = " AND source_sha256=:digest" if scope == "file" else ""
        item_parameters: dict[str, Any] = {"tenant": tenant_id}
        if source_sha256 is not None:
            item_parameters["digest"] = source_sha256
        item_rows = connection.execute(text(
            "SELECT request_id,item_order,source_id,source_revision,source_sha256,import_id,quarantine_record_id "
            "FROM eidos_import_request_items WHERE tenant_id=:tenant" + file_filter +
            " ORDER BY request_id,item_order"
        ), item_parameters).mappings().all()
        if scope == "file":
            imports = connection.execute(text(
                "SELECT import_id,source_id,source_revision,source_sha256 FROM eidos_imports "
                "WHERE tenant_id=:tenant AND source_sha256=:digest ORDER BY import_id"
            ), {"tenant": tenant_id, "digest": source_sha256}).mappings().all()
            quarantines = connection.execute(text(
                "SELECT quarantine_record_id,source_id,source_revision,source_sha256_utf8 "
                "FROM eidos_parser_quarantine_records WHERE tenant_id=:tenant AND source_sha256_utf8=:digest "
                "ORDER BY quarantine_record_id"
            ), {"tenant": tenant_id, "digest": source_sha256}).mappings().all()
            request_ids = sorted({row["request_id"] for row in item_rows})
            import_ids_for_file = sorted({
                row["import_id"] for row in (*item_rows, *imports) if row["import_id"]
            }, key=str)
            retained_aliases = connection.execute(text(
                "SELECT request_id,item_order,source_sha256,import_id FROM eidos_import_request_items "
                "WHERE tenant_id=:tenant AND import_id=ANY(:imports) AND source_sha256<>:digest "
                "ORDER BY request_id,item_order"
            ), {"tenant": tenant_id, "imports": import_ids_for_file, "digest": source_sha256}
            ).mappings().all() if import_ids_for_file else []
        else:
            imports = connection.execute(text(
                "SELECT import_id,source_id,source_revision,source_sha256 FROM eidos_imports "
                "WHERE tenant_id=:tenant ORDER BY import_id"
            ), {"tenant": tenant_id}).mappings().all()
            quarantines = connection.execute(text(
                "SELECT quarantine_record_id,source_id,source_revision,source_sha256_utf8 "
                "FROM eidos_parser_quarantine_records WHERE tenant_id=:tenant ORDER BY quarantine_record_id"
            ), {"tenant": tenant_id}).mappings().all()
            request_ids = connection.execute(text(
                "SELECT request_id FROM eidos_import_requests WHERE tenant_id=:tenant ORDER BY request_id"
            ), {"tenant": tenant_id}).scalars().all()
            retained_aliases = []
        requests = connection.execute(text(
            "SELECT request_id,status FROM eidos_import_requests WHERE tenant_id=:tenant "
            "AND request_id=ANY(:requests) ORDER BY request_id"
        ), {"tenant": tenant_id, "requests": request_ids}).mappings().all() if request_ids else []
        jobs = connection.execute(text(
            "SELECT request_id,state,attempt,lease_token,lease_expires_at,result_ids "
            "FROM eidos_import_jobs WHERE tenant_id=:tenant AND request_id=ANY(:requests) ORDER BY request_id"
        ), {"tenant": tenant_id, "requests": request_ids}).mappings().all() if request_ids else []
        outbox = connection.execute(text(
            "SELECT request_id,state,outcome_status,result_ids FROM eidos_import_outbox "
            "WHERE tenant_id=:tenant AND request_id=ANY(:requests) ORDER BY request_id"
        ), {"tenant": tenant_id, "requests": request_ids}).mappings().all() if request_ids else []
        if scope == "file":
            selected = connection.execute(text(
                "SELECT r.request_id,r.item_order,r.import_id FROM eidos_active_import_selection_refs r "
                "JOIN eidos_import_request_items i USING(tenant_id,request_id,item_order,import_id) "
                "WHERE r.tenant_id=:tenant AND i.source_sha256=:digest ORDER BY r.request_id,r.item_order"
            ), {"tenant": tenant_id, "digest": source_sha256}).mappings().all()
        else:
            selected = connection.execute(text(
                "SELECT request_id,item_order,import_id FROM eidos_active_import_selection_refs "
                "WHERE tenant_id=:tenant ORDER BY request_id,item_order"
            ), {"tenant": tenant_id}).mappings().all()
        selection_generation = connection.execute(text(
            "SELECT generation FROM eidos_active_import_selections WHERE tenant_id=:tenant"
        ), {"tenant": tenant_id}).scalar_one_or_none() or 0
        with _external_ledger_for_deletion() as ledger:
            ledger_generation = ledger.generation(tenant_id)
        source_files = {row["source_sha256"] for row in item_rows}
        source_files.update(row["source_sha256_utf8"] for row in quarantines)
        if scope == "all_data":
            aliased_import_ids = {
                str(row["import_id"]) for row in item_rows if row["import_id"] is not None
            }
            source_files.update(
                row["source_sha256"] for row in imports
                if str(row["import_id"]) not in aliased_import_ids
            )
        file_count = (
            int(bool(item_rows or quarantines or (imports and not retained_aliases)))
            if scope == "file"
            else len(source_files)
        )
        import_ids = {str(row["import_id"]) for row in imports}
        import_ids.update(str(row["import_id"]) for row in item_rows if row["import_id"] is not None)
        quarantine_ids = {str(row["quarantine_record_id"]) for row in quarantines}
        quarantine_ids.update(
            str(row["quarantine_record_id"]) for row in item_rows
            if row["quarantine_record_id"] is not None
        )
        payload = {
            "tenant_id": tenant_id,
            "scope": scope,
            "source_sha256": source_sha256,
            "ledger_generation": ledger_generation,
            "selection_generation": selection_generation,
            "items": [dict(row) for row in item_rows],
            "retained_aliases": [dict(row) for row in retained_aliases],
            "imports": [dict(row) for row in imports],
            "quarantines": [dict(row) for row in quarantines],
            "requests": [dict(row) for row in requests],
            "jobs": [dict(row) for row in jobs],
            "outbox": [dict(row) for row in outbox],
            "selected": [dict(row) for row in selected],
        }
        generation = hashlib.sha256(json.dumps(
            payload, sort_keys=True, separators=(",", ":"), default=str,
        ).encode("utf-8")).hexdigest()
        return DeletionImpactPreview(
            scope=scope,
            file_count=file_count,
            request_count=len(requests),
            request_item_count=len(item_rows),
            import_count=len(import_ids),
            retained_import_count=len({str(row["import_id"]) for row in retained_aliases}),
            quarantine_count=len(quarantine_ids),
            active_item_count=len(selected),
            job_count=len(jobs),
            pending_outbox_count=sum(row["state"] == "pending" for row in outbox),
            confirmation_generation=generation,
        )

    def delete_file(
        self, tenant_id: str, *, source_sha256: str, expected_generation: str | None = None,
    ) -> bool:
        """Revoke every alias of one exact file while preserving other-file aliases."""
        tenant_id = _required_tenant(tenant_id)
        if not isinstance(source_sha256, str) or not _SHA256.fullmatch(source_sha256):
            raise ValueError("source_sha256 must be a lowercase SHA-256 digest")
        if expected_generation is not None and (
            not isinstance(expected_generation, str)
            or not _CONFIRMATION_GENERATION.fullmatch(expected_generation)
        ):
            return False

        with self._engine.begin() as connection:
            _set_tenant(connection, tenant_id)
            has_source = connection.execute(text(
                "SELECT EXISTS(SELECT 1 FROM eidos_import_request_items "
                "WHERE tenant_id=:tenant AND source_sha256=:digest) "
                "OR EXISTS(SELECT 1 FROM eidos_imports WHERE tenant_id=:tenant AND source_sha256=:digest) "
                "OR EXISTS(SELECT 1 FROM eidos_parser_quarantine_records "
                "WHERE tenant_id=:tenant AND source_sha256_utf8=:digest)"
            ), {"tenant": tenant_id, "digest": source_sha256}).scalar_one()
        if not has_source:
            return False

        with self._engine.begin() as connection:
            _set_tenant(connection, tenant_id)
            _lock_tenant_deletion_scope(connection, tenant_id)
            initial_items = connection.execute(text(
                "SELECT request_id,item_order,source_id,source_revision,import_id,quarantine_record_id "
                "FROM eidos_import_request_items WHERE tenant_id=:tenant AND source_sha256=:digest "
                "ORDER BY request_id,item_order"
            ), {"tenant": tenant_id, "digest": source_sha256}).mappings().all()
            direct_imports = connection.execute(text(
                "SELECT import_id,source_id,source_revision FROM eidos_imports "
                "WHERE tenant_id=:tenant AND source_sha256=:digest ORDER BY import_id"
            ), {"tenant": tenant_id, "digest": source_sha256}).mappings().all()
            quarantines = connection.execute(text(
                "SELECT quarantine_record_id,source_id,source_revision FROM eidos_parser_quarantine_records "
                "WHERE tenant_id=:tenant AND source_sha256_utf8=:digest ORDER BY quarantine_record_id"
            ), {"tenant": tenant_id, "digest": source_sha256}).mappings().all()
            if not initial_items and not direct_imports and not quarantines:
                return False

            identities = [
                (tenant_id, row["source_id"], row["source_revision"])
                for row in (*initial_items, *direct_imports, *quarantines)
            ]
            _common._lock_identities(connection, identities)
            observed_items = connection.execute(text(
                "SELECT request_id,item_order,source_id,source_revision,import_id,quarantine_record_id "
                "FROM eidos_import_request_items WHERE tenant_id=:tenant AND source_sha256=:digest "
                "ORDER BY request_id,item_order"
            ), {"tenant": tenant_id, "digest": source_sha256}).mappings().all()
            if [(r["request_id"], r["item_order"], r["import_id"], r["quarantine_record_id"])
                for r in observed_items] != [
                (r["request_id"], r["item_order"], r["import_id"], r["quarantine_record_id"])
                for r in initial_items
            ]:
                raise RuntimeError("file deletion raced with request provenance; retry deletion")

            request_ids = sorted({row["request_id"] for row in observed_items})
            request_rows = connection.execute(text(
                "SELECT request_id,status FROM eidos_import_requests WHERE tenant_id=:tenant "
                "AND request_id=ANY(:requests) ORDER BY request_id FOR UPDATE"
            ), {"tenant": tenant_id, "requests": request_ids}).mappings().all() if request_ids else []
            if any(row["status"] not in {
                "completed", "completed_with_errors", "quarantined", "cancelled",
            } for row in request_rows):
                raise ValueError("file deletion requires completed or cancelled import requests")
            jobs = connection.execute(text(
                "SELECT request_id,state,result_ids FROM eidos_import_jobs WHERE tenant_id=:tenant "
                "AND request_id=ANY(:requests) ORDER BY request_id FOR UPDATE"
            ), {"tenant": tenant_id, "requests": request_ids}).mappings().all() if request_ids else []
            if any(row["state"] == "claimed" for row in jobs):
                raise ValueError("file deletion cannot race an active import lease")

            if expected_generation is not None:
                current_preview = self._deletion_impact_preview(
                    connection, tenant_id, scope="file", source_sha256=source_sha256,
                )
                if current_preview.confirmation_generation != expected_generation:
                    return False

            lock_refs = [
                {"import_id": row["import_id"], "quarantine_record_id": row["quarantine_record_id"]}
                for row in observed_items
            ]
            lock_refs.extend({"import_id": row["import_id"], "quarantine_record_id": None}
                             for row in direct_imports)
            lock_refs.extend({"import_id": None, "quarantine_record_id": row["quarantine_record_id"]}
                             for row in quarantines)
            self._lock_import_and_quarantine_rows(connection, tenant_id, lock_refs)
            live_items = connection.execute(text(
                "SELECT request_id,item_order,import_id,quarantine_record_id FROM eidos_import_request_items "
                "WHERE tenant_id=:tenant AND source_sha256=:digest ORDER BY request_id,item_order FOR UPDATE"
            ), {"tenant": tenant_id, "digest": source_sha256}).mappings().all()
            if [(r["request_id"], r["item_order"], r["import_id"], r["quarantine_record_id"])
                for r in live_items] != [
                (r["request_id"], r["item_order"], r["import_id"], r["quarantine_record_id"])
                for r in observed_items
            ]:
                raise RuntimeError("file deletion raced with request provenance; retry deletion")
            if request_ids:
                connection.execute(text(
                    "SELECT event_id FROM eidos_import_outbox WHERE tenant_id=:tenant "
                    "AND request_id=ANY(:requests) ORDER BY request_id FOR UPDATE"
                ), {"tenant": tenant_id, "requests": request_ids}).all()

            if expected_generation is not None:
                _lock_selection_generation(connection, tenant_id)
                current_preview = self._deletion_impact_preview(
                    connection, tenant_id, scope="file", source_sha256=source_sha256,
                )
                if current_preview.confirmation_generation != expected_generation:
                    return False

            # Record outside the restorable DB before changing its rows.
            with _external_ledger_for_deletion() as ledger:
                ledger.record_file_deletion(tenant_id, source_sha256)

            deletion_id = connection.execute(text(
                "INSERT INTO eidos_deletion_ledger (tenant_id,deletion_id,scope,source_sha256) "
                "VALUES (:tenant,:id,'file',:digest) ON CONFLICT DO NOTHING RETURNING deletion_id"
            ), {"tenant": tenant_id, "id": uuid4(), "digest": source_sha256}).scalar_one_or_none()
            if deletion_id is None:
                return False

            items_by_request: dict[str, set[int]] = {}
            for item in live_items:
                items_by_request.setdefault(item["request_id"], set()).add(item["item_order"])
                self._remove_active_selection_refs(
                    connection, tenant_id, request_id=item["request_id"], item_order=item["item_order"],
                )
                connection.execute(text(
                    "DELETE FROM eidos_native_span_index WHERE tenant_id=:tenant "
                    "AND request_id=:request AND item_order=:order"
                ), {"tenant": tenant_id, "request": item["request_id"], "order": item["item_order"]})

            jobs_by_request = {row["request_id"]: row for row in jobs}
            for request_id, orders in items_by_request.items():
                job = jobs_by_request.get(request_id)
                if job is not None and job["result_ids"] is not None:
                    results = [r for r in job["result_ids"] if r.get("item_order") not in orders]
                    connection.execute(text(
                        "UPDATE eidos_import_jobs SET result_ids=:results WHERE tenant_id=:tenant AND request_id=:request"
                    ).bindparams(bindparam("results", type_=JSON)), {
                        "tenant": tenant_id, "request": request_id, "results": results,
                    })
                outbox = connection.execute(text(
                    "SELECT state,result_ids FROM eidos_import_outbox "
                    "WHERE tenant_id=:tenant AND request_id=:request FOR UPDATE"
                ), {"tenant": tenant_id, "request": request_id}).mappings().one_or_none()
                if outbox is not None and outbox["state"] == "pending":
                    results = [r for r in outbox["result_ids"] if r.get("item_order") not in orders]
                    connection.execute(text(
                        "UPDATE eidos_import_outbox SET result_ids=:results, "
                        "state=CASE WHEN :empty THEN 'revoked' ELSE state END "
                        "WHERE tenant_id=:tenant AND request_id=:request AND state='pending'"
                    ).bindparams(bindparam("results", type_=JSON)), {
                        "tenant": tenant_id, "request": request_id, "results": results,
                        "empty": not results,
                    })

            connection.execute(text(
                "DELETE FROM eidos_import_request_items WHERE tenant_id=:tenant AND source_sha256=:digest"
            ), {"tenant": tenant_id, "digest": source_sha256})
            import_ids = sorted({row["import_id"] for row in (*live_items, *direct_imports) if row["import_id"]}, key=str)
            quarantine_ids = sorted({row["quarantine_record_id"] for row in (*live_items, *quarantines)
                                     if row.get("quarantine_record_id")}, key=str)
            for import_id in import_ids:
                still_referenced = connection.execute(text(
                    "SELECT 1 FROM eidos_import_request_items i JOIN eidos_import_requests r "
                    "USING(tenant_id,request_id) WHERE i.tenant_id=:tenant AND i.import_id=:id "
                    "AND r.status IN ('received','completed','completed_with_errors','quarantined') LIMIT 1"
                ), {"tenant": tenant_id, "id": import_id}).first()
                if not still_referenced:
                    self._delete_import_and_purge_pdm(connection, tenant_id, import_id)
            for quarantine_id in quarantine_ids:
                still_referenced = connection.execute(text(
                    "SELECT 1 FROM eidos_import_request_items i JOIN eidos_import_requests r "
                    "USING(tenant_id,request_id) WHERE i.tenant_id=:tenant AND i.quarantine_record_id=:id "
                    "AND r.status IN ('received','completed','completed_with_errors','quarantined') LIMIT 1"
                ), {"tenant": tenant_id, "id": quarantine_id}).first()
                if not still_referenced:
                    connection.execute(text(
                        "DELETE FROM eidos_parser_quarantine_records "
                        "WHERE tenant_id=:tenant AND quarantine_record_id=:id"
                    ), {"tenant": tenant_id, "id": quarantine_id})
            for _, source_id, source_revision in identities:
                self._clear_empty_fence(connection, tenant_id, source_id, source_revision)
            return True

    def delete_all_data(self, tenant_id: str, *, expected_generation: str | None = None) -> bool:
        """Irreversibly revoke and remove all tenant imports in one transaction."""
        tenant_id = _required_tenant(tenant_id)
        if expected_generation is not None and (
            not isinstance(expected_generation, str)
            or not _CONFIRMATION_GENERATION.fullmatch(expected_generation)
        ):
            return False
        with self._engine.begin() as connection:
            _set_tenant(connection, tenant_id)
            _lock_tenant_deletion_scope(connection, tenant_id)
            identities = connection.execute(text(
                "SELECT source_id,source_revision FROM eidos_import_request_items WHERE tenant_id=:tenant "
                "UNION SELECT source_id,source_revision FROM eidos_imports WHERE tenant_id=:tenant "
                "UNION SELECT source_id,source_revision FROM eidos_parser_quarantine_records WHERE tenant_id=:tenant"
            ), {"tenant": tenant_id}).mappings().all()
            _common._lock_identities(connection, [
                (tenant_id, row["source_id"], row["source_revision"]) for row in identities
            ])
            request_ids = connection.execute(text(
                "SELECT request_id FROM eidos_import_requests WHERE tenant_id=:tenant ORDER BY request_id FOR UPDATE"
            ), {"tenant": tenant_id}).scalars().all()
            jobs = connection.execute(text(
                "SELECT request_id,state FROM eidos_import_jobs WHERE tenant_id=:tenant ORDER BY request_id FOR UPDATE"
            ), {"tenant": tenant_id}).mappings().all()
            connection.execute(text(
                "SELECT event_id FROM eidos_import_outbox WHERE tenant_id=:tenant ORDER BY request_id FOR UPDATE"
            ), {"tenant": tenant_id}).all()
            if expected_generation is not None:
                _lock_selection_generation(connection, tenant_id)
                current_preview = self._deletion_impact_preview(connection, tenant_id, scope="all_data")
                if current_preview.confirmation_generation != expected_generation:
                    return False
            # The external ledger remains outside the restorable database and is
            # written only after the confirmation generation has been rechecked.
            with _external_ledger_for_deletion() as ledger:
                ledger.record_all_data_deletion(tenant_id)
            deletion_id = connection.execute(text(
                "INSERT INTO eidos_deletion_ledger (tenant_id,deletion_id,scope,source_sha256) "
                "VALUES (:tenant,:id,'all_data',NULL) ON CONFLICT DO NOTHING RETURNING deletion_id"
            ), {"tenant": tenant_id, "id": uuid4()}).scalar_one_or_none()
            if deletion_id is None:
                return False

            if request_ids:
                self._remove_active_selection_refs(connection, tenant_id, request_ids=request_ids)
            connection.execute(text(
                "DELETE FROM eidos_active_import_selection_refs WHERE tenant_id=:tenant"
            ), {"tenant": tenant_id})
            connection.execute(text(
                "UPDATE eidos_import_jobs SET "
                "state=CASE WHEN state='claimed' THEN 'cancelled' ELSE state END,"
                "lease_token=NULL,lease_expires_at=NULL,result_ids='[]'::jsonb,updated_at=clock_timestamp() "
                "WHERE tenant_id=:tenant"
            ), {"tenant": tenant_id})
            connection.execute(text(
                "UPDATE eidos_import_requests SET status='source_deleted',updated_at=clock_timestamp() "
                "WHERE tenant_id=:tenant AND status NOT IN ('deleted','source_deleted')"
            ), {"tenant": tenant_id})
            connection.execute(text(
                "UPDATE eidos_import_outbox SET state='revoked',result_ids='[]'::jsonb "
                "WHERE tenant_id=:tenant AND state='pending'"
            ), {"tenant": tenant_id})
            connection.execute(text("DELETE FROM eidos_native_span_index WHERE tenant_id=:tenant"), {"tenant": tenant_id})
            connection.execute(text("DELETE FROM eidos_import_request_items WHERE tenant_id=:tenant"), {"tenant": tenant_id})
            import_ids = connection.execute(text(
                "SELECT import_id FROM eidos_imports WHERE tenant_id=:tenant ORDER BY import_id FOR UPDATE"
            ), {"tenant": tenant_id}).scalars().all()
            for import_id in import_ids:
                self._delete_import_and_purge_pdm(connection, tenant_id, import_id)
            connection.execute(text(
                "DELETE FROM eidos_parser_quarantine_records WHERE tenant_id=:tenant"
            ), {"tenant": tenant_id})
            connection.execute(text("DELETE FROM eidos_moonphase_snapshots WHERE tenant_id=:tenant"), {"tenant": tenant_id})
            connection.execute(text("DELETE FROM eidos_pdm_observations WHERE tenant_id=:tenant"), {"tenant": tenant_id})
            connection.execute(text("DELETE FROM eidos_source_identity_fences WHERE tenant_id=:tenant"), {"tenant": tenant_id})
            return True

    def is_restore_allowed(
        self, tenant_id: str, *, archive_digests: list[str] | tuple[str, ...],
        backup_generation: int,
    ) -> bool:
        """Check the complete archive membership against the external and DB ledgers."""
        tenant_id = _required_tenant(tenant_id)
        external = ExternalDeletionLedger.from_environment()
        if not external.is_archive_restore_allowed(
            tenant_id, archive_digests=archive_digests, backup_generation=backup_generation,
        ):
            return False
        with self._engine.begin() as connection:
            _set_tenant(connection, tenant_id)
            _lock_tenant_deletion_scope(connection, tenant_id)
            return not connection.execute(text(
                "SELECT EXISTS(SELECT 1 FROM eidos_deletion_ledger WHERE tenant_id=:tenant "
                "AND (scope='all_data' OR (scope='file' AND source_sha256=ANY(:digests))))"
            ), {"tenant": tenant_id, "digests": list(archive_digests)}).scalar_one()
