from __future__ import annotations

import sys
from pathlib import Path
from uuid import uuid4

import pytest
from sqlalchemy import create_engine, text

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests" / "environment"))
from db_guard import read_env_file  # noqa: E402
from v08_pilot import validate_values  # noqa: E402


@pytest.fixture(scope="session")
def engine():
    values = read_env_file(ROOT / "tests" / "environment" / ".env.v08.example")
    validate_values(values)
    created = create_engine(values["EIDOS_V08_DATABASE_URL"], pool_pre_ping=True)
    with created.connect() as connection:
        database, role, vector_version = connection.execute(text(
            "SELECT current_database(), current_user, "
            "(SELECT extversion FROM pg_extension WHERE extname='vector')"
        )).one()
    assert (database, role, vector_version) == ("eidos_v08_synthetic_test", "eidos_v08_synthetic_app", "0.8.7")
    yield created
    created.dispose()


def test_registered_admin_job_and_checkpoint_survive_store_reconstruction(engine) -> None:
    from eidos.storage.admin_jobs import PilotAdminJobConflict, PilotAdminJobStore

    tenant_id = f"e99-admin-job-{uuid4()}"
    profile_id = "eidos-v08-local-pilot"
    job_key = f"synthetic-job-{uuid4()}"
    writer = PilotAdminJobStore(engine)
    reader = PilotAdminJobStore(engine)

    try:
        job = writer.register_job(
            tenant_id=tenant_id,
            profile_id=profile_id,
            idempotency_key=job_key,
            intent={"kind": "synthetic_import", "source_id": "eidos-authored-e99-control-v1"},
        )
        replay = reader.register_job(
            tenant_id=tenant_id,
            profile_id=profile_id,
            idempotency_key=job_key,
            intent={"source_id": "eidos-authored-e99-control-v1",
                    "kind": "synthetic_import"},
        )
        assert replay.job_id == job.job_id and replay.state == "pending"
        with pytest.raises(PilotAdminJobConflict, match="different job intent"):
            reader.register_job(
                tenant_id=tenant_id,
                profile_id=profile_id,
                idempotency_key=job_key,
                intent={"kind": "different"},
            )
        checkpoint = {"phase": "registered", "item_order": 0}
        writer.save_checkpoint(tenant_id, job.job_id, checkpoint)

        restored = reader.get_job(tenant_id, job.job_id)

        assert restored is not None
        assert restored.state == "pending"
        assert restored.intent == job.intent
        assert restored.checkpoint == checkpoint
        assert reader.get_job(f"other-{tenant_id}", job.job_id) is None
        assert tuple(item.job_id for item in reader.list_jobs(tenant_id, profile_id)) == (job.job_id,)
    finally:
        with engine.begin() as connection:
            connection.execute(text("SELECT set_config('eidos.tenant_id',:tenant,true)"),
                               {"tenant": tenant_id})
            connection.execute(text(
                "DELETE FROM eidos_pilot_admin_jobs WHERE tenant_id=:tenant"
            ), {"tenant": tenant_id})


def test_admin_job_lease_retry_cancel_delete_and_idempotency_tombstone(engine) -> None:
    from eidos.storage.admin_jobs import PilotAdminJobConflict, PilotAdminJobStore

    tenant_id = f"e99-admin-job-{uuid4()}"
    profile_id = "eidos-v08-local-pilot"
    key = f"synthetic-job-{uuid4()}"
    store = PilotAdminJobStore(engine)
    job = store.register_job(
        tenant_id=tenant_id,
        profile_id=profile_id,
        idempotency_key=key,
        intent={"kind": "synthetic_import", "source_id": "eidos-authored-e99-control-v1"},
    )
    try:
        first = store.claim_job(tenant_id, job.job_id, lease_seconds=30)
        assert first.state == "running" and first.attempt == 1 and first.lease_token
        renewed = store.renew_lease(tenant_id, job.job_id, first.lease_token, lease_seconds=90)
        assert renewed.lease_token == first.lease_token
        assert renewed.lease_expires_at > first.lease_expires_at
        with pytest.raises(PilotAdminJobConflict, match="still active"):
            store.claim_job(tenant_id, job.job_id)
        with engine.begin() as connection:
            connection.execute(text("SELECT set_config('eidos.tenant_id',:tenant,true)"),
                               {"tenant": tenant_id})
            connection.execute(text(
                "UPDATE eidos_pilot_admin_jobs SET lease_expires_at=clock_timestamp()-interval '1 second' "
                "WHERE tenant_id=:tenant AND job_id=:job"
            ), {"tenant": tenant_id, "job": job.job_id})
        second = store.claim_job(tenant_id, job.job_id)
        assert second.state == "running" and second.attempt == 2 and second.lease_token != first.lease_token
        with pytest.raises(PilotAdminJobConflict, match="current lease"):
            store.save_checkpoint(tenant_id, job.job_id, {"phase": "stale"}, lease_token=first.lease_token)
        saved = store.save_checkpoint(
            tenant_id, job.job_id, {"phase": "transform", "item_order": 1},
            lease_token=second.lease_token,
        )
        assert saved.checkpoint == {"phase": "transform", "item_order": 1}
        failed = store.fail_job(tenant_id, job.job_id, second.lease_token, "synthetic_failure")
        assert failed.state == "failed" and failed.failure_code == "synthetic_failure"
        retried = store.retry_job(tenant_id, job.job_id)
        assert retried.state == "pending" and retried.failure_code is None
        assert store.cancel_job(tenant_id, job.job_id)
        assert not store.cancel_job(tenant_id, job.job_id)
        assert store.delete_job(tenant_id, job.job_id)
        deleted = store.get_job(tenant_id, job.job_id)
        assert deleted is not None and deleted.state == "deleted"
        assert deleted.intent == {} and deleted.checkpoint == {}
        assert store.list_jobs(tenant_id, profile_id) == ()
        replay = store.register_job(
            tenant_id=tenant_id, profile_id=profile_id, idempotency_key=key,
            intent={"kind": "synthetic_import", "source_id": "eidos-authored-e99-control-v1"},
        )
        assert replay.job_id == job.job_id and replay.state == "deleted"

        completed_job = store.register_job(
            tenant_id=tenant_id, profile_id=profile_id, idempotency_key=f"{key}-complete",
            intent={"kind": "synthetic_import", "source_id": "eidos-authored-e99-control-v1"},
        )
        completed_claim = store.claim_job(tenant_id, completed_job.job_id)
        completed = store.complete_job(tenant_id, completed_job.job_id, completed_claim.lease_token)
        assert completed.state == "completed" and completed.lease_token is None
        assert not store.cancel_job(tenant_id, completed_job.job_id)
    finally:
        with engine.begin() as connection:
            connection.execute(text("SELECT set_config('eidos.tenant_id',:tenant,true)"),
                               {"tenant": tenant_id})
            connection.execute(text(
                "DELETE FROM eidos_pilot_admin_jobs WHERE tenant_id=:tenant"
            ), {"tenant": tenant_id})
