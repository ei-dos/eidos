"""Index immutable batch sidecar lineage for SQL lookup."""

from __future__ import annotations

import json
from pathlib import Path

from alembic import op
import sqlalchemy as sa

revision = "0008_batch_artifact_lineage"
down_revision = "0007_import_job_outbox"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "eidos_batch_artifact_lineage",
        sa.Column("release_id", sa.Text(), nullable=False),
        sa.Column("release_source_id", sa.Text(), nullable=False),
        sa.Column("release_revision", sa.Text(), nullable=False),
        sa.Column("run_id", sa.Text(), nullable=False),
        sa.Column("attempt", sa.Integer(), nullable=False),
        sa.Column("transform_version", sa.Text(), nullable=False),
        sa.Column("schema_version", sa.Text(), nullable=False),
        sa.Column("config_sha256", sa.String(64), nullable=False),
        sa.Column("code_version", sa.Text(), nullable=False),
        sa.Column("release_sha256", sa.String(64), nullable=False),
        sa.Column("artifact_sha256", sa.String(64), nullable=False),
        sa.Column("artifact_path", sa.Text(), nullable=False),
        sa.Column("lineage_sha256", sa.String(64), nullable=False),
        sa.PrimaryKeyConstraint("release_id", "run_id", "attempt", name="pk_eidos_batch_artifact_lineage"),
        sa.CheckConstraint("attempt > 0", name="ck_eidos_batch_lineage_attempt"),
        *[sa.CheckConstraint(f"{field} ~ '^[0-9a-f]{{64}}$'", name=f"ck_eidos_batch_lineage_{field}")
          for field in ("config_sha256", "release_sha256", "artifact_sha256", "lineage_sha256")],
    )
    op.create_index("ix_eidos_batch_lineage_release_attempt",
                    "eidos_batch_artifact_lineage", ["release_id", "attempt"])
    op.create_index("ix_eidos_batch_lineage_artifact",
                    "eidos_batch_artifact_lineage", ["artifact_sha256", "release_id", "run_id", "attempt"])
    manifest = json.loads((Path(__file__).resolve().parents[1] / "checksums.json").read_text())
    checksum = manifest[Path(__file__).name]
    op.execute(sa.text(
        "INSERT INTO eidos_migration_checksums (revision, sha256) VALUES (:revision, :sha256)"
    ).bindparams(revision=revision, sha256=checksum))


def downgrade() -> None:
    op.drop_index("ix_eidos_batch_lineage_artifact", table_name="eidos_batch_artifact_lineage")
    op.drop_index("ix_eidos_batch_lineage_release_attempt", table_name="eidos_batch_artifact_lineage")
    op.drop_table("eidos_batch_artifact_lineage")
    op.execute(sa.text("DELETE FROM eidos_migration_checksums WHERE revision=:revision").bindparams(revision=revision))
