"""Persist tenant-scoped PDM observations and versioned projections."""

from __future__ import annotations

import json
from pathlib import Path

from alembic import op
import sqlalchemy as sa


revision = "0004_pdm_projection"
down_revision = "0003_m3_import_lifecycle"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "eidos_pdm_observations",
        sa.Column("tenant_id", sa.Text(), nullable=False),
        sa.Column("observation_row_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("identity_import_id", sa.Uuid(as_uuid=True)),
        sa.Column("source_namespace", sa.Text()),
        sa.Column("source_id", sa.Text()),
        sa.Column("source_revision", sa.Text()),
        sa.Column("conversation_id", sa.Text()),
        sa.Column("observation_version", sa.Text(), nullable=False),
        sa.Column("observation_type", sa.Text(), nullable=False),
        sa.Column("meaning_unit_id", sa.Text()),
        sa.Column("source_message_id", sa.Text(), nullable=False),
        sa.Column("content_part_id", sa.Text(), nullable=False),
        sa.Column("source_role", sa.Text(), nullable=False),
        sa.Column("evidence_start", sa.Integer(), nullable=False),
        sa.Column("evidence_end", sa.Integer(), nullable=False),
        sa.Column("evidence_sha256_utf8", sa.String(64), nullable=False),
        sa.Column("source_time_original", sa.Text()),
        sa.Column("source_time_zone", sa.Text()),
        sa.Column("source_time_utc", sa.DateTime(timezone=True)),
        sa.Column("source_time_state", sa.Text(), nullable=False),
        sa.Column("hlm_catalog_version", sa.Text()),
        sa.Column("hlm_resolver_version", sa.Text()),
        sa.Column("hlm_decision", sa.Text()),
        sa.Column("hlm_concept_id", sa.Text()),
        sa.Column("hlm_candidate_ids", sa.JSON()),
        sa.Column("hlm_reason_code", sa.Text()),
        sa.Column("attributed_speaker", sa.Text()),
        sa.Column("user_adopted", sa.Boolean(), nullable=False),
        sa.Column("adoption_context", sa.Text()),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.PrimaryKeyConstraint("tenant_id", "observation_row_id", name="pk_eidos_pdm_observations"),
        sa.ForeignKeyConstraint(
            ["tenant_id", "identity_import_id"], ["eidos_imports.tenant_id", "eidos_imports.import_id"],
            name="fk_eidos_pdm_observation_identity_import", ondelete="CASCADE",
        ),
        sa.CheckConstraint("tenant_id <> ''", name="ck_eidos_pdm_observation_tenant"),
        sa.CheckConstraint("observation_version <> '' AND observation_type <> ''", name="ck_eidos_pdm_observation_ids"),
        sa.CheckConstraint("source_role = 'user'", name="ck_eidos_pdm_observation_user_role"),
        sa.CheckConstraint("evidence_start >= 0 AND evidence_end > evidence_start", name="ck_eidos_pdm_observation_span"),
        sa.CheckConstraint("evidence_sha256_utf8 ~ '^[0-9a-f]{64}$'", name="ck_eidos_pdm_observation_digest"),
        sa.CheckConstraint("source_time_state IN ('known','unknown')", name="ck_eidos_pdm_observation_time_state"),
        sa.CheckConstraint(
            "(source_time_state='unknown' AND source_time_original IS NULL AND source_time_zone IS NULL AND source_time_utc IS NULL) OR "
            "(source_time_state='known' AND source_time_original IS NOT NULL AND source_time_utc IS NOT NULL)",
            name="ck_eidos_pdm_observation_time_consistency",
        ),
        sa.CheckConstraint(
            "(hlm_catalog_version IS NULL AND hlm_resolver_version IS NULL AND "
            "hlm_decision IS NULL AND hlm_concept_id IS NULL AND hlm_candidate_ids IS NULL AND hlm_reason_code IS NULL) OR "
            "(hlm_catalog_version IS NOT NULL AND hlm_resolver_version IS NOT NULL AND "
            "hlm_decision IN ('mapped','broader','abstain') AND hlm_candidate_ids IS NOT NULL AND hlm_reason_code IS NOT NULL)",
            name="ck_eidos_pdm_observation_hlm_state",
        ),
        sa.CheckConstraint(
            "(user_adopted = false AND adoption_context IS NULL) OR "
            "(user_adopted = true AND attributed_speaker IS NOT NULL AND adoption_context IS NOT NULL AND adoption_context <> '')",
            name="ck_eidos_pdm_observation_adoption",
        ),
        sa.CheckConstraint("observation_type <> 'quoted_context' OR user_adopted = false", name="ck_eidos_pdm_quoted_context_not_adopted"),
    )
    op.execute("""
        CREATE UNIQUE INDEX uq_eidos_pdm_observation_source_evidence
        ON eidos_pdm_observations (
            tenant_id, identity_import_id, source_namespace, source_id, source_revision, conversation_id,
            source_message_id, content_part_id, evidence_start, evidence_end, evidence_sha256_utf8,
            observation_type, meaning_unit_id, observation_version
        ) NULLS NOT DISTINCT
    """)

    op.create_table(
        "eidos_pdm_import_observation_refs",
        sa.Column("tenant_id", sa.Text(), nullable=False),
        sa.Column("import_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("observation_id", sa.Text(), nullable=False),
        sa.Column("observation_row_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("evidence_id", sa.Text(), nullable=False),
        sa.Column("source_message_locator", sa.Text(), nullable=False),
        sa.Column("hlm_resolution_id", sa.Text()),
        sa.PrimaryKeyConstraint("tenant_id", "import_id", "observation_id", name="pk_eidos_pdm_import_observation_refs"),
        sa.UniqueConstraint("tenant_id", "import_id", "evidence_id", name="uq_eidos_pdm_import_evidence_ref"),
        sa.ForeignKeyConstraint(
            ["tenant_id", "import_id"], ["eidos_imports.tenant_id", "eidos_imports.import_id"],
            name="fk_eidos_pdm_observation_ref_import", ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "import_id", "evidence_id"],
            ["eidos_evidence_spans.tenant_id", "eidos_evidence_spans.import_id", "eidos_evidence_spans.evidence_id"],
            name="fk_eidos_pdm_observation_ref_evidence", ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "observation_row_id"], ["eidos_pdm_observations.tenant_id", "eidos_pdm_observations.observation_row_id"],
            name="fk_eidos_pdm_observation_ref_row", ondelete="CASCADE",
        ),
        sa.CheckConstraint("observation_id <> ''", name="ck_eidos_pdm_observation_ref_id"),
    )

    op.create_table(
        "eidos_pdm_memberships",
        sa.Column("tenant_id", sa.Text(), nullable=False),
        sa.Column("observation_row_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("slot_id", sa.Text(), nullable=False),
        sa.Column("map_version", sa.Text(), nullable=False),
        sa.Column("crosswalk_version", sa.Text(), nullable=False),
        sa.Column("reason", sa.Text(), nullable=False),
        sa.Column("weight", sa.Float(), nullable=False),
        sa.PrimaryKeyConstraint("tenant_id", "observation_row_id", "slot_id", "map_version", "crosswalk_version", name="pk_eidos_pdm_memberships"),
        sa.ForeignKeyConstraint(
            ["tenant_id", "observation_row_id"], ["eidos_pdm_observations.tenant_id", "eidos_pdm_observations.observation_row_id"],
            name="fk_eidos_pdm_membership_observation", ondelete="CASCADE",
        ),
        sa.CheckConstraint("slot_id <> '' AND map_version <> '' AND crosswalk_version <> '' AND reason <> ''", name="ck_eidos_pdm_membership_text"),
        sa.CheckConstraint("weight >= 0 AND weight <= 1 AND weight <> 'NaN'::double precision", name="ck_eidos_pdm_membership_weight"),
    )

    op.create_table(
        "eidos_pdm_unassigned",
        sa.Column("tenant_id", sa.Text(), nullable=False),
        sa.Column("observation_row_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("map_version", sa.Text(), nullable=False),
        sa.Column("crosswalk_version", sa.Text(), nullable=False),
        sa.Column("reason", sa.Text(), nullable=False),
        sa.PrimaryKeyConstraint("tenant_id", "observation_row_id", "map_version", "crosswalk_version", name="pk_eidos_pdm_unassigned"),
        sa.ForeignKeyConstraint(
            ["tenant_id", "observation_row_id"], ["eidos_pdm_observations.tenant_id", "eidos_pdm_observations.observation_row_id"],
            name="fk_eidos_pdm_unassigned_observation", ondelete="CASCADE",
        ),
        sa.CheckConstraint("map_version <> '' AND crosswalk_version <> ''", name="ck_eidos_pdm_unassigned_versions"),
        sa.CheckConstraint("reason IN ('unsupported','ambiguous','unreviewed')", name="ck_eidos_pdm_unassigned_reason"),
    )

    for table in (
        "eidos_pdm_observations", "eidos_pdm_import_observation_refs", "eidos_pdm_memberships", "eidos_pdm_unassigned"
    ):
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
    for table in (
        "eidos_pdm_unassigned", "eidos_pdm_memberships", "eidos_pdm_import_observation_refs", "eidos_pdm_observations"
    ):
        op.drop_table(table)
    op.execute(sa.text("DELETE FROM eidos_migration_checksums WHERE revision = :revision").bindparams(revision=revision))
