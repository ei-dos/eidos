"""Persist versioned sparse directional results with current-source fences."""
from __future__ import annotations

import json
from pathlib import Path

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB


revision = "0019_directional_cache"
down_revision = "0018_m7_deletion_ledger"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "eidos_directional_sparse_cache",
        sa.Column("tenant_id", sa.Text(), nullable=False),
        sa.Column("cache_key", sa.String(64), nullable=False),
        sa.Column("request_id", sa.Text(), nullable=False),
        sa.Column("item_order", sa.Integer(), nullable=False),
        sa.Column("selection_generation", sa.BigInteger(), nullable=False),
        sa.Column("source_sha256", sa.String(64), nullable=False),
        sa.Column("evidence_fingerprint", sa.String(64), nullable=False),
        sa.Column("map_version", sa.Text(), nullable=False),
        sa.Column("model_revision", sa.Text(), nullable=False),
        sa.Column("embedding_version", sa.Text(), nullable=False),
        sa.Column("address_version", sa.Text(), nullable=False),
        sa.Column("layout_version", sa.Text(), nullable=False),
        sa.Column("formula_version", sa.Text(), nullable=False),
        sa.Column("period_start_utc", sa.DateTime(timezone=True), nullable=False),
        sa.Column("period_end_utc", sa.DateTime(timezone=True), nullable=False),
        sa.Column("payload", JSONB(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False,
                  server_default=sa.text("clock_timestamp()")),
        sa.PrimaryKeyConstraint("tenant_id", "cache_key", name="pk_eidos_directional_sparse_cache"),
        sa.CheckConstraint("item_order >= 0", name="ck_eidos_directional_cache_item_order"),
        sa.CheckConstraint("selection_generation > 0", name="ck_eidos_directional_cache_generation"),
        sa.CheckConstraint("period_start_utc < period_end_utc", name="ck_eidos_directional_cache_period"),
        sa.CheckConstraint("cache_key ~ '^[0-9a-f]{64}$'", name="ck_eidos_directional_cache_key_sha256"),
        sa.CheckConstraint("source_sha256 ~ '^[0-9a-f]{64}$'", name="ck_eidos_directional_cache_source_sha256"),
        sa.CheckConstraint("evidence_fingerprint ~ '^[0-9a-f]{64}$'",
                           name="ck_eidos_directional_cache_evidence_sha256"),
    )
    op.create_index(
        "ix_eidos_directional_cache_request",
        "eidos_directional_sparse_cache",
        ["tenant_id", "request_id", "item_order", "selection_generation"],
    )
    op.execute("ALTER TABLE eidos_directional_sparse_cache ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE eidos_directional_sparse_cache FORCE ROW LEVEL SECURITY")
    op.execute(
        "CREATE POLICY eidos_directional_sparse_cache_tenant_policy "
        "ON eidos_directional_sparse_cache "
        "USING (tenant_id = current_setting('eidos.tenant_id', true)) "
        "WITH CHECK (tenant_id = current_setting('eidos.tenant_id', true))"
    )
    op.execute(
        "CREATE TRIGGER eidos_directional_cache_deletion_fence "
        "BEFORE INSERT OR UPDATE OF source_sha256,tenant_id ON eidos_directional_sparse_cache "
        "FOR EACH ROW EXECUTE FUNCTION eidos_reject_revoked_source('source_sha256')"
    )
    op.execute("""
        CREATE FUNCTION eidos_purge_directional_cache_on_deletion() RETURNS trigger
        LANGUAGE plpgsql AS $$
        BEGIN
            DELETE FROM eidos_directional_sparse_cache
            WHERE tenant_id = NEW.tenant_id
              AND (NEW.scope = 'all_data'
                   OR (NEW.scope = 'file' AND source_sha256 = NEW.source_sha256));
            RETURN NEW;
        END
        $$
    """)
    op.execute(
        "CREATE TRIGGER eidos_deletion_ledger_purge_directional_cache "
        "AFTER INSERT ON eidos_deletion_ledger FOR EACH ROW "
        "EXECUTE FUNCTION eidos_purge_directional_cache_on_deletion()"
    )
    op.execute("""
        CREATE FUNCTION eidos_purge_directional_cache_on_selection_change() RETURNS trigger
        LANGUAGE plpgsql AS $$
        BEGIN
            DELETE FROM eidos_directional_sparse_cache
            WHERE tenant_id = NEW.tenant_id
              AND selection_generation <> NEW.generation;
            RETURN NEW;
        END
        $$
    """)
    op.execute(
        "CREATE TRIGGER eidos_selection_change_purge_directional_cache "
        "AFTER UPDATE OF generation ON eidos_active_import_selections "
        "FOR EACH ROW WHEN (OLD.generation IS DISTINCT FROM NEW.generation) "
        "EXECUTE FUNCTION eidos_purge_directional_cache_on_selection_change()"
    )
    op.execute("""
        CREATE FUNCTION eidos_purge_directional_cache_on_rights_withdrawal() RETURNS trigger
        LANGUAGE plpgsql AS $$
        BEGIN
            IF NEW.state = 'withdrawn' THEN
                DELETE FROM eidos_directional_sparse_cache
                WHERE tenant_id = NEW.tenant_id AND source_sha256 = NEW.source_sha256;
            END IF;
            RETURN NEW;
        END
        $$
    """)
    op.execute(
        "CREATE TRIGGER eidos_rights_withdrawal_purge_directional_cache "
        "AFTER INSERT OR UPDATE OF state ON eidos_native_span_rights "
        "FOR EACH ROW EXECUTE FUNCTION eidos_purge_directional_cache_on_rights_withdrawal()"
    )

    manifest = json.loads(
        (Path(__file__).resolve().parents[1] / "checksums.json").read_text(encoding="utf-8")
    )
    op.execute(sa.text(
        "INSERT INTO eidos_migration_checksums (revision, sha256) VALUES (:revision, :sha256)"
    ).bindparams(revision=revision, sha256=manifest[Path(__file__).name]))


def downgrade() -> None:
    op.execute("DROP TRIGGER eidos_rights_withdrawal_purge_directional_cache ON eidos_native_span_rights")
    op.execute("DROP FUNCTION eidos_purge_directional_cache_on_rights_withdrawal()")
    op.execute("DROP TRIGGER eidos_selection_change_purge_directional_cache ON eidos_active_import_selections")
    op.execute("DROP FUNCTION eidos_purge_directional_cache_on_selection_change()")
    op.execute("DROP TRIGGER eidos_deletion_ledger_purge_directional_cache ON eidos_deletion_ledger")
    op.execute("DROP FUNCTION eidos_purge_directional_cache_on_deletion()")
    op.execute("DROP TRIGGER eidos_directional_cache_deletion_fence ON eidos_directional_sparse_cache")
    op.drop_index("ix_eidos_directional_cache_request", table_name="eidos_directional_sparse_cache")
    op.drop_table("eidos_directional_sparse_cache")
    op.execute(sa.text(
        "DELETE FROM eidos_migration_checksums WHERE revision=:revision"
    ).bindparams(revision=revision))
