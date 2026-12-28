"""Persist synthetic pilot accounts and revocable, tenant-bound sessions."""

from __future__ import annotations

import json
from pathlib import Path

from alembic import op
import sqlalchemy as sa


revision = "0015_pilot_identity"
down_revision = "0014_membership_match_provenance"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "eidos_pilot_users",
        sa.Column("tenant_id", sa.Text(), nullable=False),
        sa.Column("user_id", sa.Text(), nullable=False),
        sa.Column("profile_id", sa.Text(), nullable=False),
        sa.Column("role", sa.Text(), nullable=False),
        sa.Column("password_hash", sa.Text(), nullable=False),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("clock_timestamp()")),
        sa.PrimaryKeyConstraint("tenant_id", "user_id", name="pk_eidos_pilot_users"),
        sa.UniqueConstraint("tenant_id", name="uq_eidos_pilot_users_tenant_id"),
        sa.UniqueConstraint("user_id", name="uq_eidos_pilot_users_user_id"),
        sa.UniqueConstraint("tenant_id", "user_id", "profile_id", name="uq_eidos_pilot_users_profile"),
        sa.CheckConstraint("tenant_id <> ''", name="ck_eidos_pilot_users_tenant_nonempty"),
        sa.CheckConstraint("user_id <> ''", name="ck_eidos_pilot_users_user_nonempty"),
        sa.CheckConstraint("profile_id <> ''", name="ck_eidos_pilot_users_profile_nonempty"),
        sa.CheckConstraint(
            "(role = 'developer_admin' AND tenant_id = 'eidos-v08-admin') OR "
            "(role = 'user' AND tenant_id <> 'eidos-v08-admin')",
            name="ck_eidos_pilot_users_role_tenant",
        ),
        sa.CheckConstraint("password_hash LIKE 'scrypt$%'", name="ck_eidos_pilot_users_password_hash"),
    )
    op.create_table(
        "eidos_pilot_login_index",
        sa.Column("user_id", sa.Text(), nullable=False),
        sa.Column("tenant_id", sa.Text(), nullable=False),
        sa.Column("profile_id", sa.Text(), nullable=False),
        sa.PrimaryKeyConstraint("user_id", name="pk_eidos_pilot_login_index"),
        sa.ForeignKeyConstraint(
            ["tenant_id", "user_id", "profile_id"],
            ["eidos_pilot_users.tenant_id", "eidos_pilot_users.user_id", "eidos_pilot_users.profile_id"],
            name="fk_eidos_pilot_login_index_user", ondelete="CASCADE",
        ),
        sa.CheckConstraint("tenant_id <> 'eidos-v08-admin'", name="ck_eidos_pilot_login_not_admin_tenant"),
    )
    op.create_table(
        "eidos_pilot_sessions",
        sa.Column("session_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("tenant_id", sa.Text(), nullable=False),
        sa.Column("user_id", sa.Text(), nullable=False),
        sa.Column("profile_id", sa.Text(), nullable=False),
        sa.Column("token_sha256", sa.String(64), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("clock_timestamp()")),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("revoked_at", sa.DateTime(timezone=True)),
        sa.PrimaryKeyConstraint("session_id", name="pk_eidos_pilot_sessions"),
        sa.UniqueConstraint("token_sha256", name="uq_eidos_pilot_sessions_token_sha256"),
        sa.ForeignKeyConstraint(
            ["tenant_id", "user_id", "profile_id"],
            ["eidos_pilot_users.tenant_id", "eidos_pilot_users.user_id", "eidos_pilot_users.profile_id"],
            name="fk_eidos_pilot_sessions_user", ondelete="CASCADE",
        ),
        sa.CheckConstraint("tenant_id <> ''", name="ck_eidos_pilot_sessions_tenant_nonempty"),
        sa.CheckConstraint("user_id <> ''", name="ck_eidos_pilot_sessions_user_nonempty"),
        sa.CheckConstraint("profile_id <> ''", name="ck_eidos_pilot_sessions_profile_nonempty"),
        sa.CheckConstraint("token_sha256 ~ '^[0-9a-f]{64}$'", name="ck_eidos_pilot_sessions_token_sha256"),
        sa.CheckConstraint("expires_at > created_at", name="ck_eidos_pilot_sessions_expiry"),
    )
    op.create_index(
        "ix_eidos_pilot_sessions_active_user",
        "eidos_pilot_sessions",
        ["tenant_id", "user_id", "profile_id", "expires_at"],
        postgresql_where=sa.text("revoked_at IS NULL"),
    )
    op.create_table(
        "eidos_pilot_session_routes",
        sa.Column("token_sha256", sa.String(64), nullable=False),
        sa.Column("tenant_id", sa.Text(), nullable=False),
        sa.Column("profile_id", sa.Text(), nullable=False),
        sa.PrimaryKeyConstraint("token_sha256", name="pk_eidos_pilot_session_routes"),
        sa.CheckConstraint("token_sha256 ~ '^[0-9a-f]{64}$'", name="ck_eidos_pilot_session_routes_token_sha256"),
    )
    for table in ("eidos_pilot_users", "eidos_pilot_sessions"):
        op.execute(sa.text(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY"))
        op.execute(sa.text(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY"))
        op.execute(sa.text(
            f"CREATE POLICY {table}_tenant_policy ON {table} "
            "USING (tenant_id = current_setting('eidos.tenant_id', true)) "
            "WITH CHECK (tenant_id = current_setting('eidos.tenant_id', true))"
        ))

    manifest = json.loads(
        (Path(__file__).resolve().parents[1] / "checksums.json").read_text(encoding="utf-8")
    )
    op.execute(sa.text(
        "INSERT INTO eidos_migration_checksums (revision, sha256) VALUES (:revision, :sha256)"
    ).bindparams(revision=revision, sha256=manifest[Path(__file__).name]))


def downgrade() -> None:
    op.drop_table("eidos_pilot_session_routes")
    op.drop_index("ix_eidos_pilot_sessions_active_user", table_name="eidos_pilot_sessions")
    op.drop_table("eidos_pilot_sessions")
    op.drop_table("eidos_pilot_login_index")
    op.drop_table("eidos_pilot_users")
    op.execute(sa.text(
        "DELETE FROM eidos_migration_checksums WHERE revision=:revision"
    ).bindparams(revision=revision))
