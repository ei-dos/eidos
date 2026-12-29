"""Keep separate evidence aliases per observation-rule version without deleting history."""
from __future__ import annotations
import json
from pathlib import Path
from alembic import op
import sqlalchemy as sa

revision = "0017_versioned_observation_refs"
down_revision = "0016_pilot_jobs"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("eidos_pdm_import_observation_refs", sa.Column("observation_version",sa.Text(),nullable=True))
    op.execute(sa.text("UPDATE eidos_pdm_import_observation_refs AS ref SET observation_version=o.observation_version "
                       "FROM eidos_pdm_observations AS o WHERE o.tenant_id=ref.tenant_id AND o.observation_row_id=ref.observation_row_id"))
    op.alter_column("eidos_pdm_import_observation_refs","observation_version",nullable=False)
    op.create_unique_constraint("uq_eidos_pdm_observation_version_row","eidos_pdm_observations",["tenant_id","observation_row_id","observation_version"])
    op.create_foreign_key("fk_eidos_pdm_ref_version","eidos_pdm_import_observation_refs","eidos_pdm_observations",
                          ["tenant_id","observation_row_id","observation_version"],["tenant_id","observation_row_id","observation_version"],ondelete="CASCADE")
    op.create_unique_constraint("uq_eidos_pdm_import_evidence_version_ref","eidos_pdm_import_observation_refs",["tenant_id","import_id","evidence_id","observation_version"])
    op.drop_constraint("uq_eidos_pdm_import_evidence_ref","eidos_pdm_import_observation_refs",type_="unique")
    manifest=json.loads((Path(__file__).resolve().parents[1]/"checksums.json").read_text(encoding="utf-8"))
    op.execute(sa.text("INSERT INTO eidos_migration_checksums (revision,sha256) VALUES (:revision,:sha256)").bindparams(revision=revision,sha256=manifest[Path(__file__).name]))


def downgrade() -> None:
    # The unique constraint will refuse downgrade on multi-version history;
    # never silently discard observations to pass the downgrade.
    op.create_unique_constraint("uq_eidos_pdm_import_evidence_ref","eidos_pdm_import_observation_refs",["tenant_id","import_id","evidence_id"])
    op.drop_constraint("uq_eidos_pdm_import_evidence_version_ref","eidos_pdm_import_observation_refs",type_="unique")
    op.drop_constraint("fk_eidos_pdm_ref_version","eidos_pdm_import_observation_refs",type_="foreignkey")
    op.drop_constraint("uq_eidos_pdm_observation_version_row","eidos_pdm_observations",type_="unique")
    op.drop_column("eidos_pdm_import_observation_refs","observation_version")
    op.execute(sa.text("DELETE FROM eidos_migration_checksums WHERE revision=:revision").bindparams(revision=revision))
