"""Read import request status, quarantine and exact evidence without changing ingestion state."""
from __future__ import annotations
from typing import Any
from uuid import UUID
from sqlalchemy import text
from eidos.ingestion.parser import QuarantineRecord
from eidos.storage.repositories import common as _common
from eidos.storage.repositories.common import (
    RequestItemStatus,
    _get_import,
    _required_request_id,
    _required_tenant,
    _set_tenant,
)


class RequestReadbackRepository:
    """Internal responsibility composed into the existing repository facade."""

    def get_request_item_status(
        self, tenant_id: str, request_id: str, item_order: int
    ) -> RequestItemStatus | None:
        """Read one sanitized request/item phase and current selection in one transaction."""
        tenant_id, request_id = _required_tenant(tenant_id), _required_request_id(request_id)
        if isinstance(item_order, bool) or not isinstance(item_order, int) or item_order < 0:
            raise ValueError("item_order must be a non-negative integer")
        with self._engine.begin() as connection:
            _set_tenant(connection, tenant_id)
            identities = connection.execute(text(
                "SELECT source_id,source_revision FROM eidos_import_request_items "
                "WHERE tenant_id=:tenant AND request_id=:request ORDER BY source_id,source_revision"
            ), {"tenant": tenant_id, "request": request_id}).mappings().all()
            _common._lock_identities(connection, [
                (tenant_id, row["source_id"], row["source_revision"]) for row in identities
            ])
            request = connection.execute(text(
                "SELECT status FROM eidos_import_requests "
                "WHERE tenant_id=:tenant AND request_id=:request FOR SHARE"
            ), {"tenant": tenant_id, "request": request_id}).mappings().one_or_none()
            if request is None or request["status"] in {"deleted", "source_deleted"}:
                return None
            job = connection.execute(text(
                "SELECT state,lease_expires_at>clock_timestamp() AS lease_live "
                "FROM eidos_import_jobs WHERE tenant_id=:tenant AND request_id=:request FOR SHARE"
            ), {"tenant": tenant_id, "request": request_id}).mappings().one_or_none()
            item = connection.execute(text(
                "SELECT item_order,import_id,quarantine_record_id,source_id,source_revision,source_sha256,identity_sha256,"
                "contract_version,parser_version,native_disposition FROM eidos_import_request_items "
                "WHERE tenant_id=:tenant AND request_id=:request AND item_order=:order FOR SHARE"
            ), {"tenant": tenant_id, "request": request_id, "order": item_order}).mappings().one_or_none()
            if item is None:
                return None
            selection = connection.execute(text(
                "SELECT generation FROM eidos_active_import_selections WHERE tenant_id=:tenant FOR SHARE"
            ), {"tenant": tenant_id}).mappings().one_or_none()
            selected_import_id = None
            if selection is not None:
                selected_import_id = connection.execute(text(
                    "SELECT import_id FROM eidos_active_import_selection_refs "
                    "WHERE tenant_id=:tenant AND request_id=:request AND item_order=:order"
                ), {"tenant": tenant_id, "request": request_id, "order": item_order}).scalar_one_or_none()

            imported = None
            if item["import_id"] is not None:
                imported = connection.execute(text(
                    "SELECT status FROM eidos_imports WHERE tenant_id=:tenant AND import_id=:import_id "
                    "AND source_id=:source AND source_revision=:revision AND identity_sha256=:digest"
                ), {
                    "tenant": tenant_id,
                    "import_id": item["import_id"],
                    "source": item["source_id"],
                    "revision": item["source_revision"],
                    "digest": item["identity_sha256"],
                }).mappings().one_or_none()

            request_phase = request["status"]
            if request_phase not in {
                "received", "completed", "completed_with_errors", "quarantined", "cancelled"
            }:
                raise ValueError("stored request status is invalid")
            if job is None:
                job_phase = "not_started" if request_phase == "received" else "not_recorded"
            elif job["state"] == "claimed":
                job_phase = "claimed" if job["lease_live"] else "retryable"
            else:
                job_phase = job["state"]

            if request_phase == "cancelled":
                item_outcome = "cancelled"
                reason_code = None
            elif item["quarantine_record_id"] is not None:
                item_outcome = "quarantined"
                reason_code = "parser_quarantine"
            elif imported is not None and imported["status"] == "quarantined":
                item_outcome = "quarantined"
                reason_code = "identity_conflict"
            elif imported is not None and imported["status"] == "accepted":
                item_outcome = "duplicate" if item["native_disposition"] == "duplicate" else "accepted"
                reason_code = None
            else:
                item_outcome = "pending"
                reason_code = None

            selected = (
                item_outcome in {"accepted", "duplicate"}
                and item["import_id"] is not None
                and selected_import_id == item["import_id"]
            )
            return RequestItemStatus(
                request_id=request_id,
                item_order=item_order,
                request_phase=request_phase,
                job_phase=job_phase,
                item_outcome=item_outcome,
                reason_code=reason_code,
                selected=selected,
                selection_generation=selection["generation"] if selection is not None else None,
                import_id=str(item["import_id"]) if selected else None,
                contract_version=item["contract_version"] if selected else None,
                parser_version=item["parser_version"] if selected else None,
            )

    def get_request(self, tenant_id: str, request_id: str) -> dict[str, Any] | None:
        tenant_id, request_id = _required_tenant(tenant_id), _required_request_id(request_id)
        with self._engine.begin() as connection:
            _set_tenant(connection, tenant_id)
            identities = connection.execute(text(
                "SELECT source_id,source_revision FROM eidos_import_request_items WHERE tenant_id=:tenant AND request_id=:request"
            ), {"tenant": tenant_id, "request": request_id}).mappings().all()
            _common._lock_identities(connection, [(tenant_id, r["source_id"], r["source_revision"]) for r in identities])
            request = connection.execute(text(
                "SELECT request_id,fingerprint,status,created_at,updated_at FROM eidos_import_requests WHERE tenant_id=:tenant AND request_id=:request"
            ), {"tenant": tenant_id, "request": request_id}).mappings().first()
            if request is None:
                return None
            items = connection.execute(text(
                "SELECT item_order,source_id,source_revision,source_sha256,identity_sha256,source_locator,native_disposition,"
                "import_intent,import_id,quarantine_record_id "
                "FROM eidos_import_request_items WHERE tenant_id=:tenant AND request_id=:request ORDER BY item_order"
            ), {"tenant": tenant_id, "request": request_id}).mappings().all()
            summaries = []
            for item in items:
                reason = None
                if item["quarantine_record_id"]:
                    reason = connection.execute(text(
                        "SELECT reason FROM eidos_parser_quarantine_records WHERE tenant_id=:tenant AND quarantine_record_id=:id"
                    ), {"tenant": tenant_id, "id": item["quarantine_record_id"]}).scalar_one_or_none()
                item_status = "quarantined" if item["quarantine_record_id"] else None
                if item["import_id"]:
                    imported = connection.execute(text(
                        "SELECT status,quarantine_reason FROM eidos_imports WHERE tenant_id=:tenant AND import_id=:id"
                    ), {"tenant": tenant_id, "id": item["import_id"]}).mappings().first()
                    if imported:
                        item_status = imported["status"]
                        reason = imported["quarantine_reason"]
                summaries.append({**dict(item), "item_status": item_status, "quarantine_reason": reason})
            return {"request": dict(request), "items": summaries}

    def get_request_import(self, tenant_id: str, request_id: str, item_order: int) -> dict[str, Any] | None:
        tenant_id, request_id = _required_tenant(tenant_id), _required_request_id(request_id)
        with self._engine.begin() as connection:
            _set_tenant(connection, tenant_id)
            identities = connection.execute(text(
                "SELECT source_id,source_revision FROM eidos_import_request_items WHERE tenant_id=:tenant AND request_id=:request"
            ), {"tenant": tenant_id, "request": request_id}).mappings().all()
            _common._lock_identities(connection, [(tenant_id, r["source_id"], r["source_revision"]) for r in identities])
            request = connection.execute(text(
                "SELECT status FROM eidos_import_requests WHERE tenant_id=:tenant AND request_id=:request"
            ), {"tenant": tenant_id, "request": request_id}).mappings().first()
            if request is None or request["status"] not in {"completed", "completed_with_errors"}:
                return None
            item = connection.execute(text(
                "SELECT import_id,source_sha256,source_locator FROM eidos_import_request_items "
                "WHERE tenant_id=:tenant AND request_id=:request AND item_order=:order"
            ), {"tenant": tenant_id, "request": request_id, "order": item_order}).mappings().first()
            if item is None or item["import_id"] is None:
                return None
            imported = connection.execute(text(
                "SELECT status FROM eidos_imports WHERE tenant_id=:tenant AND import_id=:id"
            ), {"tenant": tenant_id, "id": item["import_id"]}).scalar_one_or_none()
            if imported != "accepted":
                return None
            result = _get_import(connection, tenant_id, item["import_id"])
            if result is not None:
                result["request_provenance"] = {
                    "source_sha256": item["source_sha256"],
                    "source_locator": item["source_locator"],
                }
            return result

    def get_request_evidence(self, tenant_id: str, request_id: str, item_order: int) -> list[dict[str, Any]] | None:
        """Return only validated evidence for an active completed request item."""
        tenant_id, request_id = _required_tenant(tenant_id), _required_request_id(request_id)
        with self._engine.begin() as connection:
            _set_tenant(connection, tenant_id)
            identities = connection.execute(text(
                "SELECT source_id,source_revision FROM eidos_import_request_items WHERE tenant_id=:tenant AND request_id=:request"
            ), {"tenant": tenant_id, "request": request_id}).mappings().all()
            _common._lock_identities(connection, [(tenant_id, r["source_id"], r["source_revision"]) for r in identities])
            request = connection.execute(text(
                "SELECT status FROM eidos_import_requests WHERE tenant_id=:tenant AND request_id=:request"
            ), {"tenant": tenant_id, "request": request_id}).mappings().first()
            if request is None or request["status"] not in {"completed", "completed_with_errors"}:
                return None
            item = connection.execute(text(
                "SELECT import_id FROM eidos_import_request_items WHERE tenant_id=:tenant AND request_id=:request AND item_order=:order"
            ), {"tenant": tenant_id, "request": request_id, "order": item_order}).mappings().first()
            if item is None or item["import_id"] is None:
                return None
            status = connection.execute(text(
                "SELECT status FROM eidos_imports WHERE tenant_id=:tenant AND import_id=:id"
            ), {"tenant": tenant_id, "id": item["import_id"]}).scalar_one_or_none()
            if status != "accepted":
                return None
            return [dict(row) for row in connection.execute(text(
                "SELECT evidence_id,source_message_id,source_role,content_part_id,start_offset,end_offset,exact_text,text_sha256 "
                "FROM eidos_evidence_spans WHERE tenant_id=:tenant AND import_id=:id ORDER BY evidence_id"
            ), {"tenant": tenant_id, "id": item["import_id"]}).mappings().all()]

    def get_parser_quarantine(self, tenant_id: str, record_id: UUID) -> QuarantineRecord | None:
        """Read one parser quarantine under the same tenant boundary."""
        tenant_id = _required_tenant(tenant_id)
        with self._engine.begin() as connection:
            _set_tenant(connection, tenant_id)
            identity = connection.execute(text(
                "SELECT source_id,source_revision FROM eidos_parser_quarantine_records WHERE tenant_id=:tenant AND quarantine_record_id=:id"
            ), {"tenant": tenant_id, "id": record_id}).mappings().first()
            if identity:
                _common._lock_identities(connection, [(tenant_id, identity["source_id"], identity["source_revision"] )])
            row = connection.execute(
                text(
                    "SELECT source_id, source_revision, source_sha256_utf8, reason "
                    "FROM eidos_parser_quarantine_records "
                    "WHERE tenant_id = :tenant_id AND quarantine_record_id = :record_id"
                ),
                {"tenant_id": tenant_id, "record_id": record_id},
            ).mappings().first()
            return QuarantineRecord(**{
                "source_id": row["source_id"],
                "source_revision": row["source_revision"],
                "source_sha256_utf8": row["source_sha256_utf8"],
                "reason": row["reason"],
            }) if row else None

    def get_import(self, tenant_id: str, import_id: UUID) -> dict[str, Any] | None:
        tenant_id = _required_tenant(tenant_id)
        with self._engine.begin() as connection:
            _set_tenant(connection, tenant_id)
            identity = connection.execute(text(
                "SELECT source_id,source_revision FROM eidos_imports WHERE tenant_id=:tenant AND import_id=:id"
            ), {"tenant": tenant_id, "id": import_id}).mappings().first()
            if identity:
                _common._lock_identities(connection, [(tenant_id, identity["source_id"], identity["source_revision"] )])
            imported = connection.execute(
                text("SELECT * FROM eidos_imports WHERE tenant_id = :tenant_id AND import_id = :import_id"),
                {"tenant_id": tenant_id, "import_id": import_id},
            ).mappings().first()
            if imported is None:
                return None
            return _get_import(connection, tenant_id, import_id, imported=imported)
