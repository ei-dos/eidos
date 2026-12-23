"""Store tenant-scoped version-bound vectors for approved PDM meanings."""

from __future__ import annotations

import json
from pathlib import Path

from alembic import op
import sqlalchemy as sa


revision = "0013_meaning_vectors"
down_revision = "0012_span_transform_version"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "eidos_meaning_vectors",
        sa.Column("tenant_id", sa.Text(), nullable=False),
        sa.Column("meaning_id", sa.Text(), nullable=False),
        sa.Column("map_version", sa.Text(), nullable=False),
        sa.Column("model_revision", sa.Text(), nullable=False),
        sa.Column("definition_sha256", sa.String(64), nullable=False),
        sa.Column("embedding", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.PrimaryKeyConstraint(
            "tenant_id", "meaning_id", "map_version", "model_revision",
            name="pk_eidos_meaning_vectors",
        ),
        sa.CheckConstraint("tenant_id <> ''", name="ck_eidos_meaning_vectors_tenant"),
        sa.CheckConstraint("meaning_id <> ''", name="ck_eidos_meaning_vectors_meaning_id"),
        sa.CheckConstraint("map_version <> ''", name="ck_eidos_meaning_vectors_map_version"),
        sa.CheckConstraint("model_revision <> ''", name="ck_eidos_meaning_vectors_model_revision"),
        sa.CheckConstraint(
            "definition_sha256 ~ '^[0-9a-f]{64}$'", name="ck_eidos_meaning_vectors_definition_sha256",
        ),
    )
    op.execute(
        "ALTER TABLE eidos_meaning_vectors ALTER COLUMN embedding "
        "TYPE vector(1024) USING embedding::vector(1024)"
    )
    op.create_check_constraint(
        "ck_eidos_meaning_vectors_dimensions", "eidos_meaning_vectors",
        "vector_dims(embedding) = 1024",
    )
    op.create_check_constraint(
        "ck_eidos_meaning_vectors_normalized", "eidos_meaning_vectors",
        "abs(vector_norm(embedding) - 1.0) <= 0.0001",
    )
    op.create_index(
        "ix_eidos_meaning_vectors_map_model",
        "eidos_meaning_vectors",
        ["tenant_id", "map_version", "model_revision"],
    )
    op.execute("ALTER TABLE eidos_meaning_vectors ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE eidos_meaning_vectors FORCE ROW LEVEL SECURITY")
    op.execute(
        "CREATE POLICY eidos_meaning_vectors_tenant_policy ON eidos_meaning_vectors "
        "USING (tenant_id = current_setting('eidos.tenant_id', true)) "
        "WITH CHECK (tenant_id = current_setting('eidos.tenant_id', true))"
    )
    manifest = json.loads((Path(__file__).resolve().parents[1] / "checksums.json").read_text(encoding="utf-8"))
    op.execute(sa.text(
        "INSERT INTO eidos_migration_checksums (revision, sha256) VALUES (:revision, :sha256)"
    ).bindparams(revision=revision, sha256=manifest[Path(__file__).name]))


def downgrade() -> None:
    op.drop_constraint(
        "ck_eidos_meaning_vectors_normalized", "eidos_meaning_vectors", type_="check",
    )
    op.drop_constraint(
        "ck_eidos_meaning_vectors_dimensions", "eidos_meaning_vectors", type_="check",
    )
    op.drop_index("ix_eidos_meaning_vectors_map_model", table_name="eidos_meaning_vectors")
    op.drop_table("eidos_meaning_vectors")
    op.execute(sa.text(
        "DELETE FROM eidos_migration_checksums WHERE revision=:revision"
    ).bindparams(revision=revision))
