"""Single fail-closed target resolver for E103 disposable PostgreSQL tests."""
from __future__ import annotations

import os
from pathlib import Path
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parents[2]


def guard_e103_database_url(url: str) -> str:
    try:
        parsed = urlsplit(url)
        approved = (
            parsed.scheme in {"postgresql", "postgresql+psycopg"}
            and parsed.hostname in {"127.0.0.1", "localhost"}
            and parsed.port == 55442
            and parsed.path == "/eidos_m7_e103_test"
            and parsed.username == "eidos_m7_e103_app"
            and bool(parsed.password)
            and not parsed.query
            and not parsed.fragment
        )
    except ValueError:
        approved = False
    if not approved:
        raise RuntimeError("effective E103 test URL is outside its fixed local target")
    return url.replace("postgresql://", "postgresql+psycopg://", 1)


def effective_e103_database_url() -> str:
    override = os.environ.get("EIDOS_DATABASE_URL") or os.environ.get("DATABASE_URL")
    if override:
        return guard_e103_database_url(override)
    env_path = next(
        (base / ".runtime/eidos-103-synthetic-pg/.env"
         for base in (ROOT, *ROOT.parents)
         if (base / ".runtime/eidos-103-synthetic-pg/.env").is_file()),
        None,
    )
    if env_path is None:
        raise RuntimeError("E103 disposable database config is unavailable")
    values = {}
    for line in env_path.read_text(encoding="utf-8").splitlines():
        if line and not line.lstrip().startswith("#"):
            key, separator, value = line.partition("=")
            if separator:
                values[key.strip()] = value.strip()
    if (
        values.get("EIDOS_DB_NAME") != "eidos_m7_e103_test"
        or values.get("EIDOS_DB_USER") != "eidos_m7_e103_app"
        or values.get("EIDOS_DB_PORT") != "55442"
    ):
        raise RuntimeError("E103 disposable database identity did not match its fixed local target")
    return guard_e103_database_url(values.get("EIDOS_DATABASE_URL", ""))
