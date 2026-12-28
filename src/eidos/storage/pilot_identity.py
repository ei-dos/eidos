"""Tenant- and profile-bound account storage for the local synthetic pilot."""

from __future__ import annotations

import base64
import hashlib
import hmac
import secrets
from dataclasses import dataclass
from uuid import UUID, uuid4

from sqlalchemy import text
from sqlalchemy.engine import Engine


_SCRYPT_N = 1 << 14
_SCRYPT_R = 8
_SCRYPT_P = 1
_MAX_SESSION_SECONDS = 86_400
PILOT_ADMIN_TENANT_ID = "eidos-v08-admin"
APPROVED_PILOT_PROFILE_ID = "eidos-v08-local-pilot"


class PilotIdentityError(ValueError):
    """Invalid or unauthorized local pilot identity operation."""


class PilotIdentityConflict(PilotIdentityError):
    """An account or one-time administrator bootstrap already exists."""


@dataclass(frozen=True)
class PilotPrincipal:
    """Authenticated identity fields safe for server-side authorization."""

    session_id: UUID
    tenant_id: str
    user_id: str
    profile_id: str
    role: str


@dataclass(frozen=True)
class PilotUserTarget:
    """Server-resolved scope for an active issued pilot user."""

    tenant_id: str
    user_id: str
    profile_id: str


def _required(value: str, name: str) -> str:
    if not isinstance(value, str) or not value or value != value.strip() or len(value) > 200:
        raise PilotIdentityError(f"{name} must be a non-empty bounded string")
    return value


def _password_hash(password: str) -> str:
    if not isinstance(password, str) or len(password) < 12 or len(password) > 1024:
        raise PilotIdentityError("password must contain 12 to 1024 characters")
    salt = secrets.token_bytes(16)
    digest = hashlib.scrypt(
        password.encode("utf-8"), salt=salt, n=_SCRYPT_N, r=_SCRYPT_R, p=_SCRYPT_P,
        dklen=32, maxmem=64 * 1024 * 1024,
    )
    encode = lambda value: base64.urlsafe_b64encode(value).decode("ascii").rstrip("=")
    return f"scrypt${_SCRYPT_N}${_SCRYPT_R}${_SCRYPT_P}${encode(salt)}${encode(digest)}"


def _password_matches(password: str, stored: str) -> bool:
    try:
        scheme, n, r, p, encoded_salt, encoded_digest = stored.split("$", 5)
        if scheme != "scrypt" or (int(n), int(r), int(p)) != (_SCRYPT_N, _SCRYPT_R, _SCRYPT_P):
            return False
        decode = lambda value: base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))
        salt, expected = decode(encoded_salt), decode(encoded_digest)
        actual = hashlib.scrypt(
            password.encode("utf-8"), salt=salt, n=_SCRYPT_N, r=_SCRYPT_R, p=_SCRYPT_P,
            dklen=len(expected), maxmem=64 * 1024 * 1024,
        )
        return hmac.compare_digest(actual, expected)
    except (AttributeError, TypeError, ValueError, UnicodeError):
        return False


def _tenant(connection, tenant_id: str) -> None:
    connection.execute(
        text("SELECT set_config('eidos.tenant_id',:tenant,true)"), {"tenant": tenant_id}
    )


def _token_hash(token: str) -> str:
    if not isinstance(token, str) or len(token) < 32 or len(token) > 256:
        return "0" * 64
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def _resolve(connection, *, token_hash: str, tenant_id: str, profile_id: str) -> PilotPrincipal | None:
    _tenant(connection, tenant_id)
    row = connection.execute(text(
        "SELECT s.session_id,u.tenant_id,u.user_id,u.profile_id,u.role "
        "FROM eidos_pilot_sessions s JOIN eidos_pilot_users u "
        "USING (tenant_id,user_id,profile_id) "
        "WHERE s.token_sha256=:token AND s.tenant_id=:tenant AND s.profile_id=:profile "
        "AND s.revoked_at IS NULL AND s.expires_at > clock_timestamp() AND u.is_active"
    ), {"token": token_hash, "tenant": tenant_id, "profile": profile_id}).mappings().first()
    if row is None:
        return None
    return PilotPrincipal(
        session_id=row["session_id"], tenant_id=row["tenant_id"], user_id=row["user_id"],
        profile_id=row["profile_id"], role=row["role"],
    )


