"""Persist deletion fences and reject writes for revoked source digests."""
from __future__ import annotations

import json
from pathlib import Path

from alembic import op
import sqlalchemy as sa


revision = "0018_m7_deletion_ledger"
down_revision = "0017_versioned_observation_refs"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "eidos_deletion_ledger",
        sa.Column("tenant_id", sa.Text(), nullable=False),
        sa.Column("deletion_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("scope", sa.Text(), nullable=False),
        sa.Column("source_sha256", sa.String(64), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False,
                  server_default=sa.text("clock_timestamp()")),
        sa.PrimaryKeyConstraint("tenant_id", "deletion_id", name="pk_eidos_deletion_ledger"),
        sa.CheckConstraint(
            "(scope = 'file' AND source_sha256 ~ '^[0-9a-f]{64}$') OR "
            "(scope = 'all_data' AND source_sha256 IS NULL)",
            name="ck_eidos_deletion_scope_digest",
        ),
    )
    op.create_index(
        "uq_eidos_deletion_file_digest", "eidos_deletion_ledger",
        ["tenant_id", "source_sha256"], unique=True,
        postgresql_where=sa.text("scope = 'file'"),
    )
    op.create_index(
        "uq_eidos_deletion_all_data", "eidos_deletion_ledger",
        ["tenant_id"], unique=True,
        postgresql_where=sa.text("scope = 'all_data'"),
    )
    op.execute("ALTER TABLE eidos_deletion_ledger ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE eidos_deletion_ledger FORCE ROW LEVEL SECURITY")
    op.execute(
        "CREATE POLICY eidos_deletion_ledger_tenant_policy ON eidos_deletion_ledger "
        "USING (tenant_id = current_setting('eidos.tenant_id', true)) "
        "WITH CHECK (tenant_id = current_setting('eidos.tenant_id', true))"
    )
    op.execute("""
        CREATE FUNCTION eidos_reject_revoked_source() RETURNS trigger
        LANGUAGE plpgsql AS $$
        DECLARE source_digest text;
        BEGIN
            source_digest := NULLIF(to_jsonb(NEW)->>TG_ARGV[0], '');
            IF EXISTS (
                SELECT 1 FROM eidos_deletion_ledger d
                WHERE d.tenant_id = NEW.tenant_id
                  AND (d.scope = 'all_data'
                       OR (d.scope = 'file' AND d.source_sha256 = source_digest))
            ) THEN
                RAISE EXCEPTION 'source is revoked by the tenant deletion ledger'
                    USING ERRCODE = '23514', CONSTRAINT = 'ck_eidos_source_not_revoked';
            END IF;
            RETURN NEW;
        END
        $$
    """)
    for table, digest_column in (
        ("eidos_import_request_items", "source_sha256"),
        ("eidos_imports", "source_sha256"),
        ("eidos_parser_quarantine_records", "source_sha256_utf8"),
    ):
        op.execute(
            f"CREATE TRIGGER {table}_deletion_fence BEFORE INSERT OR UPDATE OF {digest_column}, tenant_id "
            f"ON {table} FOR EACH ROW EXECUTE FUNCTION eidos_reject_revoked_source('{digest_column}')"
        )

    manifest = json.loads(
        (Path(__file__).resolve().parents[1] / "checksums.json").read_text(encoding="utf-8")
    )
    op.execute(sa.text(
        "INSERT INTO eidos_migration_checksums (revision, sha256) VALUES (:revision, :sha256)"
    ).bindparams(revision=revision, sha256=manifest[Path(__file__).name]))


def downgrade() -> None:
    for table in (
        "eidos_import_request_items", "eidos_imports", "eidos_parser_quarantine_records",
    ):
        op.execute(f"DROP TRIGGER {table}_deletion_fence ON {table}")
    op.execute("DROP FUNCTION eidos_reject_revoked_source()")
    op.drop_index("uq_eidos_deletion_all_data", table_name="eidos_deletion_ledger")
    op.drop_index("uq_eidos_deletion_file_digest", table_name="eidos_deletion_ledger")
    op.drop_table("eidos_deletion_ledger")
    op.execute(sa.text(
        "DELETE FROM eidos_migration_checksums WHERE revision=:revision"
    ).bindparams(revision=revision))
