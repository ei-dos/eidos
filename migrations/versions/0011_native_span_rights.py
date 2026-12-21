"""Persist tenant-scoped native span rights withdrawal tombstones."""

from __future__ import annotations

import json
from pathlib import Path

from alembic import op
import sqlalchemy as sa


revision = "0011_native_span_rights"
down_revision = "0010_native_span_index"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "eidos_native_span_rights",
        sa.Column("tenant_id", sa.Text(), nullable=False),
        sa.Column("source_sha256", sa.String(64), nullable=False),
        sa.Column("rights_manifest_sha256", sa.String(64), nullable=False),
        sa.Column("state", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.Column("withdrawn_at", sa.DateTime(timezone=True)),
        sa.PrimaryKeyConstraint(
            "tenant_id", "source_sha256", "rights_manifest_sha256", name="pk_eidos_native_span_rights",
        ),
        sa.CheckConstraint("tenant_id <> ''", name="ck_eidos_native_span_rights_tenant"),
        sa.CheckConstraint("source_sha256 ~ '^[0-9a-f]{64}$'", name="ck_eidos_native_span_rights_source_sha256"),
        sa.CheckConstraint("rights_manifest_sha256 ~ '^[0-9a-f]{64}$'", name="ck_eidos_native_span_rights_manifest_sha256"),
        sa.CheckConstraint("state IN ('active','withdrawn')", name="ck_eidos_native_span_rights_state"),
        sa.CheckConstraint(
            "(state='active' AND withdrawn_at IS NULL) OR (state='withdrawn' AND withdrawn_at IS NOT NULL)",
            name="ck_eidos_native_span_rights_withdrawn_at",
        ),
    )
    op.execute("ALTER TABLE eidos_native_span_rights ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE eidos_native_span_rights FORCE ROW LEVEL SECURITY")
    op.execute(
        "CREATE POLICY eidos_native_span_rights_tenant_policy ON eidos_native_span_rights "
        "USING (tenant_id = current_setting('eidos.tenant_id', true)) "
        "WITH CHECK (tenant_id = current_setting('eidos.tenant_id', true))"
    )
    manifest = json.loads((Path(__file__).resolve().parents[1] / "checksums.json").read_text(encoding="utf-8"))
    op.execute(sa.text(
        "INSERT INTO eidos_migration_checksums (revision, sha256) VALUES (:revision, :sha256)"
    ).bindparams(revision=revision, sha256=manifest[Path(__file__).name]))


def downgrade() -> None:
    op.drop_table("eidos_native_span_rights")
    op.execute(sa.text(
        "DELETE FROM eidos_migration_checksums WHERE revision=:revision"
    ).bindparams(revision=revision))
