"""Record the span-to-index transform independently of embedding version."""

from __future__ import annotations

import json
from pathlib import Path

from alembic import op
import sqlalchemy as sa


revision = "0012_span_transform_version"
down_revision = "0011_native_span_rights"
branch_labels = None
depends_on = None

SPAN_TRANSFORM_VERSION = "whole-validated-span-v1"


def upgrade() -> None:
    op.add_column(
        "eidos_native_span_index",
        sa.Column(
            "span_transform_version", sa.Text(), nullable=False,
            server_default=SPAN_TRANSFORM_VERSION,
        ),
    )
    op.drop_constraint(
        "uq_eidos_native_span_index_identity", "eidos_native_span_index", type_="unique",
    )
    op.create_unique_constraint(
        "uq_eidos_native_span_index_identity",
        "eidos_native_span_index",
        [
            "tenant_id", "request_id", "item_order", "evidence_id", "embedding_version",
            "span_transform_version", "rights_manifest_sha256", "selection_generation",
        ],
    )
    op.create_check_constraint(
        "ck_eidos_native_span_index_transform_version", "eidos_native_span_index",
        "span_transform_version <> ''",
    )
    manifest = json.loads((Path(__file__).resolve().parents[1] / "checksums.json").read_text(encoding="utf-8"))
    op.execute(sa.text(
        "INSERT INTO eidos_migration_checksums (revision, sha256) VALUES (:revision, :sha256)"
    ).bindparams(revision=revision, sha256=manifest[Path(__file__).name]))


def downgrade() -> None:
    op.drop_constraint(
        "ck_eidos_native_span_index_transform_version", "eidos_native_span_index", type_="check",
    )
    op.drop_constraint(
        "uq_eidos_native_span_index_identity", "eidos_native_span_index", type_="unique",
    )
    op.create_unique_constraint(
        "uq_eidos_native_span_index_identity",
        "eidos_native_span_index",
        [
            "tenant_id", "request_id", "item_order", "evidence_id", "embedding_version",
            "rights_manifest_sha256", "selection_generation",
        ],
    )
    op.drop_column("eidos_native_span_index", "span_transform_version")
    op.execute(sa.text(
        "DELETE FROM eidos_migration_checksums WHERE revision=:revision"
    ).bindparams(revision=revision))
