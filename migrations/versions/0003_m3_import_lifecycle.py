"""Add request lifecycle, source identity fences, and intent-aware import keys."""

from __future__ import annotations

import json
from pathlib import Path

from alembic import op
import sqlalchemy as sa


revision = "0003_m3_import_lifecycle"
down_revision = "0002_parser_quarantine_records"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("eidos_imports", sa.Column("source_time_metadata_sha256", sa.String(64)))
    op.create_check_constraint(
        "ck_eidos_imports_source_time_metadata_sha256", "eidos_imports",
        "source_time_metadata_sha256 IS NULL OR source_time_metadata_sha256 ~ '^[0-9a-f]{64}$'",
    )
    op.drop_index("uq_eidos_imports_accepted_identity", table_name="eidos_imports")
    op.create_index(
        "uq_eidos_imports_accepted_identity", "eidos_imports",
        ["tenant_id", "source_id", "source_revision", "import_intent", "parser_version", "contract_version"],
        unique=True, postgresql_where=sa.text("status = 'accepted'"),
    )
    op.drop_index("uq_eidos_imports_quarantine_replay", table_name="eidos_imports")
    op.create_index(
        "uq_eidos_imports_quarantine_replay", "eidos_imports",
        ["tenant_id", "source_id", "source_revision", "source_sha256", "import_intent", "parser_version", "contract_version", "source_time_metadata_sha256"],
        unique=True, postgresql_where=sa.text("status = 'quarantined'"),
    )

    op.create_table(
        "eidos_source_identity_fences",
        sa.Column("tenant_id", sa.Text(), nullable=False),
        sa.Column("source_id", sa.Text(), nullable=False),
        sa.Column("source_revision", sa.Text(), nullable=False),
        sa.Column("source_sha256", sa.String(64)),
        sa.Column("conflicted", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.PrimaryKeyConstraint("tenant_id", "source_id", "source_revision", name="pk_eidos_source_identity_fences"),
        sa.CheckConstraint("source_sha256 IS NULL OR source_sha256 ~ '^[0-9a-f]{64}$'", name="ck_eidos_source_fence_digest"),
        sa.CheckConstraint("NOT conflicted OR source_sha256 IS NULL", name="ck_eidos_source_fence_conflict"),
    )
    op.execute("""
        INSERT INTO eidos_source_identity_fences (tenant_id, source_id, source_revision, source_sha256, conflicted)
        SELECT tenant_id, source_id, source_revision,
               CASE WHEN count(DISTINCT source_sha256) = 1 THEN min(source_sha256) ELSE NULL END,
               count(DISTINCT source_sha256) > 1
        FROM (
            SELECT tenant_id, source_id, source_revision, source_sha256
            FROM eidos_imports
            WHERE source_id IS NOT NULL AND source_revision IS NOT NULL
              AND source_sha256 ~ '^[0-9a-f]{64}$'
            UNION ALL
            SELECT tenant_id, source_id, source_revision, source_sha256_utf8
            FROM eidos_parser_quarantine_records
            WHERE source_id IS NOT NULL AND source_revision IS NOT NULL
              AND source_sha256_utf8 ~ '^[0-9a-f]{64}$'
        ) observed
        GROUP BY tenant_id, source_id, source_revision
    """)

    op.create_table(
        "eidos_import_requests",
        sa.Column("tenant_id", sa.Text(), nullable=False),
        sa.Column("request_id", sa.Text(), nullable=False),
        sa.Column("fingerprint", sa.String(64), nullable=False),
        sa.Column("status", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.PrimaryKeyConstraint("tenant_id", "request_id", name="pk_eidos_import_requests"),
        sa.CheckConstraint("tenant_id <> '' AND request_id <> ''", name="ck_eidos_import_requests_ids"),
        sa.CheckConstraint("fingerprint ~ '^[0-9a-f]{64}$'", name="ck_eidos_import_requests_fingerprint"),
        sa.CheckConstraint("status IN ('received', 'completed', 'quarantined', 'cancelled', 'deleted', 'source_deleted')", name="ck_eidos_import_requests_status"),
    )
    op.create_table(
        "eidos_import_request_items",
        sa.Column("tenant_id", sa.Text(), nullable=False),
        sa.Column("request_id", sa.Text(), nullable=False),
        sa.Column("item_order", sa.Integer(), nullable=False),
        sa.Column("source_id", sa.Text()),
        sa.Column("source_revision", sa.Text()),
        sa.Column("source_sha256", sa.Text(), nullable=False),
        sa.Column("import_intent", sa.Text(), nullable=False),
        sa.Column("parser_version", sa.Text(), nullable=False),
        sa.Column("contract_version", sa.Text(), nullable=False),
        sa.Column("source_time_metadata", sa.JSON(), nullable=False),
        sa.Column("import_id", sa.Uuid(as_uuid=True)),
        sa.Column("quarantine_record_id", sa.Uuid(as_uuid=True)),
        sa.PrimaryKeyConstraint("tenant_id", "request_id", "item_order", name="pk_eidos_import_request_items"),
        sa.ForeignKeyConstraint(["tenant_id", "request_id"], ["eidos_import_requests.tenant_id", "eidos_import_requests.request_id"], ondelete="CASCADE", name="fk_eidos_request_item_request"),
        sa.ForeignKeyConstraint(["tenant_id", "import_id"], ["eidos_imports.tenant_id", "eidos_imports.import_id"], ondelete="RESTRICT", name="fk_eidos_request_item_import"),
        sa.ForeignKeyConstraint(["tenant_id", "quarantine_record_id"], ["eidos_parser_quarantine_records.tenant_id", "eidos_parser_quarantine_records.quarantine_record_id"], ondelete="RESTRICT", name="fk_eidos_request_item_parser_quarantine"),
        sa.CheckConstraint("item_order >= 0", name="ck_eidos_request_item_order"),
        sa.CheckConstraint("(import_id IS NULL) OR (quarantine_record_id IS NULL)", name="ck_eidos_request_item_one_outcome"),
    )
    op.create_index("ix_eidos_request_items_identity", "eidos_import_request_items", ["tenant_id", "source_id", "source_revision"])

    for table in ("eidos_source_identity_fences", "eidos_import_requests", "eidos_import_request_items"):
        op.execute(sa.text(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY"))
        op.execute(sa.text(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY"))
        op.execute(sa.text(
            f"CREATE POLICY {table}_tenant_policy ON {table} "
            "USING (tenant_id = current_setting('eidos.tenant_id', true)) "
            "WITH CHECK (tenant_id = current_setting('eidos.tenant_id', true))"
        ))

    manifest = json.loads((Path(__file__).resolve().parents[1] / "checksums.json").read_text(encoding="utf-8"))
    op.execute(
        sa.text("INSERT INTO eidos_migration_checksums (revision, sha256) VALUES (:revision, :sha256)")
        .bindparams(revision=revision, sha256=manifest[Path(__file__).name])
    )


def downgrade() -> None:
    op.drop_index("ix_eidos_request_items_identity", table_name="eidos_import_request_items")
    op.drop_table("eidos_import_request_items")
    op.drop_table("eidos_import_requests")
    op.drop_table("eidos_source_identity_fences")
    op.drop_index("uq_eidos_imports_quarantine_replay", table_name="eidos_imports")
    op.create_index(
        "uq_eidos_imports_quarantine_replay", "eidos_imports",
        ["tenant_id", "source_id", "source_revision", "source_sha256"],
        unique=True, postgresql_where=sa.text("status = 'quarantined'"),
    )
    op.drop_index("uq_eidos_imports_accepted_identity", table_name="eidos_imports")
    op.create_index(
        "uq_eidos_imports_accepted_identity", "eidos_imports",
        ["tenant_id", "source_id", "source_revision"],
        unique=True, postgresql_where=sa.text("status = 'accepted'"),
    )
    op.drop_constraint("ck_eidos_imports_source_time_metadata_sha256", "eidos_imports", type_="check")
    op.drop_column("eidos_imports", "source_time_metadata_sha256")
    op.execute(sa.text("DELETE FROM eidos_migration_checksums WHERE revision = :revision").bindparams(revision=revision))
