"""Persist the tenant's active import selection and snapshot generation."""

from __future__ import annotations

import json
from pathlib import Path

from alembic import op
import sqlalchemy as sa


revision = "0006_active_selection"
down_revision = "0005_moonphase_snapshots"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.drop_constraint("ck_eidos_import_requests_status", "eidos_import_requests", type_="check")
    op.create_check_constraint(
        "ck_eidos_import_requests_status",
        "eidos_import_requests",
        "status IN ('received', 'completed', 'completed_with_errors', 'quarantined', 'cancelled', 'deleted', 'source_deleted')",
    )
    op.create_unique_constraint(
        "uq_eidos_request_item_alias_import",
        "eidos_import_request_items",
        ["tenant_id", "request_id", "item_order", "import_id"],
    )
    op.add_column(
        "eidos_moonphase_snapshots",
        sa.Column("active_selection_generation", sa.BigInteger(), nullable=True),
    )
    op.create_check_constraint(
        "ck_eidos_snapshot_active_selection_generation",
        "eidos_moonphase_snapshots",
        "active_selection_generation IS NULL OR active_selection_generation > 0",
    )
    op.create_table(
        "eidos_active_import_selections",
        sa.Column("tenant_id", sa.Text(), nullable=False),
        sa.Column("generation", sa.BigInteger(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.PrimaryKeyConstraint("tenant_id", name="pk_eidos_active_import_selections"),
        sa.CheckConstraint("tenant_id <> '' AND generation > 0", name="ck_eidos_active_import_selection_values"),
    )
    op.create_table(
        "eidos_active_import_selection_refs",
        sa.Column("tenant_id", sa.Text(), nullable=False),
        sa.Column("request_id", sa.Text(), nullable=False),
        sa.Column("item_order", sa.Integer(), nullable=False),
        sa.Column("import_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.PrimaryKeyConstraint("tenant_id", "request_id", "item_order", name="pk_eidos_active_import_selection_refs"),
        sa.ForeignKeyConstraint(
            ["tenant_id"], ["eidos_active_import_selections.tenant_id"],
            ondelete="CASCADE", name="fk_eidos_active_selection_tenant",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "request_id", "item_order", "import_id"],
            ["eidos_import_request_items.tenant_id", "eidos_import_request_items.request_id",
             "eidos_import_request_items.item_order", "eidos_import_request_items.import_id"],
            ondelete="CASCADE", name="fk_eidos_active_selection_request_item",
        ),
        sa.CheckConstraint("item_order >= 0", name="ck_eidos_active_selection_order"),
    )
    for table in ("eidos_active_import_selections", "eidos_active_import_selection_refs"):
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
    op.drop_table("eidos_active_import_selection_refs")
    op.drop_table("eidos_active_import_selections")
    op.drop_constraint("ck_eidos_snapshot_active_selection_generation", "eidos_moonphase_snapshots", type_="check")
    op.drop_column("eidos_moonphase_snapshots", "active_selection_generation")
    op.drop_constraint("uq_eidos_request_item_alias_import", "eidos_import_request_items", type_="unique")
    op.drop_constraint("ck_eidos_import_requests_status", "eidos_import_requests", type_="check")
    op.create_check_constraint(
        "ck_eidos_import_requests_status",
        "eidos_import_requests",
        "status IN ('received', 'completed', 'quarantined', 'cancelled', 'deleted', 'source_deleted')",
    )
    op.execute(sa.text(
        "DELETE FROM eidos_migration_checksums WHERE revision = :revision"
    ).bindparams(revision=revision))
