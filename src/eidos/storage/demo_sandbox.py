"""Reset a dedicated local PostgreSQL database used only for synthetic demos."""

from __future__ import annotations

from urllib.parse import parse_qs, urlparse

import psycopg
from psycopg import sql

from eidos.storage.migrations import apply_migrations


def validate_demo_database_url(database_url: str) -> None:
    if not isinstance(database_url, str) or not database_url:
        raise ValueError("DEMO_DATABASE_URL_REQUIRED")
    parsed = urlparse(database_url)
    if parsed.scheme not in {"postgres", "postgresql"}:
        raise ValueError("DEMO_DATABASE_MUST_BE_POSTGRESQL")
    database_name = parsed.path.lstrip("/")
    if not database_name.startswith("eidos_demo_"):
        raise ValueError("DEMO_DATABASE_NAME_NOT_ALLOWED")
    query = parse_qs(parsed.query)
    if "service" in query or "servicefile" in query:
        raise ValueError("DEMO_DATABASE_SERVICE_NOT_ALLOWED")
    if "dbname" in query and any(name != database_name for name in query["dbname"]):
        raise ValueError("DEMO_DATABASE_NAME_NOT_ALLOWED")
    hosts = query.get("host", []) or ([parsed.hostname] if parsed.hostname else [])
    if any(host not in {"localhost", "127.0.0.1", "::1"} and not host.startswith("/") for host in hosts):
        raise ValueError("DEMO_DATABASE_HOST_NOT_LOCAL")
    host_addresses = query.get("hostaddr", [])
    if any(address not in {"127.0.0.1", "::1"} for address in host_addresses):
        raise ValueError("DEMO_DATABASE_HOST_NOT_LOCAL")


def reset_demo_database(database_url: str) -> dict[str, object]:
    """Clear a dedicated local demo database and apply the current migrations."""
    validate_demo_database_url(database_url)
    apply_migrations(database_url)
    with psycopg.connect(database_url) as connection:
        with connection.transaction():
            connection.execute("SELECT pg_advisory_xact_lock(5851005212)")
            names = connection.execute(
                """SELECT tablename FROM pg_tables
                   WHERE schemaname = 'public' AND tablename <> 'eidos_schema_migrations'
                   ORDER BY tablename"""
            ).fetchall()
            if names:
                identifiers = sql.SQL(", ").join(
                    sql.Identifier("public", row[0]) for row in names
                )
                connection.execute(sql.SQL("TRUNCATE TABLE {} RESTART IDENTITY CASCADE").format(identifiers))
            versions = [row[0] for row in connection.execute(
                "SELECT version FROM eidos_schema_migrations ORDER BY version"
            ).fetchall()]
    return {"state": "reset", "applied_versions": versions}
