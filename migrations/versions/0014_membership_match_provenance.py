"""Persist original semantic matching provenance without inventing historical scores."""
from pathlib import Path
import json
from alembic import op
import sqlalchemy as sa

revision = "0014_membership_match_provenance"
down_revision = "0013_meaning_vectors"
branch_labels = None
depends_on = None

def upgrade() -> None:
    table = "eidos_pdm_memberships"
    op.add_column(table, sa.Column("cosine_similarity", sa.Float(), nullable=True))
    op.add_column(table, sa.Column("model_revision", sa.Text(), nullable=True))
    op.add_column(table, sa.Column("embedding_version", sa.Text(), nullable=True))
    op.add_column(table, sa.Column("rule_sha256", sa.String(64), nullable=True))
    op.create_check_constraint(
        "ck_eidos_pdm_membership_match_provenance", table,
        "(cosine_similarity IS NULL AND model_revision IS NULL AND embedding_version IS NULL AND rule_sha256 IS NULL)"
        " OR (cosine_similarity IS NOT NULL AND cosine_similarity BETWEEN -1 AND 1"
        " AND model_revision IS NOT NULL AND model_revision <> ''"
        " AND embedding_version IS NOT NULL AND embedding_version <> ''"
        " AND rule_sha256 IS NOT NULL AND rule_sha256 ~ '^[0-9a-f]{64}$')",
    )
    manifest = json.loads((Path(__file__).resolve().parents[1] / "checksums.json").read_text())
    op.execute(sa.text("INSERT INTO eidos_migration_checksums (revision, sha256) VALUES (:revision,:sha256)")
               .bindparams(revision=revision, sha256=manifest[Path(__file__).name]))

def downgrade() -> None:
    op.drop_constraint("ck_eidos_pdm_membership_match_provenance", "eidos_pdm_memberships", type_="check")
    for name in ("rule_sha256", "embedding_version", "model_revision", "cosine_similarity"):
        op.drop_column("eidos_pdm_memberships", name)
    op.execute(sa.text("DELETE FROM eidos_migration_checksums WHERE revision=:revision").bindparams(revision=revision))
