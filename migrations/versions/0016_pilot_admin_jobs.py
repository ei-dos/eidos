"""Persist synthetic pilot Admin job intent, checkpoints and leases."""

from __future__ import annotations

import json
from pathlib import Path

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


revision = "0016_pilot_admin_jobs"
down_revision = "0015_pilot_identity"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "eidos_pilot_admin_jobs",
        sa.Column("tenant_id", sa.Text(), nullable=False),
        sa.Column("profile_id", sa.Text(), nullable=False),
        sa.Column("job_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("idempotency_key", sa.Text(), nullable=False),
        sa.Column("intent", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("intent_sha256", sa.String(64), nullable=False),
        sa.Column("state", sa.Text(), nullable=False, server_default="pending"),
        sa.Column("checkpoint", postgresql.JSONB(astext_type=sa.Text()), nullable=False,
                  server_default=sa.text("'{}'::jsonb")),
        sa.Column("attempt", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("lease_token", sa.Uuid(as_uuid=True)),
        sa.Column("lease_expires_at", sa.DateTime(timezone=True)),
        sa.Column("failure_code", sa.Text()),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False,
                  server_default=sa.text("clock_timestamp()")),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False,
                  server_default=sa.text("clock_timestamp()")),
        sa.Column("deleted_at", sa.DateTime(timezone=True)),
        sa.PrimaryKeyConstraint("tenant_id", "job_id", name="pk_eidos_pilot_admin_jobs"),
        sa.UniqueConstraint("tenant_id", "profile_id", "idempotency_key",
                            name="uq_eidos_pilot_admin_jobs_idempotency"),
        sa.CheckConstraint("tenant_id <> ''", name="ck_eidos_pilot_admin_jobs_tenant_nonempty"),
        sa.CheckConstraint("profile_id = 'eidos-v08-local-pilot'",
                           name="ck_eidos_pilot_admin_jobs_approved_profile"),
        sa.CheckConstraint("idempotency_key <> ''", name="ck_eidos_pilot_admin_jobs_idempotency_nonempty"),
        sa.CheckConstraint("intent_sha256 ~ '^[0-9a-f]{64}$'",
                           name="ck_eidos_pilot_admin_jobs_intent_sha256"),
        sa.CheckConstraint("state IN ('pending','running','failed','completed','cancelled','deleted')",
                           name="ck_eidos_pilot_admin_jobs_state"),
        sa.CheckConstraint("attempt >= 0", name="ck_eidos_pilot_admin_jobs_attempt"),
        sa.CheckConstraint(
            "(state = 'running' AND lease_token IS NOT NULL AND lease_expires_at IS NOT NULL) OR "
            "(state <> 'running' AND lease_token IS NULL AND lease_expires_at IS NULL)",
            name="ck_eidos_pilot_admin_jobs_lease",
        ),
        sa.CheckConstraint(
            "failure_code IS NULL OR failure_code ~ '^[a-z0-9][a-z0-9_.-]{0,63}$'",
            name="ck_eidos_pilot_admin_jobs_failure_code",
        ),
        sa.CheckConstraint("state <> 'failed' OR failure_code IS NOT NULL",
                           name="ck_eidos_pilot_admin_jobs_failed_reason"),
        sa.CheckConstraint(
            "(state = 'deleted' AND deleted_at IS NOT NULL) OR "
            "(state <> 'deleted' AND deleted_at IS NULL)",
            name="ck_eidos_pilot_admin_jobs_deleted_at",
        ),
    )
    op.create_index(
        "ix_eidos_pilot_admin_jobs_state_updated",
        "eidos_pilot_admin_jobs",
        ["tenant_id", "profile_id", "state", "updated_at", "job_id"],
    )
    op.execute(sa.text("ALTER TABLE eidos_pilot_admin_jobs ENABLE ROW LEVEL SECURITY"))
    op.execute(sa.text("ALTER TABLE eidos_pilot_admin_jobs FORCE ROW LEVEL SECURITY"))
    op.execute(sa.text(
        "CREATE POLICY eidos_pilot_admin_jobs_tenant_policy ON eidos_pilot_admin_jobs "
        "USING (tenant_id = current_setting('eidos.tenant_id', true)) "
        "WITH CHECK (tenant_id = current_setting('eidos.tenant_id', true))"
    ))

    manifest = json.loads(
        (Path(__file__).resolve().parents[1] / "checksums.json").read_text(encoding="utf-8")
    )
    op.execute(sa.text(
        "INSERT INTO eidos_migration_checksums (revision, sha256) VALUES (:revision, :sha256)"
    ).bindparams(revision=revision, sha256=manifest[Path(__file__).name]))


def downgrade() -> None:
    op.drop_index("ix_eidos_pilot_admin_jobs_state_updated", table_name="eidos_pilot_admin_jobs")
    op.drop_table("eidos_pilot_admin_jobs")
    op.execute(sa.text(
        "DELETE FROM eidos_migration_checksums WHERE revision=:revision"
    ).bindparams(revision=revision))
