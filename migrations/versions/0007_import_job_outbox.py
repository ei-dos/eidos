"""Add durable import leases and metadata-only completion outbox."""

from __future__ import annotations

import json
from pathlib import Path

from alembic import op
import sqlalchemy as sa


revision = "0007_import_job_outbox"
down_revision = "0006_active_selection"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # Observation sharing across imports is valid only when message identity and
    # source-time lineage are identical as well as the exact evidence content.
    op.drop_index("uq_eidos_pdm_observation_source_evidence", table_name="eidos_pdm_observations")
    op.execute("""
        CREATE UNIQUE INDEX uq_eidos_pdm_observation_source_evidence
        ON eidos_pdm_observations (
            tenant_id, identity_import_id, source_namespace, source_id, source_revision, conversation_id,
            source_message_id, content_part_id, source_role, evidence_start, evidence_end,
            evidence_sha256_utf8, source_time_original, source_time_zone, source_time_utc,
            source_time_state, observation_type, meaning_unit_id, observation_version
        ) NULLS NOT DISTINCT
    """)
    op.create_table(
        "eidos_import_jobs",
        sa.Column("tenant_id", sa.Text(), nullable=False),
        sa.Column("request_id", sa.Text(), nullable=False),
        sa.Column("fingerprint", sa.String(64), nullable=False),
        sa.Column("state", sa.Text(), nullable=False),
        sa.Column("lease_token", sa.Uuid(as_uuid=True)),
        sa.Column("lease_expires_at", sa.DateTime(timezone=True)),
        sa.Column("attempt", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("outcome_status", sa.Text()),
        sa.Column("result_ids", sa.JSON()),
        sa.Column("reason_code", sa.Text()),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.PrimaryKeyConstraint("tenant_id", "request_id", name="pk_eidos_import_jobs"),
        sa.ForeignKeyConstraint(
            ["tenant_id", "request_id"],
            ["eidos_import_requests.tenant_id", "eidos_import_requests.request_id"],
            ondelete="CASCADE", name="fk_eidos_import_job_request",
        ),
        sa.CheckConstraint("fingerprint ~ '^[0-9a-f]{64}$'", name="ck_eidos_import_job_fingerprint"),
        sa.CheckConstraint("state IN ('claimed','completed','completed_with_errors','quarantined','cancelled')",
                           name="ck_eidos_import_job_state"),
        sa.CheckConstraint("attempt >= 0", name="ck_eidos_import_job_attempt"),
        sa.CheckConstraint(
            "(state = 'claimed' AND lease_token IS NOT NULL AND lease_expires_at IS NOT NULL) OR "
            "(state <> 'claimed' AND lease_token IS NULL AND lease_expires_at IS NULL)",
            name="ck_eidos_import_job_lease",
        ),
        sa.CheckConstraint(
            "(state IN ('completed','completed_with_errors','quarantined') AND outcome_status = state "
            "AND result_ids IS NOT NULL) OR (state NOT IN ('completed','completed_with_errors','quarantined') "
            "AND outcome_status IS NULL AND result_ids IS NULL)",
            name="ck_eidos_import_job_result",
        ),
        sa.CheckConstraint(
            "reason_code IS NULL OR reason_code IN ('parser_quarantine','identity_conflict')",
            name="ck_eidos_import_job_reason_code",
        ),
    )
    op.create_table(
        "eidos_import_outbox",
        sa.Column("tenant_id", sa.Text(), nullable=False),
        sa.Column("event_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("request_id", sa.Text(), nullable=False),
        sa.Column("state", sa.Text(), nullable=False, server_default="pending"),
        sa.Column("outcome_status", sa.Text(), nullable=False),
        sa.Column("result_ids", sa.JSON(), nullable=False),
        sa.Column("reason_code", sa.Text()),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.Column("acked_at", sa.DateTime(timezone=True)),
        sa.PrimaryKeyConstraint("tenant_id", "event_id", name="pk_eidos_import_outbox"),
        sa.UniqueConstraint("tenant_id", "request_id", name="uq_eidos_import_outbox_request"),
        sa.ForeignKeyConstraint(
            ["tenant_id", "request_id"],
            ["eidos_import_requests.tenant_id", "eidos_import_requests.request_id"],
            ondelete="CASCADE", name="fk_eidos_import_outbox_request",
        ),
        sa.CheckConstraint("state IN ('pending','acked','revoked')", name="ck_eidos_import_outbox_state"),
        sa.CheckConstraint("outcome_status IN ('completed','completed_with_errors','quarantined')",
                           name="ck_eidos_import_outbox_outcome"),
        sa.CheckConstraint(
            "reason_code IS NULL OR reason_code IN ('parser_quarantine','identity_conflict')",
            name="ck_eidos_import_outbox_reason_code",
        ),
        sa.CheckConstraint("(state = 'acked' AND acked_at IS NOT NULL) OR state <> 'acked'",
                           name="ck_eidos_import_outbox_ack"),
    )
    op.create_index("ix_eidos_import_outbox_pending", "eidos_import_outbox",
                    ["tenant_id", "state", "created_at", "event_id"])
    for table in ("eidos_import_jobs", "eidos_import_outbox"):
        op.execute(sa.text(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY"))
        op.execute(sa.text(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY"))
        op.execute(sa.text(
            f"CREATE POLICY {table}_tenant_policy ON {table} "
            "USING (tenant_id = current_setting('eidos.tenant_id', true)) "
            "WITH CHECK (tenant_id = current_setting('eidos.tenant_id', true))"
        ))
    manifest = json.loads((Path(__file__).resolve().parents[1] / "checksums.json").read_text(encoding="utf-8"))
    op.execute(sa.text(
        "INSERT INTO eidos_migration_checksums (revision, sha256) VALUES (:revision, :sha256)"
    ).bindparams(revision=revision, sha256=manifest[Path(__file__).name]))


def downgrade() -> None:
    op.drop_index("ix_eidos_import_outbox_pending", table_name="eidos_import_outbox")
    op.drop_table("eidos_import_outbox")
    op.drop_table("eidos_import_jobs")
    op.drop_index("uq_eidos_pdm_observation_source_evidence", table_name="eidos_pdm_observations")
    op.execute("""
        CREATE UNIQUE INDEX uq_eidos_pdm_observation_source_evidence
        ON eidos_pdm_observations (
            tenant_id, identity_import_id, source_namespace, source_id, source_revision, conversation_id,
            source_message_id, content_part_id, evidence_start, evidence_end, evidence_sha256_utf8,
            observation_type, meaning_unit_id, observation_version
        ) NULLS NOT DISTINCT
    """)
    op.execute(sa.text(
        "DELETE FROM eidos_migration_checksums WHERE revision = :revision"
    ).bindparams(revision=revision))
