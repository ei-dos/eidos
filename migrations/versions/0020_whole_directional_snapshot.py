"""Persist whole-selection directional lights without duplicating source evidence."""
from pathlib import Path
import json
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

revision = "0020_whole_directional_snapshot"
down_revision = "0019_directional_cache"
branch_labels = None
depends_on = None

def upgrade():
    op.create_table(
        "eidos_whole_directional_snapshot",
        sa.Column("tenant_id",sa.Text(),nullable=False),
        sa.Column("stored_snapshot_id",sa.Text(),nullable=False),
        sa.Column("selection_generation",sa.BigInteger(),nullable=False),
        sa.Column("grant_sha256",sa.String(64),nullable=False),
        sa.Column("model_revision",sa.Text(),nullable=False),
        sa.Column("embedding_version",sa.Text(),nullable=False),
        sa.Column("address_version",sa.Text(),nullable=False),
        sa.Column("layout_version",sa.Text(),nullable=False),
        sa.Column("formula_version",sa.Text(),nullable=False),
        sa.Column("payload",JSONB(),nullable=False),
        sa.Column("created_at",sa.DateTime(timezone=True),nullable=False,server_default=sa.text("clock_timestamp()")),
        sa.PrimaryKeyConstraint("tenant_id","stored_snapshot_id",name="pk_eidos_whole_directional_snapshot"),
        sa.ForeignKeyConstraint(["tenant_id","stored_snapshot_id"],["eidos_moonphase_snapshots.tenant_id","eidos_moonphase_snapshots.stored_snapshot_id"],ondelete="CASCADE"),
        sa.CheckConstraint("selection_generation > 0",name="ck_whole_directional_generation"),
        sa.CheckConstraint("grant_sha256 ~ '^[a-f0-9]{64}$'",name="ck_whole_directional_grant_sha"),
    )
    op.execute("ALTER TABLE eidos_whole_directional_snapshot ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE eidos_whole_directional_snapshot FORCE ROW LEVEL SECURITY")
    op.execute("CREATE POLICY eidos_whole_directional_tenant ON eidos_whole_directional_snapshot USING (tenant_id=current_setting('eidos.tenant_id',true)) WITH CHECK (tenant_id=current_setting('eidos.tenant_id',true))")
    op.execute("""CREATE FUNCTION eidos_purge_whole_directional() RETURNS trigger LANGUAGE plpgsql AS $$
    BEGIN
      IF TG_OP='DELETE' THEN
        DELETE FROM eidos_whole_directional_snapshot WHERE tenant_id=OLD.tenant_id;
        RETURN OLD;
      END IF;
      DELETE FROM eidos_whole_directional_snapshot WHERE tenant_id=NEW.tenant_id;
      RETURN NEW;
    END $$""")
    op.execute("CREATE TRIGGER eidos_whole_directional_selection_purge AFTER UPDATE OF generation OR DELETE ON eidos_active_import_selections FOR EACH ROW EXECUTE FUNCTION eidos_purge_whole_directional()")
    op.execute("CREATE TRIGGER eidos_whole_directional_deletion_purge AFTER INSERT ON eidos_deletion_ledger FOR EACH ROW EXECUTE FUNCTION eidos_purge_whole_directional()")
    op.execute("CREATE TRIGGER eidos_whole_directional_rights_purge AFTER INSERT OR UPDATE OF state ON eidos_native_span_rights FOR EACH ROW WHEN (NEW.state='withdrawn') EXECUTE FUNCTION eidos_purge_whole_directional()")
    manifest=json.loads((Path(__file__).resolve().parents[1]/"checksums.json").read_text())
    op.execute(sa.text("INSERT INTO eidos_migration_checksums (revision,sha256) VALUES (:revision,:sha)").bindparams(revision=revision,sha=manifest[Path(__file__).name]))

def downgrade():
    op.execute("DROP TRIGGER eidos_whole_directional_rights_purge ON eidos_native_span_rights")
    op.execute("DROP TRIGGER eidos_whole_directional_deletion_purge ON eidos_deletion_ledger")
    op.execute("DROP TRIGGER eidos_whole_directional_selection_purge ON eidos_active_import_selections")
    op.execute("DROP FUNCTION eidos_purge_whole_directional()")
    op.drop_table("eidos_whole_directional_snapshot")
    op.execute(sa.text("DELETE FROM eidos_migration_checksums WHERE revision=:revision").bindparams(revision=revision))
