"""Persist tenant-scoped Moonphase snapshots and exact selection lineage."""

from __future__ import annotations

import json
from pathlib import Path

from alembic import op
import sqlalchemy as sa


revision = "0005_moonphase_snapshots"
down_revision = "0004_pdm_projection"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "eidos_moonphase_snapshots",
        sa.Column("tenant_id", sa.Text(), nullable=False),
        sa.Column("stored_snapshot_id", sa.Text(), nullable=False),
        sa.Column("content_snapshot_id", sa.Text(), nullable=False),
        sa.Column("content_sha256", sa.String(64), nullable=False),
        sa.Column("selection_sha256", sa.String(64), nullable=False),
        sa.Column("selection_version", sa.Text(), nullable=False),
        sa.Column("map_version", sa.Text(), nullable=False),
        sa.Column("crosswalk_version", sa.Text(), nullable=False),
        sa.Column("formula_version", sa.Text(), nullable=False),
        sa.Column("geometry_version", sa.Text(), nullable=False),
        sa.Column("start_utc", sa.DateTime(timezone=True), nullable=False),
        sa.Column("end_utc", sa.DateTime(timezone=True), nullable=False),
        sa.Column("timezone_name", sa.Text(), nullable=False),
        sa.Column("observation_rule_versions", sa.JSON(), nullable=False),
        sa.Column("unknown_time_observation_count", sa.Integer(), nullable=False),
        sa.PrimaryKeyConstraint("tenant_id", "stored_snapshot_id", name="pk_eidos_moonphase_snapshots"),
        sa.CheckConstraint("tenant_id <> '' AND stored_snapshot_id <> '' AND content_snapshot_id <> ''", name="ck_eidos_moonphase_snapshot_ids"),
        sa.CheckConstraint("content_sha256 ~ '^[0-9a-f]{64}$' AND selection_sha256 ~ '^[0-9a-f]{64}$'", name="ck_eidos_moonphase_snapshot_hashes"),
        sa.CheckConstraint("start_utc < end_utc AND unknown_time_observation_count >= 0", name="ck_eidos_moonphase_snapshot_range"),
    )
    op.create_table(
        "eidos_moonphase_selection_refs",
        sa.Column("tenant_id", sa.Text(), nullable=False),
        sa.Column("stored_snapshot_id", sa.Text(), nullable=False),
        sa.Column("request_id", sa.Text(), nullable=False),
        sa.Column("item_order", sa.Integer(), nullable=False),
        sa.Column("import_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.PrimaryKeyConstraint("tenant_id", "stored_snapshot_id", "request_id", "item_order", name="pk_eidos_moonphase_selection_refs"),
        sa.ForeignKeyConstraint(["tenant_id", "stored_snapshot_id"], ["eidos_moonphase_snapshots.tenant_id", "eidos_moonphase_snapshots.stored_snapshot_id"], ondelete="CASCADE", name="fk_eidos_moonphase_selection_snapshot"),
        sa.ForeignKeyConstraint(["tenant_id", "request_id"], ["eidos_import_requests.tenant_id", "eidos_import_requests.request_id"], name="fk_eidos_moonphase_selection_request"),
        sa.ForeignKeyConstraint(["tenant_id", "import_id"], ["eidos_imports.tenant_id", "eidos_imports.import_id"], ondelete="RESTRICT", name="fk_eidos_moonphase_selection_import"),
        sa.CheckConstraint("item_order >= 0", name="ck_eidos_moonphase_selection_order"),
    )
    op.create_index("ix_eidos_moonphase_selection_import", "eidos_moonphase_selection_refs", ["tenant_id", "import_id"])
    op.create_table(
        "eidos_moonphase_cells",
        sa.Column("tenant_id", sa.Text(), nullable=False),
        sa.Column("stored_snapshot_id", sa.Text(), nullable=False),
        sa.Column("slot_id", sa.Text(), nullable=False),
        sa.Column("coordinate_x", sa.Float(), nullable=False),
        sa.Column("coordinate_y", sa.Float(), nullable=False),
        sa.Column("coordinate_z", sa.Float(), nullable=False),
        sa.Column("frequency", sa.Float(), nullable=False),
        sa.Column("brightness", sa.Float(), nullable=False),
        sa.Column("observation_count", sa.Integer(), nullable=False),
        sa.PrimaryKeyConstraint("tenant_id", "stored_snapshot_id", "slot_id", name="pk_eidos_moonphase_cells"),
        sa.ForeignKeyConstraint(["tenant_id", "stored_snapshot_id"], ["eidos_moonphase_snapshots.tenant_id", "eidos_moonphase_snapshots.stored_snapshot_id"], ondelete="CASCADE", name="fk_eidos_moonphase_cell_snapshot"),
        sa.CheckConstraint("frequency > 0 AND brightness > 0 AND brightness < 1 AND observation_count > 0", name="ck_eidos_moonphase_cell_values"),
    )
    op.create_table(
        "eidos_moonphase_cell_observations",
        sa.Column("tenant_id", sa.Text(), nullable=False),
        sa.Column("stored_snapshot_id", sa.Text(), nullable=False),
        sa.Column("slot_id", sa.Text(), nullable=False),
        sa.Column("import_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("observation_id", sa.Text(), nullable=False),
        sa.PrimaryKeyConstraint("tenant_id", "stored_snapshot_id", "slot_id", "observation_id", name="pk_eidos_moonphase_cell_observations"),
        sa.ForeignKeyConstraint(["tenant_id", "stored_snapshot_id", "slot_id"], ["eidos_moonphase_cells.tenant_id", "eidos_moonphase_cells.stored_snapshot_id", "eidos_moonphase_cells.slot_id"], ondelete="CASCADE", name="fk_eidos_moonphase_cell_observation_cell"),
        sa.ForeignKeyConstraint(["tenant_id", "import_id", "observation_id"], ["eidos_pdm_import_observation_refs.tenant_id", "eidos_pdm_import_observation_refs.import_id", "eidos_pdm_import_observation_refs.observation_id"], name="fk_eidos_moonphase_cell_observation_pdm"),
    )
    op.create_table(
        "eidos_moonphase_unassigned",
        sa.Column("tenant_id", sa.Text(), nullable=False),
        sa.Column("stored_snapshot_id", sa.Text(), nullable=False),
        sa.Column("import_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("observation_id", sa.Text(), nullable=False),
        sa.Column("reason", sa.Text(), nullable=False),
        sa.PrimaryKeyConstraint("tenant_id", "stored_snapshot_id", "observation_id", name="pk_eidos_moonphase_unassigned"),
        sa.ForeignKeyConstraint(["tenant_id", "stored_snapshot_id"], ["eidos_moonphase_snapshots.tenant_id", "eidos_moonphase_snapshots.stored_snapshot_id"], ondelete="CASCADE", name="fk_eidos_moonphase_unassigned_snapshot"),
        sa.ForeignKeyConstraint(["tenant_id", "import_id", "observation_id"], ["eidos_pdm_import_observation_refs.tenant_id", "eidos_pdm_import_observation_refs.import_id", "eidos_pdm_import_observation_refs.observation_id"], name="fk_eidos_moonphase_unassigned_pdm"),
        sa.CheckConstraint("reason IN ('unsupported','ambiguous','unreviewed')", name="ck_eidos_moonphase_unassigned_reason"),
    )
    for table in ("eidos_moonphase_snapshots", "eidos_moonphase_selection_refs", "eidos_moonphase_cells", "eidos_moonphase_cell_observations", "eidos_moonphase_unassigned"):
        op.execute(sa.text(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY"))
        op.execute(sa.text(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY"))
        op.execute(sa.text(f"CREATE POLICY {table}_tenant_policy ON {table} USING (tenant_id = current_setting('eidos.tenant_id', true)) WITH CHECK (tenant_id = current_setting('eidos.tenant_id', true))"))
    manifest = json.loads((Path(__file__).resolve().parents[1] / "checksums.json").read_text(encoding="utf-8"))
    op.execute(sa.text("INSERT INTO eidos_migration_checksums (revision, sha256) VALUES (:revision, :sha256)").bindparams(revision=revision, sha256=manifest[Path(__file__).name]))


def downgrade() -> None:
    for table in ("eidos_moonphase_unassigned", "eidos_moonphase_cell_observations", "eidos_moonphase_cells", "eidos_moonphase_selection_refs", "eidos_moonphase_snapshots"):
        op.drop_table(table)
    op.execute(sa.text("DELETE FROM eidos_migration_checksums WHERE revision = :revision").bindparams(revision=revision))
