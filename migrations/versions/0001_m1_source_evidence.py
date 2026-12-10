"""M1 source, import, message, content-part and evidence persistence."""

from __future__ import annotations

import json
from pathlib import Path

from alembic import op
import sqlalchemy as sa


revision = "0001_m1_source_evidence"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "eidos_migration_checksums",
        sa.Column("revision", sa.Text(), primary_key=True),
        sa.Column("sha256", sa.String(64), nullable=False),
        sa.CheckConstraint("sha256 ~ '^[0-9a-f]{64}$'", name="ck_migration_checksum_sha256"),
    )
    op.create_table(
        "eidos_imports",
        sa.Column("tenant_id", sa.Text(), nullable=False),
        sa.Column("import_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("source_id", sa.Text(), nullable=False),
        sa.Column("source_revision", sa.Text(), nullable=False),
        sa.Column("source_kind", sa.Text(), nullable=False),
        sa.Column("source_locator", sa.Text(), nullable=False),
        sa.Column("source_sha256", sa.String(64), nullable=False),
        sa.Column("import_intent", sa.Text(), nullable=False),
        sa.Column("contract_version", sa.Text(), nullable=False),
        sa.Column("parser_version", sa.Text(), nullable=False),
        sa.Column("conversation_id", sa.Text(), nullable=False),
        sa.Column("status", sa.Text(), nullable=False),
        sa.Column("quarantine_reason", sa.Text()),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.PrimaryKeyConstraint("tenant_id", "import_id", name="pk_eidos_imports"),
        sa.CheckConstraint("tenant_id <> ''", name="ck_eidos_imports_tenant_nonempty"),
        sa.CheckConstraint("source_sha256 ~ '^[0-9a-f]{64}$'", name="ck_eidos_imports_sha256"),
        sa.CheckConstraint("status IN ('accepted', 'quarantined')", name="ck_eidos_imports_status"),
        sa.CheckConstraint(
            "(status = 'accepted' AND quarantine_reason IS NULL) OR "
            "(status = 'quarantined' AND quarantine_reason IS NOT NULL)",
            name="ck_eidos_imports_quarantine_state",
        ),
    )
    op.create_index(
        "uq_eidos_imports_accepted_identity",
        "eidos_imports",
        ["tenant_id", "source_id", "source_revision"],
        unique=True,
        postgresql_where=sa.text("status = 'accepted'"),
    )
    op.create_index(
        "uq_eidos_imports_quarantine_replay",
        "eidos_imports",
        ["tenant_id", "source_id", "source_revision", "source_sha256"],
        unique=True,
        postgresql_where=sa.text("status = 'quarantined'"),
    )
    op.create_table(
        "eidos_conversations",
        sa.Column("tenant_id", sa.Text(), nullable=False),
        sa.Column("import_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("conversation_id", sa.Text(), nullable=False),
        sa.PrimaryKeyConstraint("tenant_id", "import_id", "conversation_id", name="pk_eidos_conversations"),
        sa.ForeignKeyConstraint(
            ["tenant_id", "import_id"], ["eidos_imports.tenant_id", "eidos_imports.import_id"],
            name="fk_eidos_conversations_import", ondelete="CASCADE",
        ),
    )
    op.create_table(
        "eidos_messages",
        sa.Column("tenant_id", sa.Text(), nullable=False),
        sa.Column("import_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("conversation_id", sa.Text(), nullable=False),
        sa.Column("source_message_id", sa.Text(), nullable=False),
        sa.Column("message_order", sa.Integer(), nullable=False),
        sa.Column("role", sa.Text(), nullable=False),
        sa.Column("locator", sa.Text(), nullable=False),
        sa.Column("source_time_original", sa.Text()),
        sa.Column("source_time_zone", sa.Text()),
        sa.Column("source_time_utc", sa.DateTime(timezone=True)),
        sa.Column("source_time_state", sa.Text(), nullable=False),
        sa.PrimaryKeyConstraint("tenant_id", "import_id", "source_message_id", name="pk_eidos_messages"),
        sa.UniqueConstraint("tenant_id", "import_id", "conversation_id", "message_order", name="uq_eidos_messages_order"),
        sa.UniqueConstraint("tenant_id", "import_id", "source_message_id", "role", name="uq_eidos_messages_role"),
        sa.ForeignKeyConstraint(
            ["tenant_id", "import_id", "conversation_id"],
            ["eidos_conversations.tenant_id", "eidos_conversations.import_id", "eidos_conversations.conversation_id"],
            name="fk_eidos_messages_conversation", ondelete="CASCADE",
        ),
        sa.CheckConstraint("message_order >= 0", name="ck_eidos_messages_order"),
        sa.CheckConstraint("source_time_state IN ('known', 'unknown')", name="ck_eidos_messages_time_state"),
        sa.CheckConstraint(
            "(source_time_state = 'unknown' AND source_time_original IS NULL AND source_time_utc IS NULL) OR "
            "(source_time_state = 'known' AND source_time_original IS NOT NULL AND source_time_utc IS NOT NULL)",
            name="ck_eidos_messages_time_consistency",
        ),
    )
    op.create_table(
        "eidos_content_parts",
        sa.Column("tenant_id", sa.Text(), nullable=False),
        sa.Column("import_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("source_message_id", sa.Text(), nullable=False),
        sa.Column("content_part_id", sa.Text(), nullable=False),
        sa.Column("part_order", sa.Integer(), nullable=False),
        sa.Column("part_type", sa.Text(), nullable=False),
        sa.Column("text_content", sa.Text(), nullable=False),
        sa.Column("part_data", sa.JSON(), nullable=False),
        sa.PrimaryKeyConstraint("tenant_id", "import_id", "content_part_id", name="pk_eidos_content_parts"),
        sa.UniqueConstraint("tenant_id", "import_id", "source_message_id", "content_part_id", name="uq_eidos_content_part_message"),
        sa.ForeignKeyConstraint(
            ["tenant_id", "import_id", "source_message_id"],
            ["eidos_messages.tenant_id", "eidos_messages.import_id", "eidos_messages.source_message_id"],
            name="fk_eidos_content_parts_message", ondelete="CASCADE",
        ),
        sa.CheckConstraint("part_order >= 0", name="ck_eidos_content_parts_order"),
        sa.CheckConstraint("part_type <> ''", name="ck_eidos_content_parts_type"),
    )
    op.create_table(
        "eidos_evidence_spans",
        sa.Column("tenant_id", sa.Text(), nullable=False),
        sa.Column("import_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("evidence_id", sa.Text(), nullable=False),
        sa.Column("source_message_id", sa.Text(), nullable=False),
        sa.Column("source_role", sa.Text(), nullable=False),
        sa.Column("content_part_id", sa.Text(), nullable=False),
        sa.Column("start_offset", sa.Integer(), nullable=False),
        sa.Column("end_offset", sa.Integer(), nullable=False),
        sa.Column("exact_text", sa.Text(), nullable=False),
        sa.Column("text_sha256", sa.String(64), nullable=False),
        sa.PrimaryKeyConstraint("tenant_id", "import_id", "evidence_id", name="pk_eidos_evidence_spans"),
        sa.ForeignKeyConstraint(
            ["tenant_id", "import_id", "source_message_id", "source_role"],
            ["eidos_messages.tenant_id", "eidos_messages.import_id", "eidos_messages.source_message_id", "eidos_messages.role"],
            name="fk_eidos_evidence_user_message", ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "import_id", "source_message_id", "content_part_id"],
            ["eidos_content_parts.tenant_id", "eidos_content_parts.import_id", "eidos_content_parts.source_message_id", "eidos_content_parts.content_part_id"],
            name="fk_eidos_evidence_part", ondelete="CASCADE",
        ),
        sa.CheckConstraint("start_offset >= 0 AND end_offset >= start_offset", name="ck_eidos_evidence_offsets"),
        sa.CheckConstraint("source_role = 'user'", name="ck_eidos_evidence_user_role"),
        sa.CheckConstraint("text_sha256 ~ '^[0-9a-f]{64}$'", name="ck_eidos_evidence_sha256"),
    )
    op.create_table(
        "eidos_quarantine_records",
        sa.Column("tenant_id", sa.Text(), nullable=False),
        sa.Column("import_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("record_order", sa.Integer(), nullable=False),
        sa.Column("evidence_id", sa.Text()),
        sa.Column("source_message_id", sa.Text()),
        sa.Column("content_part_id", sa.Text()),
        sa.Column("reason", sa.Text(), nullable=False),
        sa.PrimaryKeyConstraint("tenant_id", "import_id", "record_order", name="pk_eidos_quarantine_records"),
        sa.ForeignKeyConstraint(
            ["tenant_id", "import_id"], ["eidos_imports.tenant_id", "eidos_imports.import_id"],
            name="fk_eidos_quarantine_import", ondelete="CASCADE",
        ),
        sa.CheckConstraint("record_order >= 0", name="ck_eidos_quarantine_order"),
    )

    for table in (
        "eidos_imports", "eidos_conversations", "eidos_messages", "eidos_content_parts", "eidos_evidence_spans", "eidos_quarantine_records"
    ):
        op.execute(sa.text(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY"))
        op.execute(sa.text(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY"))
        op.execute(sa.text(
            f"CREATE POLICY {table}_tenant_policy ON {table} "
            "USING (tenant_id = current_setting('eidos.tenant_id', true)) "
            "WITH CHECK (tenant_id = current_setting('eidos.tenant_id', true))"
        ))

    manifest = json.loads((Path(__file__).resolve().parents[1] / "checksums.json").read_text(encoding="utf-8"))
    checksum = manifest[Path(__file__).name]
    op.execute(
        sa.text("INSERT INTO eidos_migration_checksums (revision, sha256) VALUES (:revision, :sha256)")
        .bindparams(revision=revision, sha256=checksum)
    )


def downgrade() -> None:
    for table in (
        "eidos_quarantine_records", "eidos_evidence_spans", "eidos_content_parts", "eidos_messages",
        "eidos_conversations", "eidos_imports"
    ):
        op.drop_table(table)
    op.drop_table("eidos_migration_checksums")
