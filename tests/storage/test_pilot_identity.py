from __future__ import annotations

import hashlib
import json
import sys
import time
from pathlib import Path
from uuid import uuid4

import pytest
from sqlalchemy import create_engine, text

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests" / "environment"))
from db_guard import read_env_file  # noqa: E402
from v08_pilot import validate_values  # noqa: E402


@pytest.fixture(scope="session")
def engine():
    values = read_env_file(ROOT / "tests" / "environment" / ".env.v08.example")
    validate_values(values)
    created = create_engine(values["EIDOS_V08_DATABASE_URL"], pool_pre_ping=True)
    with created.connect() as connection:
        database, role, vector_version = connection.execute(text(
            "SELECT current_database(), current_user, "
            "(SELECT extversion FROM pg_extension WHERE extname='vector')"
        )).one()
    assert (database, role, vector_version) == ("eidos_v08_synthetic_test", "eidos_v08_synthetic_app", "0.8.7")
    yield created
    created.dispose()


def test_pilot_sessions_are_tenant_profile_bound_and_revoke_or_expire(engine) -> None:
    from eidos.storage.pilot_identity import (
        APPROVED_PILOT_PROFILE_ID,
        PILOT_ADMIN_TENANT_ID,
        PilotIdentityConflict,
        PilotIdentityError,
        PilotIdentityStore,
    )

    store = PilotIdentityStore(engine)
    migration_path = ROOT / "migrations" / "versions" / "0015_pilot_identity.py"
    migration_sha = hashlib.sha256(migration_path.read_bytes()).hexdigest()
    checksum_manifest = json.loads((ROOT / "migrations" / "checksums.json").read_text(encoding="utf-8"))
    assert checksum_manifest[migration_path.name] == migration_sha
    with engine.connect() as connection:
        assert connection.execute(text(
            "SELECT sha256 FROM eidos_migration_checksums WHERE revision='0015_pilot_identity'"
        )).scalar_one() == migration_sha
    suffix = uuid4().hex
    tenant_a, tenant_b = f"pilot-a-{suffix}", f"pilot-b-{suffix}"
    user_a, user_b = f"user-a-{suffix}", f"user-b-{suffix}"
    profile = APPROVED_PILOT_PROFILE_ID
    password_a, password_b = f"synthetic-password-a-{suffix}", f"synthetic-password-b-{suffix}"
    admin_token = token_a = token_b = token_expiring = None

    try:
        store.bootstrap_developer_admin(
            tenant_id=PILOT_ADMIN_TENANT_ID, user_id=f"admin-{suffix}", profile_id=profile,
            password=f"synthetic-admin-{suffix}",
        )
        admin_token = store.authenticate(
            user_id=f"admin-{suffix}", password=f"synthetic-admin-{suffix}",
        )
        assert admin_token
        assert store.resolve_session(
            admin_token,
        ).role == "developer_admin"
        with pytest.raises(PilotIdentityConflict, match="bootstrap is already closed"):
            store.bootstrap_developer_admin(
                tenant_id=PILOT_ADMIN_TENANT_ID, user_id=f"second-admin-{suffix}",
                profile_id=profile, password=f"synthetic-second-admin-{suffix}",
            )
        store.issue_user(
            issuer_token=admin_token, issuer_tenant_id=PILOT_ADMIN_TENANT_ID,
            user_id=user_a, tenant_id=tenant_a, profile_id=profile, password=password_a,
        )
        second_user_a = f"user-a-second-{suffix}"
        with pytest.raises(PilotIdentityConflict, match="already has an account"):
            store.issue_user(
                issuer_token=admin_token, issuer_tenant_id=PILOT_ADMIN_TENANT_ID,
                user_id=second_user_a, tenant_id=tenant_a, profile_id=profile,
                password=f"synthetic-second-user-a-{suffix}",
            )
        with engine.begin() as connection:
            assert connection.execute(text(
                "SELECT 1 FROM eidos_pilot_login_index WHERE user_id=:user"
            ), {"user": second_user_a}).first() is None
        store.issue_user(
            issuer_token=admin_token, issuer_tenant_id=PILOT_ADMIN_TENANT_ID,
            user_id=user_b, tenant_id=tenant_b, profile_id=profile, password=password_b,
        )
        token_a = store.authenticate(user_id=user_a, password=password_a)
        token_b = store.authenticate(user_id=user_b, password=password_b)
        assert token_a and token_b
        assert store.authenticate(user_id=user_a, password=password_b) is None

        with pytest.raises(PilotIdentityConflict, match="already assigned"):
            store.issue_user(
                issuer_token=admin_token, issuer_tenant_id=PILOT_ADMIN_TENANT_ID,
                user_id=user_a, tenant_id=tenant_b, profile_id=profile,
                password=f"synthetic-collision-{suffix}",
            )
        with pytest.raises(PilotIdentityError, match="approved local pilot profile"):
            store.issue_user(
                issuer_token=admin_token, issuer_tenant_id=PILOT_ADMIN_TENANT_ID,
                user_id=f"admin-tenant-user-{suffix}", tenant_id=PILOT_ADMIN_TENANT_ID,
                profile_id=profile, password=f"synthetic-admin-tenant-user-{suffix}",
            )
        assert store.authenticate(
            user_id=user_a, password=f"wrong-synthetic-password-{suffix}",
        ) is None

        with pytest.raises(PilotIdentityError, match="developer Admin"):
            store.issue_user(
                issuer_token=token_a, issuer_tenant_id=PILOT_ADMIN_TENANT_ID,
                user_id=f"unauthorized-{suffix}", tenant_id=tenant_b,
                profile_id=profile, password=f"synthetic-unauthorized-{suffix}",
            )
        own_a = store.resolve_session(token_a)
        own_b = store.resolve_session(token_b)
        assert own_a is not None and own_a.user_id == user_a
        assert own_b is not None and own_b.user_id == user_b
        assert own_a.tenant_id == tenant_a and own_b.tenant_id == tenant_b
        assert store.resolve_session(token_a, tenant_id=tenant_b, profile_id=profile) is None
        assert store.resolve_session(token_a, tenant_id=tenant_a, profile_id="unapproved-profile") is None
        assert store.resolve_session(token_a, tenant_id=PILOT_ADMIN_TENANT_ID, profile_id=profile) is None
        with engine.begin() as connection:
            connection.execute(text("SELECT set_config('eidos.tenant_id',:tenant,true)"), {"tenant": tenant_a})
            assert connection.execute(text(
                "SELECT 1 FROM eidos_pilot_users WHERE tenant_id=:tenant AND user_id=:user"
            ), {"tenant": tenant_b, "user": user_b}).first() is None
            assert connection.execute(text(
                "SELECT 1 FROM eidos_pilot_login_index WHERE tenant_id=:tenant"
            ), {"tenant": PILOT_ADMIN_TENANT_ID}).first() is None
            connection.execute(text("SELECT set_config('eidos.tenant_id',:tenant,true)"),
                               {"tenant": PILOT_ADMIN_TENANT_ID})
            assert connection.execute(text(
                "SELECT role FROM eidos_pilot_users WHERE tenant_id=:tenant"
            ), {"tenant": PILOT_ADMIN_TENANT_ID}).scalars().all() == ["developer_admin"]

        assert store.revoke_session(token_a)
        assert store.resolve_session(token_a) is None

        token_expiring = store.authenticate(
            user_id=user_b, password=password_b, lifetime_seconds=0.02,
        )
        assert token_expiring
        time.sleep(0.06)
        assert store.resolve_session(token_expiring) is None

        token_hash = hashlib.sha256(token_b.encode("utf-8")).hexdigest()
        with engine.begin() as connection:
            connection.execute(text("SELECT set_config('eidos.tenant_id',:tenant,true)"), {"tenant": tenant_b})
            stored_hash = connection.execute(text(
                "SELECT password_hash FROM eidos_pilot_users "
                "WHERE tenant_id=:tenant AND user_id=:user"
            ), {"tenant": tenant_b, "user": user_b}).scalar_one()
            stored_token = connection.execute(text(
                "SELECT token_sha256 FROM eidos_pilot_sessions "
                "WHERE tenant_id=:tenant AND token_sha256=:token"
            ), {"tenant": tenant_b, "token": token_hash}).scalar_one()
        assert stored_hash.startswith("scrypt$") and stored_hash != password_b
        assert stored_token == token_hash
    finally:
        for tenant in (tenant_a, tenant_b, PILOT_ADMIN_TENANT_ID):
            with engine.begin() as connection:
                connection.execute(text("SELECT set_config('eidos.tenant_id',:tenant,true)"), {"tenant": tenant})
                connection.execute(text(
                    "DELETE FROM eidos_pilot_sessions WHERE tenant_id=:tenant"
                ), {"tenant": tenant})
                connection.execute(text(
                    "DELETE FROM eidos_pilot_users WHERE tenant_id=:tenant"
                ), {"tenant": tenant})
