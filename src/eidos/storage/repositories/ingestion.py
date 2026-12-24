"""Internal repository responsibility: Native and predecessor import, request jobs, evidence persistence and reads."""
from __future__ import annotations

from collections.abc import Sequence
from hashlib import sha256
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import JSON, bindparam, text

from eidos.ingestion.parser import IngestedConversation, QuarantineRecord
from eidos.storage.repositories import common as _common
from eidos.storage.repositories.common import (
    ImportJobBusyError,
    ImportJobClaim,
    ImportResult,
    NativeRequestItem,
    QuarantineResult,
    RequestItemStatus,
    RequestResult,
    _canonical_sha256,
    _get_import,
    _lock_identity,
    _native_conversation_sha256,
    _parse_utc,
    _prepare_items,
    _prepare_native_request_items,
    _request_fingerprint,
    _RequestItem,
    _required_request_id,
    _required_tenant,
    _set_tenant,
    _source_time_metadata,
    _valid_digest,
)


class ImportRepository:
    """Method group composed into PostgresRepository; not instantiated separately."""

    def import_conversation(self, tenant_id: str, conversation: IngestedConversation) -> ImportResult:
        tenant_id = _required_tenant(tenant_id)
        provenance = conversation.provenance
        identity_sha256 = _native_conversation_sha256(conversation) if provenance.source_id.startswith(
            "chatgpt-native:"
        ) else provenance.source_sha256_utf8
        with self._engine.begin() as connection:
            _set_tenant(connection, tenant_id)
            _common._lock_identities(connection, [(tenant_id, provenance.source_id, provenance.source_revision)])
            return self._import_conversation(connection, tenant_id, conversation, identity_sha256)

    def _import_conversation(self, connection: Any, tenant_id: str,
                             conversation: IngestedConversation, identity_sha256: str | None = None) -> ImportResult:
        provenance = conversation.provenance
        identity_sha256 = identity_sha256 or provenance.source_sha256_utf8
        self._observe_identity_digest(connection, tenant_id, provenance.source_id,
                                      provenance.source_revision, identity_sha256)
        fence = connection.execute(text(
            "SELECT source_sha256, conflicted FROM eidos_source_identity_fences "
            "WHERE tenant_id=:tenant AND source_id=:source AND source_revision=:revision FOR UPDATE"
        ), {"tenant": tenant_id, "source": provenance.source_id,
            "revision": provenance.source_revision}).mappings().one()
        metadata = _source_time_metadata(conversation)
        metadata_digest = _canonical_sha256(metadata)
        previous_quarantine = connection.execute(text(
            "SELECT import_id FROM eidos_imports WHERE tenant_id=:tenant AND source_id=:source "
            "AND source_revision=:revision AND identity_sha256=:identity AND import_intent=:intent "
            "AND parser_version=:parser AND contract_version=:contract "
            "AND source_time_metadata_sha256=:time_digest AND status='quarantined'"
        ), {"tenant": tenant_id, "source": provenance.source_id, "revision": provenance.source_revision,
            "identity": identity_sha256, "intent": provenance.import_intent,
            "parser": provenance.parser_version, "contract": provenance.contract_version,
            "time_digest": metadata_digest}).scalar_one_or_none()
        if previous_quarantine:
            return ImportResult(previous_quarantine, "quarantined", True, "previously quarantined import identity")

        existing = connection.execute(text(
            "SELECT import_id,identity_sha256,source_time_metadata_sha256 FROM eidos_imports "
            "WHERE tenant_id=:tenant AND source_id=:source AND source_revision=:revision "
            "AND import_intent=:intent AND contract_version=:contract AND parser_version=:parser AND status='accepted'"
        ), {"tenant": tenant_id, "source": provenance.source_id, "revision": provenance.source_revision,
            "intent": provenance.import_intent, "contract": provenance.contract_version,
            "parser": provenance.parser_version}).mappings().first()
        if existing:
            if existing["identity_sha256"] == identity_sha256 and self._stored_source_time_matches(
                connection, tenant_id, existing["import_id"], conversation,
                existing["source_time_metadata_sha256"], metadata_digest,
            ):
                return ImportResult(existing["import_id"], "accepted", True)
            return self._quarantine_conflict(connection, tenant_id, conversation, identity_sha256,
                                              "changed bytes or source-time metadata for import identity")
        if fence["conflicted"] or fence["source_sha256"] != identity_sha256:
            return self._quarantine_conflict(connection, tenant_id, conversation, identity_sha256,
                                              "conflicting source identity digest")

        import_id = uuid4()
        connection.execute(text(
            "INSERT INTO eidos_imports (tenant_id,import_id,source_id,source_revision,source_kind,source_locator,"
            "source_sha256,identity_sha256,import_intent,contract_version,parser_version,conversation_id,status,source_time_metadata_sha256) "
            "VALUES (:tenant,:id,:source,:revision,:kind,:locator,:digest,:identity,:intent,:contract,:parser,:conversation,'accepted',:time_digest)"
        ), {"tenant": tenant_id, "id": import_id, "source": provenance.source_id,
            "revision": provenance.source_revision, "kind": provenance.source_kind,
            "locator": provenance.source_locator, "digest": provenance.source_sha256_utf8,
            "identity": identity_sha256,
            "intent": provenance.import_intent, "contract": provenance.contract_version,
            "parser": provenance.parser_version, "conversation": conversation.conversation_id,
            "time_digest": metadata_digest})
        connection.execute(text(
            "INSERT INTO eidos_conversations (tenant_id,import_id,conversation_id) VALUES (:tenant,:id,:conversation)"
        ), {"tenant": tenant_id, "id": import_id, "conversation": conversation.conversation_id})
        self._insert_messages(connection, tenant_id, import_id, conversation)
        self._insert_evidence(connection, tenant_id, import_id, conversation)
        self._insert_quarantined_evidence(connection, tenant_id, import_id, conversation)
        return ImportResult(import_id, "accepted", False)

    @staticmethod
    def _stored_source_time_matches(connection: Any, tenant_id: str, import_id: UUID,
                                    conversation: IngestedConversation, stored_digest: str | None,
                                    candidate_digest: str) -> bool:
        if stored_digest is not None:
            return stored_digest == candidate_digest
        rows = connection.execute(text(
            "SELECT source_message_id,source_time_original,source_time_zone,source_time_utc FROM eidos_messages "
            "WHERE tenant_id=:tenant AND import_id=:id ORDER BY message_order"
        ), {"tenant": tenant_id, "id": import_id}).mappings().all()
        stored = [(r["source_message_id"], r["source_time_original"], r["source_time_zone"],
                   r["source_time_utc"].isoformat().replace("+00:00", "Z") if r["source_time_utc"] else None) for r in rows]
        candidate = [(m.source_message_id, m.source_time_original, m.source_time_zone, m.source_time_utc)
                     for m in conversation.messages]
        return stored == candidate

    def prepare_request(self, tenant_id: str, request_id: str, payloads: Sequence[bytes], *,
                       import_intents: Sequence[str] | None = None) -> RequestResult:
        """Create an idempotent received request without writing imports/evidence."""
        tenant_id, request_id = _required_tenant(tenant_id), _required_request_id(request_id)
        return self._prepare_request_items(tenant_id, request_id, _prepare_items(payloads, import_intents))

    def _prepare_request_items(
        self, tenant_id: str, request_id: str, items: Sequence[_RequestItem],
    ) -> RequestResult:
        fingerprint = _request_fingerprint(items)
        with self._engine.begin() as connection:
            _set_tenant(connection, tenant_id)
            _common._lock_identities(connection, [(tenant_id, i.source_id, i.source_revision) for i in items])
            previous = connection.execute(text(
                "SELECT fingerprint,status FROM eidos_import_requests WHERE tenant_id=:tenant AND request_id=:request FOR UPDATE"
            ), {"tenant": tenant_id, "request": request_id}).mappings().first()
            if previous:
                if previous["fingerprint"] != fingerprint:
                    raise ValueError("request_id is already bound to a different fingerprint")
                if previous["status"] in {"deleted", "cancelled", "source_deleted"}:
                    raise ValueError("request_id is tombstoned")
                return RequestResult(request_id, fingerprint, previous["status"], True)
            connection.execute(text(
                "INSERT INTO eidos_import_requests (tenant_id,request_id,fingerprint,status) VALUES (:tenant,:request,:fingerprint,'received')"
            ), {"tenant": tenant_id, "request": request_id, "fingerprint": fingerprint})
            for item in items:
                connection.execute(text(
                    "INSERT INTO eidos_import_request_items (tenant_id,request_id,item_order,source_id,source_revision,source_sha256,"
                    "identity_sha256,source_locator,native_disposition,import_intent,parser_version,contract_version,source_time_metadata) VALUES "
                    "(:tenant,:request,:order,:source,:revision,:digest,:identity,:locator,:native_disposition,:intent,:parser,:contract,:metadata)"
                ).bindparams(bindparam("metadata", type_=JSON)), {
                    "tenant": tenant_id, "request": request_id, "order": item.item_order,
                    "source": item.source_id, "revision": item.source_revision, "digest": item.source_sha256,
                    "identity": item.identity_sha256, "locator": item.source_locator,
                    "native_disposition": item.native_disposition,
                    "intent": item.import_intent, "parser": item.parser_version, "contract": item.contract_version,
                    "metadata": item.source_time_metadata,
                })
            return RequestResult(request_id, fingerprint, "received", False)

    def claim_import_job(self, tenant_id: str, request_id: str, payloads: Sequence[bytes], *,
                         import_intents: Sequence[str] | None = None,
                         lease_seconds: int = 60) -> ImportJobClaim:
        """Commit a bounded DB-clock lease without writing import outcomes."""
        tenant_id, request_id = _required_tenant(tenant_id), _required_request_id(request_id)
        if isinstance(lease_seconds, bool) or not isinstance(lease_seconds, int) or not 1 <= lease_seconds <= 300:
            raise ValueError("lease_seconds must be between 1 and 300")
        items = _prepare_items(payloads, import_intents)
        return self._claim_import_job(tenant_id, request_id, items, _request_fingerprint(items), lease_seconds)

    def _claim_import_job(self, tenant_id: str, request_id: str, items: Sequence[_RequestItem],
                          fingerprint: str, lease_seconds: int) -> ImportJobClaim:
        with self._engine.begin() as connection:
            _set_tenant(connection, tenant_id)
            _common._lock_identities(connection, [(tenant_id, item.source_id, item.source_revision) for item in items])
            request = connection.execute(text(
                "SELECT fingerprint,status FROM eidos_import_requests WHERE tenant_id=:tenant AND request_id=:request FOR UPDATE"
            ), {"tenant": tenant_id, "request": request_id}).mappings().first()
            if request is None:
                raise ValueError("unknown request_id")
            if request["fingerprint"] != fingerprint:
                raise ValueError("request payload does not match prepared fingerprint")
            if request["status"] in {"deleted", "cancelled", "source_deleted"}:
                raise ValueError("request is terminal or tombstoned")
            job = connection.execute(text(
                "SELECT fingerprint,state,lease_token,lease_expires_at,outcome_status,result_ids "
                "FROM eidos_import_jobs WHERE tenant_id=:tenant AND request_id=:request FOR UPDATE"
            ), {"tenant": tenant_id, "request": request_id}).mappings().first()
            if job is None:
                if request["status"] in {"completed", "completed_with_errors", "quarantined"}:
                    # Requests finalized before migration 0007 remain replayable;
                    # do not synthesize a lease or event for historical work.
                    old_results = connection.execute(text(
                        "SELECT item_order,import_id,quarantine_record_id FROM eidos_import_request_items "
                        "WHERE tenant_id=:tenant AND request_id=:request ORDER BY item_order"
                    ), {"tenant": tenant_id, "request": request_id}).mappings().all()
                    result_ids = tuple(
                        {"item_order": row["item_order"], **(
                            {"import_id": str(row["import_id"])} if row["import_id"] else
                            {"quarantine_record_id": str(row["quarantine_record_id"])}
                        )} for row in old_results
                    )
                    return ImportJobClaim(request_id, fingerprint, request["status"],
                                          outcome_status=request["status"], result_ids=result_ids)
                attempt = 1
                connection.execute(text(
                    "INSERT INTO eidos_import_jobs (tenant_id,request_id,fingerprint,state,lease_token,lease_expires_at,attempt) "
                    "VALUES (:tenant,:request,:fingerprint,'claimed',:token,clock_timestamp()+make_interval(secs=>:seconds),:attempt)"
                ), {"tenant": tenant_id, "request": request_id, "fingerprint": fingerprint,
                    "token": (token := uuid4()), "seconds": lease_seconds, "attempt": attempt})
            else:
                if job["fingerprint"] != fingerprint:
                    raise ValueError("request_id is already bound to a different fingerprint")
                if job["state"] != "claimed":
                    event_id = connection.execute(text(
                        "SELECT event_id FROM eidos_import_outbox WHERE tenant_id=:tenant AND request_id=:request"
                    ), {"tenant": tenant_id, "request": request_id}).scalar_one_or_none()
                    return ImportJobClaim(
                        request_id, fingerprint, job["state"], outcome_status=job["outcome_status"],
                        result_ids=tuple(job["result_ids"] or ()), event_id=event_id,
                    )
                live = connection.execute(text(
                    "SELECT lease_expires_at > clock_timestamp() FROM eidos_import_jobs "
                    "WHERE tenant_id=:tenant AND request_id=:request"
                ), {"tenant": tenant_id, "request": request_id}).scalar_one()
                if live:
                    return ImportJobClaim(request_id, fingerprint, "busy")
                token = uuid4()
                connection.execute(text(
                    "UPDATE eidos_import_jobs SET lease_token=:token,"
                    "lease_expires_at=clock_timestamp()+make_interval(secs=>:seconds),attempt=attempt+1,updated_at=clock_timestamp() "
                    "WHERE tenant_id=:tenant AND request_id=:request"
                ), {"tenant": tenant_id, "request": request_id, "token": token, "seconds": lease_seconds})
            expires = connection.execute(text(
                "SELECT lease_expires_at FROM eidos_import_jobs WHERE tenant_id=:tenant AND request_id=:request"
            ), {"tenant": tenant_id, "request": request_id}).scalar_one()
            return ImportJobClaim(request_id, fingerprint, "claimed", token, expires)

    def finalize_import_job(self, tenant_id: str, request_id: str, payloads: Sequence[bytes],
                            lease_token: UUID, *, import_intents: Sequence[str] | None = None) -> RequestResult:
        """Finalize only the exact payload whose durable lease token is still live."""
        tenant_id, request_id = _required_tenant(tenant_id), _required_request_id(request_id)
        items = _prepare_items(payloads, import_intents)
        fingerprint = _request_fingerprint(items)
        return self._finalize_import_job(tenant_id, request_id, items, fingerprint, lease_token)

    def _finalize_import_job(self, tenant_id: str, request_id: str, items: Sequence[_RequestItem],
                             fingerprint: str, lease_token: UUID) -> RequestResult:
        with self._engine.begin() as connection:
            _set_tenant(connection, tenant_id)
            _common._lock_identities(connection, [(tenant_id, item.source_id, item.source_revision) for item in items])
            request = connection.execute(text(
                "SELECT fingerprint,status FROM eidos_import_requests WHERE tenant_id=:tenant AND request_id=:request FOR UPDATE"
            ), {"tenant": tenant_id, "request": request_id}).mappings().first()
            if request is None:
                raise ValueError("unknown request_id")
            job = connection.execute(text(
                "SELECT fingerprint,state,lease_token,lease_expires_at FROM eidos_import_jobs "
                "WHERE tenant_id=:tenant AND request_id=:request FOR UPDATE"
            ), {"tenant": tenant_id, "request": request_id}).mappings().first()
            if request["fingerprint"] != fingerprint or (job is not None and job["fingerprint"] != fingerprint):
                raise ValueError("request payload does not match prepared fingerprint")
            if (request["status"] in {"deleted", "cancelled", "source_deleted"}
                    or job is None or job["state"] != "claimed"
                    or job["lease_token"] != lease_token):
                raise ValueError("import lease is stale or request is terminal")
            live = connection.execute(text(
                "SELECT lease_expires_at > clock_timestamp() FROM eidos_import_jobs "
                "WHERE tenant_id=:tenant AND request_id=:request"
            ), {"tenant": tenant_id, "request": request_id}).scalar_one()
            if not live:
                raise ValueError("import lease expired")
            if request["status"] != "received":
                raise ValueError("request is terminal")
            accepted_count = quarantined_count = 0
            result_ids: list[dict[str, Any]] = []
            reason_codes: set[str] = set()
            for item in items:
                if item.conversation is not None:
                    result = self._import_conversation(
                        connection, tenant_id, item.conversation, item.identity_sha256,
                    )
                    connection.execute(text(
                        "UPDATE eidos_import_request_items SET import_id=:import_id WHERE tenant_id=:tenant AND request_id=:request AND item_order=:order"
                    ), {"import_id": result.import_id, "tenant": tenant_id, "request": request_id, "order": item.item_order})
                    result_item = {"item_order": item.item_order, "import_id": str(result.import_id)}
                    if item.native_disposition is not None:
                        result_item["native_disposition"] = item.native_disposition
                    result_ids.append(result_item)
                    if result.status == "accepted":
                        accepted_count += 1
                    else:
                        quarantined_count += 1
                        reason_codes.add("identity_conflict")
                else:
                    assert item.quarantine is not None
                    self._observe_identity_digest(connection, tenant_id, item.source_id,
                                                  item.source_revision, item.source_sha256)
                    result = self._record_quarantine(connection, tenant_id, item.quarantine)
                    quarantined_count += 1
                    reason_codes.add("parser_quarantine")
                    result_item = {
                        "item_order": item.item_order,
                        "quarantine_record_id": str(result.record_id),
                    }
                    if item.native_disposition is not None:
                        result_item["native_disposition"] = item.native_disposition
                    result_ids.append(result_item)
                    connection.execute(text(
                        "UPDATE eidos_import_request_items SET quarantine_record_id=:record_id WHERE tenant_id=:tenant AND request_id=:request AND item_order=:order"
                    ), {"record_id": result.record_id, "tenant": tenant_id, "request": request_id, "order": item.item_order})
            status = ("completed_with_errors" if accepted_count and quarantined_count
                      else "completed" if accepted_count else "quarantined")
            reason_code = "identity_conflict" if "identity_conflict" in reason_codes else (
                "parser_quarantine" if reason_codes else None)
            connection.execute(text(
                "UPDATE eidos_import_requests SET status=:status,updated_at=clock_timestamp() "
                "WHERE tenant_id=:tenant AND request_id=:request"
            ), {"status": status, "tenant": tenant_id, "request": request_id})
            connection.execute(text(
                "UPDATE eidos_import_jobs SET state=:status,lease_token=NULL,lease_expires_at=NULL,"
                "outcome_status=:status,result_ids=:result_ids,reason_code=:reason,updated_at=clock_timestamp() "
                "WHERE tenant_id=:tenant AND request_id=:request"
            ).bindparams(bindparam("result_ids", type_=JSON)), {
                "status": status, "result_ids": result_ids, "reason": reason_code,
                "tenant": tenant_id, "request": request_id,
            })
            event_id = uuid4()
            connection.execute(text(
                "INSERT INTO eidos_import_outbox (tenant_id,event_id,request_id,state,outcome_status,result_ids,reason_code) "
                "VALUES (:tenant,:event,:request,'pending',:status,:result_ids,:reason)"
            ).bindparams(bindparam("result_ids", type_=JSON)), {
                "tenant": tenant_id, "event": event_id, "request": request_id,
                "status": status, "result_ids": result_ids, "reason": reason_code,
            })
            return RequestResult(request_id, fingerprint, status, False)

    def process_request(self, tenant_id: str, request_id: str, payloads: Sequence[bytes], *,
                        import_intents: Sequence[str] | None = None) -> RequestResult:
        """Synchronously claim and finalize one durable tenant-scoped import job."""
        tenant_id, request_id = _required_tenant(tenant_id), _required_request_id(request_id)
        items = _prepare_items(payloads, import_intents)
        return self._execute_request_items(tenant_id, request_id, items)

    def prepare_native_request(
        self, tenant_id: str, request_id: str,
        items: Sequence[NativeRequestItem | IngestedConversation],
    ) -> RequestResult:
        """Prepare accepted, duplicate, and abstained native items as one request."""
        tenant_id, request_id = _required_tenant(tenant_id), _required_request_id(request_id)
        return self._prepare_request_items(
            tenant_id, request_id, _prepare_native_request_items(items),
        )

    def process_native_request(
        self, tenant_id: str, request_id: str,
        items: Sequence[NativeRequestItem | IngestedConversation],
    ) -> RequestResult:
        """Persist already-parsed native conversations through the request/job path.

        Native provenance supplies the exact original export-file digest and
        locator; conversations are not serialized and reparsed as internal M1
        documents. File and conversation identities remain distinct request items.
        """
        tenant_id, request_id = _required_tenant(tenant_id), _required_request_id(request_id)
        prepared = _prepare_native_request_items(items)
        return self._execute_request_items(tenant_id, request_id, prepared)

    def _execute_request_items(
        self, tenant_id: str, request_id: str, items: Sequence[_RequestItem],
    ) -> RequestResult:
        fingerprint = _request_fingerprint(items)
        claim = self._claim_import_job(tenant_id, request_id, items, fingerprint, 60)
        if claim.state == "busy":
            raise ImportJobBusyError("import request has a live worker lease")
        if claim.state != "claimed":
            return RequestResult(request_id, fingerprint, claim.outcome_status or claim.state, True)
        assert claim.lease_token is not None
        return self._finalize_import_job(tenant_id, request_id, items, fingerprint, claim.lease_token)

    def pending_import_events(self, tenant_id: str, limit: int = 100) -> list[dict[str, Any]]:
        tenant_id = _required_tenant(tenant_id)
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 500:
            raise ValueError("limit must be between 1 and 500")
        with self._engine.begin() as connection:
            _set_tenant(connection, tenant_id)
            return [dict(row) for row in connection.execute(text(
                "SELECT event_id,request_id,outcome_status,result_ids,reason_code,created_at "
                "FROM eidos_import_outbox WHERE tenant_id=:tenant AND state='pending' "
                "ORDER BY created_at,event_id LIMIT :limit"
            ), {"tenant": tenant_id, "limit": limit}).mappings()]

    def ack_import_event(self, tenant_id: str, event_id: UUID) -> bool:
        tenant_id = _required_tenant(tenant_id)
        with self._engine.begin() as connection:
            _set_tenant(connection, tenant_id)
            row = connection.execute(text(
                "SELECT state FROM eidos_import_outbox WHERE tenant_id=:tenant AND event_id=:event FOR UPDATE"
            ), {"tenant": tenant_id, "event": event_id}).mappings().first()
            if row is None or row["state"] == "revoked":
                return False
            if row["state"] == "acked":
                return True
            connection.execute(text(
                "UPDATE eidos_import_outbox SET state='acked',acked_at=clock_timestamp() "
                "WHERE tenant_id=:tenant AND event_id=:event"
            ), {"tenant": tenant_id, "event": event_id})
            return True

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

    def persist_parser_quarantines(
        self, tenant_id: str, records: Sequence[QuarantineRecord]
    ) -> tuple[QuarantineResult, ...]:
        """Persist parser quarantine results without imports, preserving input order."""
        tenant_id = _required_tenant(tenant_id)
        with self._engine.begin() as connection:
            _set_tenant(connection, tenant_id)
            identities = sorted({(tenant_id, r.source_id, r.source_revision) for r in records
                                 if r.source_id is not None and r.source_revision is not None})
            for lock_tenant, source_id, revision in identities:
                _lock_identity(connection, lock_tenant, source_id, revision)
            for record in records:
                self._observe_identity_digest(connection, tenant_id, record.source_id,
                                              record.source_revision, record.source_sha256_utf8)
            return tuple(self._record_quarantine(connection, tenant_id, record) for record in records)

    @staticmethod
    def _observe_identity_digest(connection: Any, tenant_id: str, source_id: str | None,
                                 revision: str | None, digest: str) -> None:
        if not source_id or not revision or not _valid_digest(digest):
            return
        row = connection.execute(text(
            "SELECT source_sha256, conflicted FROM eidos_source_identity_fences "
            "WHERE tenant_id=:tenant AND source_id=:source AND source_revision=:revision FOR UPDATE"
        ), {"tenant": tenant_id, "source": source_id, "revision": revision}).mappings().first()
        if row is None:
            connection.execute(text(
                "INSERT INTO eidos_source_identity_fences (tenant_id,source_id,source_revision,source_sha256) "
                "VALUES (:tenant,:source,:revision,:digest)"
            ), {"tenant": tenant_id, "source": source_id, "revision": revision, "digest": digest})
        elif row["source_sha256"] != digest:
            connection.execute(text(
                "UPDATE eidos_source_identity_fences SET source_sha256=NULL,conflicted=true "
                "WHERE tenant_id=:tenant AND source_id=:source AND source_revision=:revision"
            ), {"tenant": tenant_id, "source": source_id, "revision": revision})

    @staticmethod
    def _record_quarantine(connection: Any, tenant_id: str, record: QuarantineRecord) -> QuarantineResult:
        record_id = uuid4()
        if record.source_sha256_utf8:
            inserted = connection.execute(
                text(
                    "INSERT INTO eidos_parser_quarantine_records "
                    "(tenant_id, quarantine_record_id, source_id, source_revision, source_sha256_utf8, reason) "
                    "VALUES (:tenant_id, :record_id, :source_id, :source_revision, :digest, :reason) "
                    "ON CONFLICT (tenant_id, source_sha256_utf8, source_id, source_revision) "
                    "WHERE source_sha256_utf8 <> '' DO NOTHING "
                    "RETURNING quarantine_record_id"
                ),
                {
                    "tenant_id": tenant_id,
                    "record_id": record_id,
                    "source_id": record.source_id,
                    "source_revision": record.source_revision,
                    "digest": record.source_sha256_utf8,
                    "reason": record.reason,
                },
            ).scalar_one_or_none()
            if inserted is not None:
                return QuarantineResult(inserted, "stored", False)
            existing_id = connection.execute(
                text(
                    "SELECT quarantine_record_id FROM eidos_parser_quarantine_records "
                    "WHERE tenant_id = :tenant_id AND source_sha256_utf8 = :digest "
                    "AND source_id IS NOT DISTINCT FROM :source_id "
                    "AND source_revision IS NOT DISTINCT FROM :source_revision"
                ),
                {
                    "tenant_id": tenant_id,
                    "digest": record.source_sha256_utf8,
                    "source_id": record.source_id,
                    "source_revision": record.source_revision,
                },
            ).scalar_one()
            return QuarantineResult(existing_id, "replayed", True)

        connection.execute(
            text(
                "INSERT INTO eidos_parser_quarantine_records "
                "(tenant_id, quarantine_record_id, source_id, source_revision, source_sha256_utf8, reason) "
                "VALUES (:tenant_id, :record_id, :source_id, :source_revision, :digest, :reason)"
            ),
            {
                "tenant_id": tenant_id,
                "record_id": record_id,
                "source_id": record.source_id,
                "source_revision": record.source_revision,
                "digest": record.source_sha256_utf8,
                "reason": record.reason,
            },
        )
        return QuarantineResult(record_id, "stored", False)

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

    def _quarantine_conflict(
        self, connection: Any, tenant_id: str, conversation: IngestedConversation,
        identity_sha256: str | None = None,
        reason: str = "conflicting payload for existing source ID and revision",
    ) -> ImportResult:
        provenance = conversation.provenance
        identity_sha256 = identity_sha256 or provenance.source_sha256_utf8
        time_digest = _canonical_sha256(_source_time_metadata(conversation))
        previous = connection.execute(text(
            "SELECT import_id FROM eidos_imports WHERE tenant_id=:tenant AND source_id=:source "
            "AND source_revision=:revision AND identity_sha256=:identity AND import_intent=:intent "
            "AND parser_version=:parser AND contract_version=:contract AND source_time_metadata_sha256=:time_digest "
            "AND status='quarantined'"
        ), {"tenant": tenant_id, "source": provenance.source_id, "revision": provenance.source_revision,
            "identity": identity_sha256, "intent": provenance.import_intent,
            "parser": provenance.parser_version, "contract": provenance.contract_version,
            "time_digest": time_digest}).scalar_one_or_none()
        if previous:
            return ImportResult(previous, "quarantined", True, reason)
        import_id = uuid4()
        connection.execute(
            text(
                "INSERT INTO eidos_imports (tenant_id, import_id, source_id, source_revision, source_kind, "
                "source_locator, source_sha256, identity_sha256, import_intent, contract_version, parser_version, conversation_id, status, quarantine_reason, source_time_metadata_sha256) "
                "VALUES (:tenant_id, :import_id, :source_id, :source_revision, :source_kind, :source_locator, "
                ":source_sha256, :identity_sha256, :import_intent, :contract_version, :parser_version, :conversation_id, 'quarantined', :reason, :time_digest)"
            ),
            {
                "tenant_id": tenant_id,
                "import_id": import_id,
                "source_id": provenance.source_id,
                "source_revision": provenance.source_revision,
                "source_kind": provenance.source_kind,
                "source_locator": provenance.source_locator,
                "source_sha256": provenance.source_sha256_utf8,
                "identity_sha256": identity_sha256,
                "import_intent": provenance.import_intent,
                "contract_version": provenance.contract_version,
                "parser_version": provenance.parser_version,
                "conversation_id": conversation.conversation_id,
                "reason": reason,
                "time_digest": time_digest,
            },
        )
        connection.execute(
            text(
                "INSERT INTO eidos_quarantine_records "
                "(tenant_id, import_id, record_order, reason) VALUES (:tenant_id, :import_id, 0, :reason)"
            ),
            {"tenant_id": tenant_id, "import_id": import_id, "reason": reason},
        )
        return ImportResult(import_id, "quarantined", False, reason)

    @staticmethod
    def _insert_messages(connection: Any, tenant_id: str, import_id: UUID, conversation: IngestedConversation) -> None:
        message_rows = []
        part_rows = []
        for message in conversation.messages:
            known = message.source_time_utc is not None
            message_rows.append({
                    "tenant_id": tenant_id,
                    "import_id": import_id,
                    "conversation_id": conversation.conversation_id,
                    "source_message_id": message.source_message_id,
                    "message_order": message.order,
                    "role": message.role,
                    "locator": message.locator,
                    "source_time_original": message.source_time_original,
                    "source_time_zone": message.source_time_zone,
                    "source_time_utc": _parse_utc(message.source_time_utc),
                    "source_time_state": "known" if known else "unknown",
                })
            for part_order, part in enumerate(message.content_parts):
                part_rows.append({
                    "tenant_id": tenant_id,
                    "import_id": import_id,
                    "source_message_id": message.source_message_id,
                    "content_part_id": part["content_part_id"],
                    "part_order": part_order,
                    "part_type": part["type"],
                    "text_content": part.get("text", ""),
                    "part_data": dict(part),
                })
        if message_rows:
            connection.execute(text(
                    "INSERT INTO eidos_messages (tenant_id, import_id, conversation_id, source_message_id, message_order, "
                    "role, locator, source_time_original, source_time_zone, source_time_utc, source_time_state) "
                    "VALUES (:tenant_id, :import_id, :conversation_id, :source_message_id, :message_order, :role, :locator, "
                    ":source_time_original, :source_time_zone, :source_time_utc, :source_time_state)"
                ), message_rows)
        if part_rows:
            connection.execute(
                    text(
                        "INSERT INTO eidos_content_parts (tenant_id, import_id, source_message_id, content_part_id, "
                        "part_order, part_type, text_content, part_data) VALUES (:tenant_id, :import_id, :source_message_id, "
                        ":content_part_id, :part_order, :part_type, :text_content, :part_data)"
                    ).bindparams(bindparam("part_data", type_=JSON)),
                    part_rows,
                )

    @staticmethod
    def _insert_evidence(connection: Any, tenant_id: str, import_id: UUID, conversation: IngestedConversation) -> None:
        messages_by_id: dict[str, Any] = {}
        parts_by_key: dict[tuple[str, str], Any] = {}
        for candidate in conversation.messages:
            if candidate.source_message_id in messages_by_id:
                continue
            messages_by_id[candidate.source_message_id] = candidate
            for candidate_part in candidate.content_parts:
                parts_by_key.setdefault(
                    (candidate.source_message_id, candidate_part["content_part_id"]), candidate_part
                )
        for span in conversation.evidence_spans:
            message = messages_by_id.get(span.source_message_id)
            if message is None:
                raise StopIteration
            part = parts_by_key.get((span.source_message_id, span.content_part_id))
            if part is None:
                raise StopIteration
            exact = part.get("text", "")[span.start : span.end]
            if exact != span.text or sha256(exact.encode("utf-8")).hexdigest() != span.sha256_utf8:
                raise ValueError(f"evidence span failed storage validation: {span.evidence_id}")
            if message.role != "user":
                raise ValueError(f"non-user evidence cannot be persisted: {span.evidence_id}")
            connection.execute(
                text(
                    "INSERT INTO eidos_evidence_spans (tenant_id, import_id, evidence_id, source_message_id, source_role, content_part_id, "
                    "start_offset, end_offset, exact_text, text_sha256) VALUES (:tenant_id, :import_id, :evidence_id, "
                    ":source_message_id, 'user', :content_part_id, :start_offset, :end_offset, :exact_text, :text_sha256)"
                ),
                {
                    "tenant_id": tenant_id,
                    "import_id": import_id,
                    "evidence_id": span.evidence_id,
                    "source_message_id": span.source_message_id,
                    "content_part_id": span.content_part_id,
                    "start_offset": span.start,
                    "end_offset": span.end,
                    "exact_text": span.text,
                    "text_sha256": span.sha256_utf8,
                },
            )

    @staticmethod
    def _insert_quarantined_evidence(connection: Any, tenant_id: str, import_id: UUID, conversation: IngestedConversation) -> None:
        for order, item in enumerate(conversation.quarantined_evidence):
            connection.execute(
                text(
                    "INSERT INTO eidos_quarantine_records (tenant_id, import_id, record_order, evidence_id, "
                    "source_message_id, content_part_id, reason) VALUES (:tenant_id, :import_id, :record_order, "
                    ":evidence_id, :source_message_id, :content_part_id, :reason)"
                ),
                {
                    "tenant_id": tenant_id,
                    "import_id": import_id,
                    "record_order": order,
                    "evidence_id": item.evidence_id,
                    "source_message_id": item.source_message_id,
                    "content_part_id": item.content_part_id,
                    "reason": item.reason,
                },
            )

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
