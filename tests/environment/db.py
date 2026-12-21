"""Operate only the guarded EIDOS M1 Compose database."""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path

import psycopg

from db_guard import (
    UnsafeDatabaseTarget,
    is_local_docker_endpoint,
    read_env_file,
    validate_config,
    validate_volume_labels,
)


ROOT = Path(__file__).resolve().parents[2]


def local_docker_environment(values: dict[str, str]) -> dict[str, str]:
    """Ignore Compose/Docker overrides and require a local Docker context."""
    env = os.environ.copy()
    for key in (
        "COMPOSE_FILE",
        "COMPOSE_PROJECT_NAME",
        "COMPOSE_PROFILES",
        "COMPOSE_ENV_FILES",
        "DOCKER_CONTEXT",
        "DOCKER_HOST",
    ):
        env.pop(key, None)
    env.update(values)
    env["COMPOSE_PROJECT_NAME"] = "eidos_m1"
    env["DATABASE_URL"] = values["EIDOS_DATABASE_URL"]

    context = subprocess.run(
        ["docker", "context", "show"],
        cwd=ROOT,
        env=env,
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()
    inspected = subprocess.run(
        ["docker", "context", "inspect", context],
        cwd=ROOT,
        env=env,
        check=True,
        capture_output=True,
        text=True,
    ).stdout
    endpoint = json.loads(inspected)[0]["Endpoints"]["docker"]["Host"]
    if not is_local_docker_endpoint(endpoint):
        raise RuntimeError("The active Docker context is not local; EIDOS DB actions are refused.")
    return env


def require_owned_volume(env: dict[str, str]) -> None:
    """Refuse to reuse or remove a pre-existing unowned named volume."""
    inspected = subprocess.run(
        [
            "docker",
            "volume",
            "inspect",
            "--format",
            "{{json .Labels}}",
            "eidos_m1_pgdata",
        ],
        cwd=ROOT,
        env=env,
        check=False,
        capture_output=True,
        text=True,
    )
    if inspected.returncode:
        output = f"{inspected.stdout}\n{inspected.stderr}".lower()
        if "no such volume" in output:
            return
        raise RuntimeError("Could not inspect the exact EIDOS M1 volume; refusing Docker action.")
    try:
        labels = json.loads(inspected.stdout)
    except json.JSONDecodeError as exc:
        raise RuntimeError("Could not read EIDOS M1 volume labels; refusing Docker action.") from exc
    if not isinstance(labels, dict):
        labels = {}
    validate_volume_labels(labels)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("up", "migrate", "verify", "stop", "reset"))
    args = parser.parse_args()

    env_path = ROOT / ".env"
    if not env_path.is_file():
        parser.error("Missing .env. Copy .env.example to .env first.")

    try:
        values = read_env_file(env_path)
        validate_config(values)
    except (OSError, ValueError) as exc:
        parser.error(str(exc))

    try:
        env = local_docker_environment(values)
        require_owned_volume(env)
    except (OSError, subprocess.CalledProcessError, KeyError, IndexError, json.JSONDecodeError):
        parser.error(
            "Could not verify the local Docker context or volume ownership; DB actions are refused."
        )
    except UnsafeDatabaseTarget as exc:
        parser.error(str(exc))
    except RuntimeError as exc:
        parser.error(str(exc))

    compose = [
        "docker",
        "compose",
        "--project-name",
        "eidos_m1",
        "--file",
        str(ROOT / "compose.yaml"),
        "--env-file",
        str(env_path),
    ]
    if args.action == "up":
        command = [*compose, "up", "--detach", "--wait", "db"]
    elif args.action == "migrate":
        config = ROOT / "migrations" / "alembic.ini"
        if not config.is_file():
            print(
                "Migrations are not present yet; EIDOS-4 must add migrations/alembic.ini first.",
                file=sys.stderr,
            )
            return 2
        command = [sys.executable, "-m", "alembic", "-c", str(config), "upgrade", "head"]
    elif args.action == "verify":
        status = subprocess.run(
            [*compose, "ps", "--status", "running", "--services"],
            cwd=ROOT,
            check=False,
            capture_output=True,
            text=True,
            env=env,
        )
        if status.returncode or "db" not in status.stdout.splitlines():
            print("The guarded M1 database container is not running.", file=sys.stderr)
            return status.returncode or 1
        with psycopg.connect(values["EIDOS_DATABASE_URL"]) as connection:
            with connection.transaction():
                connection.execute(
                    "CREATE TABLE public.eidos_environment_probe (id integer PRIMARY KEY)"
                )
                connection.execute("DROP TABLE public.eidos_environment_probe")
            row = connection.execute(
                "SELECT current_database(), current_user, current_setting('server_version'), "
                "(SELECT rolsuper FROM pg_roles WHERE rolname = current_user), "
                "(SELECT pg_get_userbyid(datdba) FROM pg_database WHERE datname = current_database()), "
                "(SELECT extversion FROM pg_extension WHERE extname='vector')"
            ).fetchone()
        if (
            row is None
            or row[0] != values["EIDOS_DB_NAME"]
            or row[1] != values["EIDOS_DB_USER"]
            or row[3]
            or row[4] != values["EIDOS_DB_USER"]
            or row[5] is None
        ):
            print("The isolated database role or ownership check failed.", file=sys.stderr)
            return 1
        print("|".join(str(value) for value in row))
        return 0
    elif args.action == "stop":
        command = [*compose, "down", "--remove-orphans"]
    else:
        command = [*compose, "down", "--volumes", "--remove-orphans"]

    if args.action == "migrate":
        print("Running Alembic with the validated EIDOS M1 database URL.", flush=True)
        return subprocess.run(command, cwd=ROOT, env=env, check=False).returncode

    if args.action == "up":
        initialized = subprocess.run(command, cwd=ROOT, env=env, check=False)
        if initialized.returncode:
            return initialized.returncode
        extension = [
            *compose, "exec", "--no-TTY", "db", "psql",
            "--username", values["EIDOS_DB_ADMIN_USER"],
            "--dbname", values["EIDOS_DB_NAME"],
            "--set", "ON_ERROR_STOP=1", "--command", "CREATE EXTENSION IF NOT EXISTS vector",
        ]
        return subprocess.run(extension, cwd=ROOT, env=env, check=False).returncode

    print(f"Running guarded action: {args.action}", flush=True)
    return subprocess.run(command, cwd=ROOT, env=env, check=False).returncode


if __name__ == "__main__":
    sys.exit(main())
