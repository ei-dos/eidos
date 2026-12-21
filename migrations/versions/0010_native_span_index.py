"""Add a versioned tenant-scoped native evidence span vector index."""

from __future__ import annotations

import json
from pathlib import Path

from alembic import op
import sqlalchemy as sa


revision = "0010_native_span_index"
down_revision = "0009_native_provenance"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "eidos_native_span_index",
        sa.Column("tenant_id", sa.Text(), nullable=False),
        sa.Column("index_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("request_id", sa.Text(), nullable=False),
        sa.Column("item_order", sa.Integer(), nullable=False),
        sa.Column("import_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("evidence_id", sa.Text(), nullable=False),
        sa.Column("source_message_id", sa.Text(), nullable=False),
        sa.Column("source_sha256", sa.String(64), nullable=False),
        sa.Column("source_locator", sa.Text(), nullable=False),
        sa.Column("rights_manifest_sha256", sa.String(64), nullable=False),
        sa.Column("embedding_version", sa.Text(), nullable=False),
        sa.Column("selection_generation", sa.BigInteger(), nullable=False),
        sa.Column("embedding", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.PrimaryKeyConstraint("tenant_id", "index_id", name="pk_eidos_native_span_index"),
        sa.UniqueConstraint(
            "tenant_id", "request_id", "item_order", "evidence_id", "embedding_version",
            "rights_manifest_sha256", "selection_generation", name="uq_eidos_native_span_index_identity",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "request_id", "item_order", "import_id"],
            ["eidos_import_request_items.tenant_id", "eidos_import_request_items.request_id",
             "eidos_import_request_items.item_order", "eidos_import_request_items.import_id"],
            ondelete="CASCADE", name="fk_eidos_native_span_index_request_item",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "import_id", "evidence_id"],
            ["eidos_evidence_spans.tenant_id", "eidos_evidence_spans.import_id", "eidos_evidence_spans.evidence_id"],
            ondelete="CASCADE", name="fk_eidos_native_span_index_evidence",
        ),
        sa.CheckConstraint("item_order >= 0", name="ck_eidos_native_span_index_item_order"),
        sa.CheckConstraint("source_sha256 ~ '^[0-9a-f]{64}$'", name="ck_eidos_native_span_index_source_sha256"),
        sa.CheckConstraint("rights_manifest_sha256 ~ '^[0-9a-f]{64}$'", name="ck_eidos_native_span_index_rights_sha256"),
        sa.CheckConstraint("embedding_version <> ''", name="ck_eidos_native_span_index_version"),
        sa.CheckConstraint("selection_generation > 0", name="ck_eidos_native_span_index_generation"),
    )
    op.execute("ALTER TABLE eidos_native_span_index ALTER COLUMN embedding TYPE vector USING embedding::vector")
    op.create_check_constraint(
        "ck_eidos_native_span_index_vector_dimensions", "eidos_native_span_index",
        "vector_dims(embedding) BETWEEN 1 AND 2000",
    )
    op.create_index(
        "ix_eidos_native_span_index_active_version",
        "eidos_native_span_index",
        ["tenant_id", "embedding_version", "rights_manifest_sha256", "selection_generation"],
    )
    op.execute("ALTER TABLE eidos_native_span_index ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE eidos_native_span_index FORCE ROW LEVEL SECURITY")
    op.execute(
        "CREATE POLICY eidos_native_span_index_tenant_policy ON eidos_native_span_index "
        "USING (tenant_id = current_setting('eidos.tenant_id', true)) "
        "WITH CHECK (tenant_id = current_setting('eidos.tenant_id', true))"
    )
    manifest = json.loads((Path(__file__).resolve().parents[1] / "checksums.json").read_text(encoding="utf-8"))
    op.execute(sa.text(
        "INSERT INTO eidos_migration_checksums (revision, sha256) VALUES (:revision, :sha256)"
    ).bindparams(revision=revision, sha256=manifest[Path(__file__).name]))


def downgrade() -> None:
    op.drop_constraint(
        "ck_eidos_native_span_index_vector_dimensions", "eidos_native_span_index", type_="check",
    )
    op.drop_index("ix_eidos_native_span_index_active_version", table_name="eidos_native_span_index")
    op.drop_table("eidos_native_span_index")
    op.execute(sa.text(
        "DELETE FROM eidos_migration_checksums WHERE revision=:revision"
    ).bindparams(revision=revision))
