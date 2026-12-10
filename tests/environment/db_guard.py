"""Guard destructive database helpers to the EIDOS M1 disposable target."""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from urllib.parse import urlsplit


class UnsafeDatabaseTarget(ValueError):
    """Raised when an operation could touch anything outside the M1 test DB."""


EXPECTED = {
    "EIDOS_COMPOSE_PROJECT": "eidos_m1",
    "EIDOS_DB_NAME": "eidos_m1_test",
    "EIDOS_DB_USER": "eidos_m1_app",
    "EIDOS_DB_ADMIN_USER": "eidos_m1_admin",
    "EIDOS_DB_PORT": "55439",
}

EXPECTED_VOLUME_LABELS = {
    "io.eidos.owner": "EIDOS",
    "io.eidos.project": "eidos_m1",
    "io.eidos.volume": "eidos_m1_pgdata",
    "com.docker.compose.project": "eidos_m1",
    "com.docker.compose.volume": "eidos_m1_pgdata",
}


def read_env_file(path: Path) -> dict[str, str]:
    """Read the deliberately simple KEY=value format used by .env.example."""
    values: dict[str, str] = {}
    for number, raw_line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        key, separator, value = line.partition("=")
        if not separator or not key or key.strip() != key or value.strip() != value:
            raise UnsafeDatabaseTarget(f"Invalid .env syntax at line {number}.")
        if key in values:
            raise UnsafeDatabaseTarget(f"Duplicate .env key at line {number}.")
        values[key] = value
    return values


def validate_database_url(url: str, values: Mapping[str, str]) -> None:
    """Require the exact loopback host, port, database, and app role."""
    try:
        parsed = urlsplit(url)
        port = parsed.port
    except ValueError as exc:
        raise UnsafeDatabaseTarget("EIDOS_DATABASE_URL is malformed.") from exc

    if (
        parsed.scheme not in {"postgresql", "postgresql+psycopg"}
        or parsed.hostname not in {"127.0.0.1", "localhost"}
        or port != int(EXPECTED["EIDOS_DB_PORT"])
        or parsed.path != f"/{EXPECTED['EIDOS_DB_NAME']}"
        or parsed.username != EXPECTED["EIDOS_DB_USER"]
        or parsed.password != values["EIDOS_DB_PASSWORD"]
        or parsed.query
        or parsed.fragment
    ):
        raise UnsafeDatabaseTarget(
            "EIDOS_DATABASE_URL must target only the configured loopback M1 test database."
        )


def validate_config(values: Mapping[str, str]) -> None:
    """Reject alternate projects, DBs, users, ports, and missing credentials."""
    for key, expected in EXPECTED.items():
        if values.get(key) != expected:
            raise UnsafeDatabaseTarget(f"{key} must be {expected!r} for guarded M1 operations.")

    app_password = values.get("EIDOS_DB_PASSWORD", "")
    admin_password = values.get("EIDOS_DB_ADMIN_PASSWORD", "")
    if not app_password or not admin_password or app_password == admin_password:
        raise UnsafeDatabaseTarget("Both local passwords must be set and distinct.")

    if values.get("EIDOS_DB_ADMIN_USER") == values.get("EIDOS_DB_USER"):
        raise UnsafeDatabaseTarget("The disposable app role must differ from its bootstrap admin role.")

    validate_database_url(values.get("EIDOS_DATABASE_URL", ""), values)


def is_local_docker_endpoint(endpoint: str) -> bool:
    """Allow only local Docker sockets; reject SSH and TCP contexts."""
    return endpoint.startswith(("unix://", "npipe://"))


def validate_volume_labels(labels: Mapping[str, str]) -> None:
    """Require both EIDOS ownership and exact Compose project/volume labels."""
    if any(labels.get(key) != expected for key, expected in EXPECTED_VOLUME_LABELS.items()):
        raise UnsafeDatabaseTarget(
            "Existing eidos_m1_pgdata volume lacks the exact EIDOS M1 ownership labels."
        )