class PilotIdentityStore:
    """Manage local pilot users without persisting plaintext passwords or tokens."""

    def __init__(self, engine: Engine):
        self.engine = engine

    def bootstrap_developer_admin(
        self, *, tenant_id: str, user_id: str, profile_id: str, password: str,
    ) -> None:
        tenant_id = _required(tenant_id, "tenant_id")
        user_id = _required(user_id, "user_id")
        profile_id = _required(profile_id, "profile_id")
        if tenant_id != PILOT_ADMIN_TENANT_ID or profile_id != APPROVED_PILOT_PROFILE_ID:
            raise PilotIdentityError("developer Admin bootstrap is limited to the approved local pilot profile")
        password_hash = _password_hash(password)
        with self.engine.begin() as connection:
            _tenant(connection, tenant_id)
            connection.execute(text(
                "SELECT pg_advisory_xact_lock(hashtextextended(:key,0))"
            ), {"key": f"pilot-admin:{tenant_id}"})
            existing = connection.execute(text(
                "SELECT 1 FROM eidos_pilot_users WHERE tenant_id=:tenant LIMIT 1"
            ), {"tenant": tenant_id}).first()
            if existing is not None:
                raise PilotIdentityConflict("developer Admin bootstrap is already closed for this tenant")
            connection.execute(text(
                "INSERT INTO eidos_pilot_users "
                "(tenant_id,user_id,profile_id,role,password_hash) "
                "VALUES (:tenant,:user,:profile,'developer_admin',:password_hash)"
            ), {"tenant": tenant_id, "user": user_id, "profile": profile_id,
                "password_hash": password_hash})

    def issue_user(
        self, *, issuer_token: str, issuer_tenant_id: str,
        tenant_id: str, profile_id: str,
        user_id: str, password: str,
    ) -> None:
        issuer_tenant_id = _required(issuer_tenant_id, "issuer_tenant_id")
        tenant_id = _required(tenant_id, "tenant_id")
        profile_id = _required(profile_id, "profile_id")
        user_id = _required(user_id, "user_id")
        if (issuer_tenant_id != PILOT_ADMIN_TENANT_ID
                or profile_id != APPROVED_PILOT_PROFILE_ID
                or tenant_id == PILOT_ADMIN_TENANT_ID):
            raise PilotIdentityError("account issuance is limited to the approved local pilot profile")
        with self.engine.begin() as connection:
            issuer = _resolve(
                connection, token_hash=_token_hash(issuer_token),
                tenant_id=issuer_tenant_id, profile_id=profile_id,
            )
            if issuer is None or issuer.role != "developer_admin":
                raise PilotIdentityError("an active developer Admin session for this profile is required")
            _tenant(connection, tenant_id)
            connection.execute(text(
                "SELECT pg_advisory_xact_lock(hashtextextended(:key,0))"
            ), {"key": f"pilot-user-tenant:{tenant_id}"})
            if connection.execute(text(
                "SELECT 1 FROM eidos_pilot_login_index WHERE user_id=:user"
            ), {"user": user_id}).first() is not None:
                raise PilotIdentityConflict("pilot user ID is already assigned to a tenant")
            if connection.execute(text(
                "SELECT 1 FROM eidos_pilot_users WHERE tenant_id=:tenant LIMIT 1"
            ), {"tenant": tenant_id}).first() is not None:
                raise PilotIdentityConflict("pilot tenant already has an account")
            password_hash = _password_hash(password)
            connection.execute(text(
                "INSERT INTO eidos_pilot_users "
                "(tenant_id,user_id,profile_id,role,password_hash) "
                "VALUES (:tenant,:user,:profile,'user',:password_hash)"
            ), {"tenant": tenant_id, "user": user_id, "profile": profile_id,
                "password_hash": password_hash})
            connection.execute(text(
                "INSERT INTO eidos_pilot_login_index (user_id,tenant_id,profile_id) "
                "VALUES (:user,:tenant,:profile)"
            ), {"user": user_id, "tenant": tenant_id, "profile": profile_id})

    def resolve_issued_user(
        self, user_id: str, *, profile_id: str = APPROVED_PILOT_PROFILE_ID,
    ) -> PilotUserTarget | None:
        """Resolve an active issued user without accepting a caller tenant ID."""
        user_id = _required(user_id, "user_id")
        profile_id = _required(profile_id, "profile_id")
        if profile_id != APPROVED_PILOT_PROFILE_ID:
            return None
        with self.engine.connect() as connection:
            route = connection.execute(text(
                "SELECT tenant_id,profile_id FROM eidos_pilot_login_index WHERE user_id=:user"
            ), {"user": user_id}).mappings().first()
        if route is None or route["profile_id"] != profile_id:
            return None
        tenant_id = route["tenant_id"]
        with self.engine.begin() as connection:
            _tenant(connection, tenant_id)
            row = connection.execute(text(
                "SELECT user_id,profile_id,role,is_active FROM eidos_pilot_users "
                "WHERE tenant_id=:tenant AND user_id=:user AND profile_id=:profile"
            ), {"tenant": tenant_id, "user": user_id, "profile": profile_id}).mappings().first()
        if (row is None or not row["is_active"] or row["role"] != "user"
                or row["profile_id"] != APPROVED_PILOT_PROFILE_ID):
            return None
        return PilotUserTarget(
            tenant_id=tenant_id, user_id=user_id, profile_id=profile_id,
        )

    def authenticate(
        self, *, user_id: str, password: str, lifetime_seconds: float = 3600,
    ) -> str | None:
        user_id = _required(user_id, "user_id")
        if not isinstance(password, str) or not 0 < lifetime_seconds <= _MAX_SESSION_SECONDS:
            raise PilotIdentityError("session lifetime must be positive and at most one day")
        with self.engine.begin() as connection:
            route = connection.execute(text(
                "SELECT tenant_id,profile_id FROM eidos_pilot_login_index WHERE user_id=:user"
            ), {"user": user_id}).mappings().first()
            if route is None:
                tenant_id, profile_id, expected_role = (
                    PILOT_ADMIN_TENANT_ID, APPROVED_PILOT_PROFILE_ID, "developer_admin"
                )
            else:
                tenant_id, profile_id, expected_role = route["tenant_id"], route["profile_id"], "user"
            _tenant(connection, tenant_id)
            row = connection.execute(text(
                "SELECT password_hash,is_active,role FROM eidos_pilot_users "
                "WHERE tenant_id=:tenant AND user_id=:user AND profile_id=:profile"
            ), {"tenant": tenant_id, "user": user_id, "profile": profile_id}).mappings().first()
            if (row is None or row["role"] != expected_role or not row["is_active"]
                    or profile_id != APPROVED_PILOT_PROFILE_ID
                    or not _password_matches(password, row["password_hash"])):
                return None
            token = secrets.token_urlsafe(32)
            token_hash = hashlib.sha256(token.encode("utf-8")).hexdigest()
            connection.execute(text(
                "INSERT INTO eidos_pilot_sessions "
                "(session_id,tenant_id,user_id,profile_id,token_sha256,expires_at) "
                "VALUES (:session,:tenant,:user,:profile,:token,"
                "clock_timestamp()+make_interval(secs=>:lifetime))"
            ), {"session": uuid4(), "tenant": tenant_id, "user": user_id,
                "profile": profile_id, "token": token_hash,
                "lifetime": lifetime_seconds})
            connection.execute(text(
                "INSERT INTO eidos_pilot_session_routes (token_sha256,tenant_id,profile_id) "
                "VALUES (:token,:tenant,:profile)"
            ), {"token": token_hash, "tenant": tenant_id, "profile": profile_id})
            return token

    def resolve_session(
        self, token: str, *, tenant_id: str | None = None, profile_id: str | None = None,
    ) -> PilotPrincipal | None:
        if (tenant_id is None) != (profile_id is None):
            raise PilotIdentityError("tenant and profile fences must be supplied together")
        token_hash = _token_hash(token)
        if tenant_id is None:
            with self.engine.connect() as connection:
                route = connection.execute(text(
                    "SELECT tenant_id,profile_id FROM eidos_pilot_session_routes WHERE token_sha256=:token"
                ), {"token": token_hash}).mappings().first()
            if route is None:
                return None
            tenant_id, profile_id = route["tenant_id"], route["profile_id"]
        tenant_id = _required(tenant_id, "tenant_id")
        profile_id = _required(profile_id, "profile_id")
        if profile_id != APPROVED_PILOT_PROFILE_ID:
            return None
        with self.engine.begin() as connection:
            return _resolve(
                connection, token_hash=token_hash,
                tenant_id=tenant_id, profile_id=profile_id,
            )

    def revoke_session(
        self, token: str, *, tenant_id: str | None = None, profile_id: str | None = None,
    ) -> bool:
        if (tenant_id is None) != (profile_id is None):
            raise PilotIdentityError("tenant and profile fences must be supplied together")
        token_hash = _token_hash(token)
        if tenant_id is None:
            with self.engine.connect() as connection:
                route = connection.execute(text(
                    "SELECT tenant_id,profile_id FROM eidos_pilot_session_routes WHERE token_sha256=:token"
                ), {"token": token_hash}).mappings().first()
            if route is None:
                return False
            tenant_id, profile_id = route["tenant_id"], route["profile_id"]
        tenant_id = _required(tenant_id, "tenant_id")
        profile_id = _required(profile_id, "profile_id")
        if profile_id != APPROVED_PILOT_PROFILE_ID:
            return False
        with self.engine.begin() as connection:
            _tenant(connection, tenant_id)
            result = connection.execute(text(
                "UPDATE eidos_pilot_sessions SET revoked_at=clock_timestamp() "
                "WHERE token_sha256=:token AND tenant_id=:tenant AND profile_id=:profile "
                "AND revoked_at IS NULL"
            ), {"token": token_hash, "tenant": tenant_id, "profile": profile_id})
            return result.rowcount == 1
