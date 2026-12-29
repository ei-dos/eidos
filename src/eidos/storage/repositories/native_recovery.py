"""Atomic, local-only recovery of a previously quarantined Native batch.

Original request and outbox history is retained. Existing accepted imports are
never reimported. The replacement alias shares the exact approved source
namespace, file digest, revision and locator.
"""
from __future__ import annotations

import json
from dataclasses import replace
from uuid import uuid4

from sqlalchemy import JSON, bindparam, text

from . import common
from .common import _prepare_native_request_items, _request_fingerprint, _set_tenant


def recovery_request_id(original: str) -> str:
    return original + "-repair-v1"


def recovery_action(previous: dict, item) -> str:
    """Select only an exact, previously unsupported, now usable item."""
    if (previous["source_id"] != item.source_id
            or previous["source_revision"] != item.source_revision
            or previous["source_sha256"] != item.source_sha256
            or previous["source_locator"] != item.source_locator):
        raise ValueError("previous Native item identity differs")
    if previous["status"] in {"completed", "completed_with_errors"} and previous["import_id"]:
        if item.disposition not in {"accepted", "duplicate"}:
            raise ValueError("previous accepted item no longer converts")
        return "keep_accepted"
    if (previous["status"] != "quarantined" or previous["native_disposition"] != "abstained"
            or previous["reason"] != "native_conversation_unsupported"
            or not previous["quarantine_record_id"] or previous["import_id"]):
        raise ValueError("previous Native item is not an eligible parser quarantine")
    if item.disposition == "abstained":
        return "keep_quarantined"
    if item.disposition != "accepted" or item.conversation is None:
        raise ValueError("recovery needs one exact accepted Native conversation")
    return "repair"


