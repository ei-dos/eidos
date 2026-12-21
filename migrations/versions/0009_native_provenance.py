"""Separate stable conversation identity from request file provenance."""

from __future__ import annotations

import json
from pathlib import Path

from alembic import op
import sqlalchemy as sa


revision = "0009_native_provenance"
down_revision = "0008_batch_artifact_lineage"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("eidos_imports", sa.Column("identity_sha256", sa.Text(), nullable=True))
    op.add_column("eidos_import_request_items", sa.Column("identity_sha256", sa.Text(), nullable=True))
    op.add_column("eidos_import_request_items", sa.Column("source_locator", sa.Text(), nullable=True))
    op.add_column("eidos_import_request_items", sa.Column("native_disposition", sa.Text(), nullable=True))
    op.execute("UPDATE eidos_imports SET identity_sha256=source_sha256 WHERE identity_sha256 IS NULL")
    op.execute(
        "UPDATE eidos_import_request_items SET identity_sha256=source_sha256 WHERE identity_sha256 IS NULL"
    )
    op.alter_column("eidos_imports", "identity_sha256", nullable=False)
    op.alter_column("eidos_import_request_items", "identity_sha256", nullable=False)
    op.create_check_constraint(
        "ck_eidos_imports_identity_sha256", "eidos_imports",
        "identity_sha256 ~ '^[0-9a-f]{64}$'",
    )
    op.create_check_constraint(
        "ck_eidos_request_item_identity_sha256", "eidos_import_request_items",
        "identity_sha256 ~ '^[0-9a-f]{64}$'",
    )
    op.create_check_constraint(
        "ck_eidos_request_item_source_locator", "eidos_import_request_items",
        "source_locator IS NULL OR source_locator <> ''",
    )
    op.create_check_constraint(
        "ck_eidos_request_item_native_disposition", "eidos_import_request_items",
        "native_disposition IS NULL OR native_disposition IN ('accepted','duplicate','abstained')",
    )
    manifest = json.loads((Path(__file__).resolve().parents[1] / "checksums.json").read_text(encoding="utf-8"))
    checksum = manifest[Path(__file__).name]
    op.execute(sa.text(
        "INSERT INTO eidos_migration_checksums (revision, sha256) VALUES (:revision, :sha256)"
    ).bindparams(revision=revision, sha256=checksum))


def downgrade() -> None:
    op.drop_constraint("ck_eidos_request_item_source_locator", "eidos_import_request_items", type_="check")
    op.drop_constraint("ck_eidos_request_item_native_disposition", "eidos_import_request_items", type_="check")
    op.drop_constraint("ck_eidos_request_item_identity_sha256", "eidos_import_request_items", type_="check")
    op.drop_constraint("ck_eidos_imports_identity_sha256", "eidos_imports", type_="check")
    op.drop_column("eidos_import_request_items", "source_locator")
    op.drop_column("eidos_import_request_items", "native_disposition")
    op.drop_column("eidos_import_request_items", "identity_sha256")
    op.drop_column("eidos_imports", "identity_sha256")
    op.execute(sa.text(
        "DELETE FROM eidos_migration_checksums WHERE revision=:revision"
    ).bindparams(revision=revision))
