from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path

from alembic import context
from sqlalchemy import engine_from_config, pool


config = context.config
root = Path(config.config_file_name).resolve().parent


def verify_migration_checksums() -> None:
    manifest_path = root / "checksums.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    for filename, expected in manifest.items():
        path = root / "versions" / filename
        actual = hashlib.sha256(path.read_bytes()).hexdigest()
        if actual != expected:
            raise RuntimeError(f"Migration checksum mismatch: {filename}")


def run_migrations_offline() -> None:
    verify_migration_checksums()
    context.configure(
        url=os.environ.get("DATABASE_URL", config.get_main_option("sqlalchemy.url")),
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
        compare_type=True,
    )
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    verify_migration_checksums()
    section = config.get_section(config.config_ini_section) or {}
    section["sqlalchemy.url"] = os.environ.get("DATABASE_URL", section["sqlalchemy.url"])
    connectable = engine_from_config(section, prefix="sqlalchemy.", poolclass=pool.NullPool)
    with connectable.connect() as connection:
        context.configure(connection=connection, compare_type=True)
        with context.begin_transaction():
            context.run_migrations()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