def recover_completed_native_batch(repository, *, tenant_id, job_id, expected_intent, items, authorize):
    """Publish all repairs and the new checkpoint together, or roll them all back.

    authorize is the fresh owner-local rights gate; it must cover both the
    original and replacement alias. The verified old quarantine's file digest
    is promoted to the new conversation identity digest only under its lock;
    any conflict, deletion, prior accepted import or changed source fails closed.
    """
    with repository._engine.begin() as connection:
        _set_tenant(connection, tenant_id)
        common._lock_identities(connection, [(tenant_id, i.source_id, i.source_revision) for i in items])
        job = connection.execute(text(
            "SELECT intent,state,checkpoint FROM eidos_pilot_admin_jobs "
            "WHERE tenant_id=:tenant AND job_id=:job FOR UPDATE"
        ), {"tenant": tenant_id, "job": job_id}).mappings().one()
        intent, cp = job["intent"], job["checkpoint"]
        if (job["state"] != "completed" or intent != expected_intent
                or intent.get("kind") != "native_local_import" or cp.get("phase") != "completed"):
            raise ValueError("completed approved local job is unavailable")
        total = len(items)
        namespace = intent["request_id"]
        if (intent["export_namespace"] != namespace or cp.get("items_total") != total
                or cp.get("items_completed") != total or cp.get("completed_item_orders") != list(range(total))):
            raise ValueError("completed batch identity is inconsistent")
        aliases = cp.get("item_request_ids")
        if not isinstance(aliases, list) or len(aliases) != total:
            raise ValueError("completed batch aliases are inconsistent")
        if cp.get("native_recovery_version") == "opaque-envelope-repair-v1":
            for index, item in enumerate(items):
                original = f"{namespace}-item-{index:04d}"
                if aliases[index] not in {original, recovery_request_id(original)} or not authorize(item, aliases[index]):
                    raise ValueError("recovered batch alias or authorization changed")
            return {"repaired": cp["recovered_items"], "accepted": cp["accepted_items"], "quarantined": cp["quarantined_items"], "replayed": True}
        if aliases != [f"{namespace}-item-{i:04d}" for i in range(total)]:
            raise ValueError("unknown prior checkpoint aliases")
        old_accepted = old_quarantined = 0
        repaired = 0
        next_aliases = list(aliases)
        for index, (alias, item) in enumerate(zip(aliases, items, strict=True)):
            if not authorize(item, alias):
                raise PermissionError("approved source rights changed")
            params = {"tenant":tenant_id,"request":alias}
            prev = connection.execute(text(
                "SELECT r.status,i.source_id,i.source_revision,i.source_sha256,i.source_locator,"
                "i.identity_sha256,i.native_disposition,i.import_id,i.quarantine_record_id,q.reason "
                "FROM eidos_import_requests r JOIN eidos_import_request_items i "
                "ON i.tenant_id=r.tenant_id AND i.request_id=r.request_id "
                "LEFT JOIN eidos_parser_quarantine_records q ON q.tenant_id=i.tenant_id "
                "AND q.quarantine_record_id=i.quarantine_record_id "
                "WHERE r.tenant_id=:tenant AND r.request_id=:request AND i.item_order=0 FOR UPDATE OF r,i"
            ),params).mappings().one()
            action = recovery_action(prev,item)
            if action == "keep_accepted":
                old_accepted += 1
                if not connection.execute(text("SELECT 1 FROM eidos_imports WHERE tenant_id=:tenant AND import_id=:id AND status='accepted'"),
                                          {"tenant":tenant_id,"id":prev["import_id"]}).scalar_one_or_none():
                    raise ValueError("previous accepted import is unavailable")
                continue
            old_quarantined += 1
            if action == "keep_quarantined":continue
            new_alias = recovery_request_id(alias)
            if not authorize(item,new_alias):
                raise PermissionError("replacement alias rights unavailable")
            # A historical abstention stored the containing file digest as its
            # provisional identity. The exact old request and lack of imports
            # prove this is a parser repair, not an edited source.
            prepared = _prepare_native_request_items((replace(item,item_order=0),))[0]
            if prev["identity_sha256"] != item.source_sha256:
                raise ValueError("previous quarantine identity is not the exact file digest")
            identity_params={"tenant":tenant_id,"source":item.source_id,"revision":item.source_revision}
            fence=connection.execute(text("SELECT source_sha256,conflicted FROM eidos_source_identity_fences WHERE tenant_id=:tenant AND source_id=:source AND source_revision=:revision FOR UPDATE"),identity_params).mappings().one()
            if fence["conflicted"] or fence["source_sha256"] != item.source_sha256:
                raise ValueError("source identity conflict prevents recovery")
            if connection.execute(text("SELECT 1 FROM eidos_imports WHERE tenant_id=:tenant AND source_id=:source AND source_revision=:revision LIMIT 1"),identity_params).scalar_one_or_none():
                raise ValueError("source identity already has a retained import")
            connection.execute(text("UPDATE eidos_source_identity_fences SET source_sha256=:digest WHERE tenant_id=:tenant AND source_id=:source AND source_revision=:revision AND NOT conflicted"),
                {**identity_params,"digest":prepared.identity_sha256})
            result=repository._import_conversation(connection,tenant_id,prepared.conversation,prepared.identity_sha256)
            if result.status != "accepted":
                raise ValueError("approved parser repair was not accepted")
            fingerprint=_request_fingerprint((prepared,))
            result_ids=[{"item_order":0,"import_id":str(result.import_id),"native_disposition":"accepted"}]
            values={"tenant":tenant_id,"request":new_alias,"fingerprint":fingerprint,
                    "source":prepared.source_id,"revision":prepared.source_revision,
                    "digest":prepared.source_sha256,"identity":prepared.identity_sha256,"locator":prepared.source_locator,
                    "intent":prepared.import_intent,"parser":prepared.parser_version,"contract":prepared.contract_version,
                    "metadata":prepared.source_time_metadata,"id":result.import_id,"results":result_ids,"event":uuid4()}
            connection.execute(text("INSERT INTO eidos_import_requests(tenant_id,request_id,fingerprint,status) VALUES(:tenant,:request,:fingerprint,'completed')"),values)
            connection.execute(text(
                "INSERT INTO eidos_import_request_items(tenant_id,request_id,item_order,source_id,source_revision,source_sha256,"
                "identity_sha256,source_locator,native_disposition,import_intent,parser_version,contract_version,source_time_metadata,import_id) "
                "VALUES(:tenant,:request,0,:source,:revision,:digest,:identity,:locator,'accepted',:intent,:parser,:contract,:metadata,:id)"
            ).bindparams(bindparam("metadata",type_=JSON)),values)
            connection.execute(text("INSERT INTO eidos_import_jobs(tenant_id,request_id,fingerprint,state,attempt,outcome_status,result_ids) VALUES(:tenant,:request,:fingerprint,'completed',1,'completed',:results)").bindparams(bindparam("results",type_=JSON)),values)
            connection.execute(text("INSERT INTO eidos_import_outbox(tenant_id,event_id,request_id,state,outcome_status,result_ids) VALUES(:tenant,:event,:request,'pending','completed',:results)").bindparams(bindparam("results",type_=JSON)),values)
            next_aliases[index]=new_alias
            repaired += 1
        if old_accepted != cp.get("accepted_items") or old_quarantined != cp.get("quarantined_items"):
            raise ValueError("previous checkpoint counts do not match stored requests")
        if any(not authorize(item,alias) for item,alias in zip(items,next_aliases,strict=True)):
            raise PermissionError("approved local rights changed before publication")
        accepted=old_accepted+repaired; quarantined=old_quarantined-repaired
        checkpoint={**cp,"item_request_ids":next_aliases,"native_recovery_version":"opaque-envelope-repair-v1",
                    "recovered_items":repaired,"accepted_items":accepted,"quarantined_items":quarantined,
                    "request_status":"completed_with_errors" if accepted and quarantined else "completed" if accepted else "quarantined"}
        connection.execute(text("UPDATE eidos_pilot_admin_jobs SET checkpoint=CAST(:checkpoint AS jsonb),updated_at=clock_timestamp() WHERE tenant_id=:tenant AND job_id=:job AND state='completed'"),
            {"checkpoint":json.dumps(checkpoint),"tenant":tenant_id,"job":job_id})
        return {"repaired":repaired,"accepted":accepted,"quarantined":quarantined,"replayed":False}
