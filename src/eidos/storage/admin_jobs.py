"""Durable, tenant-scoped storage for synthetic pilot Admin jobs."""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import text
from sqlalchemy.engine import Engine

from eidos.storage.pilot_identity import APPROVED_PILOT_PROFILE_ID

_MAX_JSON_BYTES = 16_384
_FAILURE_CODE = re.compile(r"[a-z0-9][a-z0-9_.-]{0,63}\Z")


class PilotAdminJobError(ValueError):
    """A job request is invalid or its state no longer permits the operation."""


class PilotAdminJobConflict(PilotAdminJobError):
    """An idempotency key or lease conflicts with persisted job state."""


@dataclass(frozen=True)
class PilotAdminJob:
    job_id: UUID
    tenant_id: str
    profile_id: str
    idempotency_key: str
    intent: dict[str, Any]
    intent_sha256: str
    state: str
    checkpoint: dict[str, Any]
    attempt: int
    lease_token: UUID | None
    lease_expires_at: datetime | None
    failure_code: str | None


def _required(value: str, name: str, limit: int = 200) -> str:
    if not isinstance(value, str) or not value or value != value.strip() or len(value) > limit:
        raise PilotAdminJobError(f"{name} must be a non-empty bounded string")
    return value


def _json_object(value: Mapping[str, Any], name: str) -> tuple[dict[str, Any], str]:
    if not isinstance(value, Mapping):
        raise PilotAdminJobError(f"{name} must be an object")
    try:
        encoded = json.dumps(dict(value), sort_keys=True, separators=(",", ":"), allow_nan=False)
    except (TypeError, ValueError) as exc:
        raise PilotAdminJobError(f"{name} must contain JSON-safe metadata") from exc
    if len(encoded.encode("utf-8")) > _MAX_JSON_BYTES:
        raise PilotAdminJobError(f"{name} exceeds the bounded metadata size")
    normalized = json.loads(encoded)
    return normalized, hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def _tenant(connection, tenant_id: str) -> None:
    connection.execute(text("SELECT set_config('eidos.tenant_id',:tenant,true)"),
                       {"tenant": tenant_id})


def _job(row) -> PilotAdminJob:
    return PilotAdminJob(
        job_id=row["job_id"], tenant_id=row["tenant_id"], profile_id=row["profile_id"],
        idempotency_key=row["idempotency_key"], intent=row["intent"],
        intent_sha256=row["intent_sha256"], state=row["state"], checkpoint=row["checkpoint"],
        attempt=row["attempt"], lease_token=row["lease_token"],
        lease_expires_at=row["lease_expires_at"], failure_code=row["failure_code"],
    )


