"""Persist parser-level quarantine records without import dependencies."""

from __future__ import annotations

import json
from pathlib import Path

from alembic import op
import sqlalchemy as sa


revision = "0002_parser_quarantine_records"
down_revision = "0001_m1_source_evidence"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "eidos_parser_quarantine_records",
        sa.Column("tenant_id", sa.Text(), nullable=False),
        sa.Column("quarantine_record_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("source_id", sa.Text()),
        sa.Column("source_revision", sa.Text()),
        sa.Column("source_sha256_utf8", sa.Text(), nullable=False),
        sa.Column("reason", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.PrimaryKeyConstraint("tenant_id", "quarantine_record_id", name="pk_eidos_parser_quarantine_records"),
        sa.CheckConstraint("tenant_id <> ''", name="ck_eidos_parser_quarantine_tenant_nonempty"),
        sa.CheckConstraint(
            "source_sha256_utf8 = '' OR source_sha256_utf8 ~ '^[0-9a-f]{64}$'",
            name="ck_eidos_parser_quarantine_digest",
        ),
    )
    # NULLS NOT DISTINCT makes absent source identity participate in replay
    # identity without inventing a source ID. Empty digests are excluded.
    op.execute(
        "CREATE UNIQUE INDEX uq_eidos_parser_quarantine_replay "
        "ON eidos_parser_quarantine_records "
        "(tenant_id, source_sha256_utf8, source_id, source_revision) "
        "NULLS NOT DISTINCT WHERE source_sha256_utf8 <> ''"
    )
    op.execute("ALTER TABLE eidos_parser_quarantine_records ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE eidos_parser_quarantine_records FORCE ROW LEVEL SECURITY")
    op.execute(
        "CREATE POLICY eidos_parser_quarantine_records_tenant_policy "
        "ON eidos_parser_quarantine_records "
        "USING (tenant_id = current_setting('eidos.tenant_id', true)) "
        "WITH CHECK (tenant_id = current_setting('eidos.tenant_id', true))"
    )
    manifest = json.loads((Path(__file__).resolve().parents[1] / "checksums.json").read_text(encoding="utf-8"))
    checksum = manifest[Path(__file__).name]
    op.execute(
        sa.text("INSERT INTO eidos_migration_checksums (revision, sha256) VALUES (:revision, :sha256)")
        .bindparams(revision=revision, sha256=checksum)
    )


def downgrade() -> None:
    op.drop_table("eidos_parser_quarantine_records")
    op.execute(
        sa.text("DELETE FROM eidos_migration_checksums WHERE revision = :revision")
        .bindparams(revision=revision)
    )
