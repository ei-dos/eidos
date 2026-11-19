"""Apply versioned SQL migrations to a PostgreSQL database."""

from __future__ import annotations

import argparse
import hashlib
import os
from pathlib import Path

import psycopg

MIGRATION_DIRECTORY = Path(__file__).with_name("migrations")
LOCK_ID = 5_851_005_211


class MigrationError(RuntimeError):
    """Raised when a migration is missing, changed, or cannot be applied."""


def apply_migrations(database_url: str) -> list[str]:
    """Apply unapplied migrations and return their versions in apply order."""
    migration_files = sorted(MIGRATION_DIRECTORY.glob("[0-9][0-9][0-9]_*.sql"))
    if not migration_files:
        raise MigrationError("NO_MIGRATIONS_FOUND")

    applied_now: list[str] = []
    with psycopg.connect(database_url) as connection:
        with connection.transaction():
            connection.execute("SELECT pg_advisory_xact_lock(%s)", (LOCK_ID,))
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS eidos_schema_migrations (
                    version text PRIMARY KEY,
                    checksum text NOT NULL,
                    applied_at timestamptz NOT NULL DEFAULT now()
                )
                """
            )

        for migration_path in migration_files:
            version = migration_path.name.split("_", maxsplit=1)[0]
            sql = migration_path.read_text(encoding="utf-8")
            checksum = hashlib.sha256(sql.encode("utf-8")).hexdigest()
            with connection.transaction():
                connection.execute("SELECT pg_advisory_xact_lock(%s)", (LOCK_ID,))
                row = connection.execute(
                    "SELECT checksum FROM eidos_schema_migrations WHERE version = %s",
                    (version,),
                ).fetchone()
                if row is not None:
                    if row[0] != checksum:
                        raise MigrationError("APPLIED_MIGRATION_CHECKSUM_MISMATCH")
                    continue
                connection.execute(sql, prepare=False)
                connection.execute(
                    "INSERT INTO eidos_schema_migrations (version, checksum) VALUES (%s, %s)",
                    (version, checksum),
                )
                applied_now.append(version)
    return applied_now


def main() -> None:
    parser = argparse.ArgumentParser(description="Apply EIDOS PostgreSQL storage migrations")
    parser.add_argument("--database-url", default=os.environ.get("DATABASE_URL"))
    arguments = parser.parse_args()
    if not arguments.database_url:
        parser.error("provide --database-url or set DATABASE_URL")
    applied = apply_migrations(arguments.database_url)
    print("Applied migrations: " + (", ".join(applied) if applied else "none"))


if __name__ == "__main__":
    main()