class PilotAdminJobStore:
    """Persist job intent and checkpoints; every operation is tenant fenced."""

    def __init__(self, engine: Engine):
        self.engine = engine

    @staticmethod
    def _scope(tenant_id: str, profile_id: str) -> tuple[str, str]:
        tenant_id = _required(tenant_id, "tenant_id")
        profile_id = _required(profile_id, "profile_id")
        if profile_id != APPROVED_PILOT_PROFILE_ID:
            raise PilotAdminJobError("job profile is not the approved local pilot profile")
        return tenant_id, profile_id

    def register_job(
        self, *, tenant_id: str, profile_id: str, idempotency_key: str,
        intent: Mapping[str, Any],
    ) -> PilotAdminJob:
        tenant_id, profile_id = self._scope(tenant_id, profile_id)
        idempotency_key = _required(idempotency_key, "idempotency_key")
        normalized_intent, intent_sha256 = _json_object(intent, "intent")
        with self.engine.begin() as connection:
            _tenant(connection, tenant_id)
            connection.execute(text(
                "INSERT INTO eidos_pilot_admin_jobs "
                "(tenant_id,profile_id,job_id,idempotency_key,intent,intent_sha256) "
                "VALUES (:tenant,:profile,:job,:key,CAST(:intent AS jsonb),:digest) "
                "ON CONFLICT (tenant_id,profile_id,idempotency_key) DO NOTHING"
            ), {"tenant": tenant_id, "profile": profile_id, "job": uuid4(),
                "key": idempotency_key, "intent": json.dumps(normalized_intent),
                "digest": intent_sha256})
            row = connection.execute(text(
                "SELECT * FROM eidos_pilot_admin_jobs "
                "WHERE tenant_id=:tenant AND profile_id=:profile AND idempotency_key=:key FOR UPDATE"
            ), {"tenant": tenant_id, "profile": profile_id, "key": idempotency_key}).mappings().one()
            if row["intent_sha256"] != intent_sha256:
                raise PilotAdminJobConflict("idempotency key already names a different job intent")
            return _job(row)

    def get_job(self, tenant_id: str, job_id: UUID) -> PilotAdminJob | None:
        tenant_id = _required(tenant_id, "tenant_id")
        with self.engine.connect() as connection:
            _tenant(connection, tenant_id)
            row = connection.execute(text(
                "SELECT * FROM eidos_pilot_admin_jobs WHERE tenant_id=:tenant AND job_id=:job"
            ), {"tenant": tenant_id, "job": job_id}).mappings().first()
            return _job(row) if row is not None else None

    def list_jobs(self, tenant_id: str, profile_id: str, *, limit: int = 50) -> tuple[PilotAdminJob, ...]:
        tenant_id, profile_id = self._scope(tenant_id, profile_id)
        if not isinstance(limit, int) or isinstance(limit, bool) or not 1 <= limit <= 100:
            raise PilotAdminJobError("limit must be an integer from 1 through 100")
        with self.engine.connect() as connection:
            _tenant(connection, tenant_id)
            rows = connection.execute(text(
                "SELECT * FROM eidos_pilot_admin_jobs WHERE tenant_id=:tenant "
                "AND profile_id=:profile AND state<>'deleted' "
                "ORDER BY created_at DESC,job_id DESC LIMIT :limit"
            ), {"tenant": tenant_id, "profile": profile_id, "limit": limit}).mappings().all()
            return tuple(_job(row) for row in rows)

    def save_checkpoint(
        self, tenant_id: str, job_id: UUID, checkpoint: Mapping[str, Any], *,
        lease_token: UUID | None = None,
    ) -> PilotAdminJob:
        tenant_id = _required(tenant_id, "tenant_id")
        normalized, _ = _json_object(checkpoint, "checkpoint")
        with self.engine.begin() as connection:
            _tenant(connection, tenant_id)
            if lease_token is None:
                condition = "state='pending' AND lease_token IS NULL"
                params = {"tenant": tenant_id, "job": job_id}
            else:
                condition = ("state='running' AND lease_token=:token "
                             "AND lease_expires_at>clock_timestamp()")
                params = {"tenant": tenant_id, "job": job_id, "token": lease_token}
            row = connection.execute(text(
                "UPDATE eidos_pilot_admin_jobs SET checkpoint=CAST(:checkpoint AS jsonb),"
                "updated_at=clock_timestamp() WHERE tenant_id=:tenant AND job_id=:job AND "
                + condition + " RETURNING *"
            ), {**params, "checkpoint": json.dumps(normalized)}).mappings().first()
            if row is None:
                raise PilotAdminJobConflict("checkpoint update requires a pending job or current lease")
            return _job(row)

    def claim_job(self, tenant_id: str, job_id: UUID, *, lease_seconds: int = 60) -> PilotAdminJob:
        tenant_id = _required(tenant_id, "tenant_id")
        if not isinstance(lease_seconds, int) or isinstance(lease_seconds, bool) or not 1 <= lease_seconds <= 3600:
            raise PilotAdminJobError("lease_seconds must be an integer from 1 through 3600")
        with self.engine.begin() as connection:
            _tenant(connection, tenant_id)
            current = connection.execute(text(
                "SELECT state,lease_expires_at>clock_timestamp() AS lease_live "
                "FROM eidos_pilot_admin_jobs "
                "WHERE tenant_id=:tenant AND job_id=:job FOR UPDATE"
            ), {"tenant": tenant_id, "job": job_id}).mappings().first()
            if current is None:
                raise PilotAdminJobError("job not found")
            if current["state"] not in {"pending", "running"}:
                raise PilotAdminJobConflict("job is not claimable")
            if current["state"] == "running" and current["lease_live"]:
                raise PilotAdminJobConflict("job lease is still active")
            row = connection.execute(text(
                "UPDATE eidos_pilot_admin_jobs SET state='running',attempt=attempt+1,"
                "lease_token=:token,lease_expires_at=clock_timestamp()+make_interval(secs=>:seconds),"
                "updated_at=clock_timestamp() WHERE tenant_id=:tenant AND job_id=:job RETURNING *"
            ), {"tenant": tenant_id, "job": job_id, "token": uuid4(),
                "seconds": lease_seconds}).mappings().one()
            return _job(row)

    def renew_lease(
        self, tenant_id: str, job_id: UUID, lease_token: UUID, *, lease_seconds: int = 60,
    ) -> PilotAdminJob:
        tenant_id = _required(tenant_id, "tenant_id")
        if not isinstance(lease_seconds, int) or isinstance(lease_seconds, bool) or not 1 <= lease_seconds <= 3600:
            raise PilotAdminJobError("lease_seconds must be an integer from 1 through 3600")
        with self.engine.begin() as connection:
            _tenant(connection, tenant_id)
            row = connection.execute(text(
                "UPDATE eidos_pilot_admin_jobs SET "
                "lease_expires_at=clock_timestamp()+make_interval(secs=>:seconds),"
                "updated_at=clock_timestamp() WHERE tenant_id=:tenant AND job_id=:job "
                "AND state='running' AND lease_token=:token "
                "AND lease_expires_at>clock_timestamp() RETURNING *"
            ), {"tenant": tenant_id, "job": job_id, "token": lease_token,
                "seconds": lease_seconds}).mappings().first()
            if row is None:
                raise PilotAdminJobConflict("job lease is stale or expired")
            return _job(row)

    def fail_job(self, tenant_id: str, job_id: UUID, lease_token: UUID, failure_code: str) -> PilotAdminJob:
        tenant_id = _required(tenant_id, "tenant_id")
        if not isinstance(failure_code, str) or not _FAILURE_CODE.fullmatch(failure_code):
            raise PilotAdminJobError("failure_code must be a bounded non-sensitive code")
        with self.engine.begin() as connection:
            _tenant(connection, tenant_id)
            row = connection.execute(text(
                "UPDATE eidos_pilot_admin_jobs SET state='failed',failure_code=:failure,"
                "lease_token=NULL,lease_expires_at=NULL,updated_at=clock_timestamp() "
                "WHERE tenant_id=:tenant AND job_id=:job AND state='running' "
                "AND lease_token=:token AND lease_expires_at>clock_timestamp() RETURNING *"
            ), {"tenant": tenant_id, "job": job_id, "token": lease_token,
                "failure": failure_code}).mappings().first()
            if row is None:
                raise PilotAdminJobConflict("job lease is stale or expired")
            return _job(row)

    def retry_job(self, tenant_id: str, job_id: UUID) -> PilotAdminJob:
        tenant_id = _required(tenant_id, "tenant_id")
        with self.engine.begin() as connection:
            _tenant(connection, tenant_id)
            row = connection.execute(text(
                "UPDATE eidos_pilot_admin_jobs SET state='pending',failure_code=NULL,"
                "updated_at=clock_timestamp() WHERE tenant_id=:tenant AND job_id=:job "
                "AND state='failed' RETURNING *"
            ), {"tenant": tenant_id, "job": job_id}).mappings().first()
            if row is None:
                raise PilotAdminJobConflict("only failed jobs can be retried")
            return _job(row)

    def cancel_job(self, tenant_id: str, job_id: UUID) -> bool:
        tenant_id = _required(tenant_id, "tenant_id")
        with self.engine.begin() as connection:
            _tenant(connection, tenant_id)
            result = connection.execute(text(
                "UPDATE eidos_pilot_admin_jobs SET state='cancelled',lease_token=NULL,"
                "lease_expires_at=NULL,updated_at=clock_timestamp() "
                "WHERE tenant_id=:tenant AND job_id=:job AND state IN ('pending','running','failed')"
            ), {"tenant": tenant_id, "job": job_id})
            return result.rowcount == 1

    def complete_job(self, tenant_id: str, job_id: UUID, lease_token: UUID) -> PilotAdminJob:
        tenant_id = _required(tenant_id, "tenant_id")
        with self.engine.begin() as connection:
            _tenant(connection, tenant_id)
            row = connection.execute(text(
                "UPDATE eidos_pilot_admin_jobs SET state='completed',lease_token=NULL,"
                "lease_expires_at=NULL,updated_at=clock_timestamp() "
                "WHERE tenant_id=:tenant AND job_id=:job AND state='running' "
                "AND lease_token=:token AND lease_expires_at>clock_timestamp() RETURNING *"
            ), {"tenant": tenant_id, "job": job_id, "token": lease_token}).mappings().first()
            if row is None:
                raise PilotAdminJobConflict("job lease is stale or expired")
            return _job(row)

    def delete_job(self, tenant_id: str, job_id: UUID) -> bool:
        tenant_id = _required(tenant_id, "tenant_id")
        with self.engine.begin() as connection:
            _tenant(connection, tenant_id)
            result = connection.execute(text(
                "UPDATE eidos_pilot_admin_jobs SET state='deleted',intent='{}'::jsonb,"
                "checkpoint='{}'::jsonb,failure_code=NULL,lease_token=NULL,"
                "lease_expires_at=NULL,deleted_at=clock_timestamp(),updated_at=clock_timestamp() "
                "WHERE tenant_id=:tenant AND job_id=:job AND state<>'deleted'"
            ), {"tenant": tenant_id, "job": job_id})
            return result.rowcount == 1
