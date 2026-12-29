"""Guarded, synthetic-only EIDOS v0.8 local PostgreSQL pilot profile."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import socket
import subprocess
import sys
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from db_guard import is_local_docker_endpoint, read_env_file

ROOT = Path(__file__).resolve().parents[2]
PROJECT = "eidos_v08_synthetic"
SERVICE = "v08-db"
VOLUME = "eidos_v08_synthetic_pgdata"
NETWORK = "eidos_v08_synthetic_default"
IMAGE = "pgvector/pgvector:0.8.7-pg18-bookworm@sha256:38681dc6eaf55308e2a4c6de392d131652dcfac70e1263e35cd9b5ea3fe39782"
DB_NAME = "eidos_v08_synthetic_test"
DB_USER = "eidos_v08_synthetic_app"
DB_ADMIN = "eidos_v08_synthetic_admin"
DB_PORT = "55443"
SOURCE_ID = "eidos-authored-e92-control-v1"
RIGHTS_CONFIG = ROOT / "tests" / "environment" / "v08_source_rights.json"
REQUIRED_OPERATIONS = frozenset(
    {"local_read", "transform", "embed", "index", "query", "rebuild", "delete"}
)


class PilotRefused(ValueError):
    """The v0.8 local target or synthetic rights metadata failed closed."""


def validate_rights_config(config: Mapping[str, Any], source_id: str) -> None:
    if set(config) != {
        "config_version", "dataset_kind", "scope", "actual_source_scope",
        "synthetic_lifecycle", "sources",
    }:
        raise PilotRefused("rights config fields are not the approved set")
    if config.get("config_version") != "eidos-v08-metadata-rights-v1":
        raise PilotRefused("rights config version is unknown")
    if config.get("dataset_kind") != "authored_synthetic_nonpersonal":
        raise PilotRefused("rights config does not identify approved synthetic input")
    if config.get("scope") != "local_tests_only":
        raise PilotRefused("rights scope is not local-only")
    if config.get("actual_source_scope") != {
        "approval": "pending_separate_M5_owner_approval",
        "allowed_source_ids": [],
        "allowed_paths": [],
        "rights_manifest_sha256": None,
        "retention_until": None,
        "deletion_policy": "deny_until_approved",
        "withdrawal_policy": "deny_until_approved",
        "exclusions": ["all_actual_source_bytes"],
    }:
        raise PilotRefused("actual source scope remains closed until separate M5 approval")
    if config.get("synthetic_lifecycle") != {
        "retention": "task_owned_volume_until_exact_reset",
        "deletion": "exact_owned_volume_reset",
        "withdrawal": "deny_when_metadata_invalid_or_withdrawn",
    }:
        raise PilotRefused("synthetic retention or withdrawal policy is invalid")
    sources = config.get("sources")
    if not isinstance(sources, Mapping) or set(sources) != {SOURCE_ID}:
        raise PilotRefused("source allowlist contains an unapproved identity")
    entry = sources.get(source_id) if isinstance(sources, Mapping) else None
    if not isinstance(entry, Mapping):
        raise PilotRefused("source has no approved rights entry")
    if set(entry) != {"source_sha256", "manifest_sha256", "operations"}:
        raise PilotRefused("source rights fields are not the approved set")
    for key in ("source_sha256", "manifest_sha256"):
        if not isinstance(entry.get(key), str) or not re.fullmatch(r"[0-9a-f]{64}", entry[key]):
            raise PilotRefused("source rights metadata has an invalid digest")
    operations = entry.get("operations")
    if not isinstance(operations, list) or frozenset(operations) != REQUIRED_OPERATIONS:
        raise PilotRefused("source rights do not cover the exact local synthetic operations")


def load_rights_config(path: Path = RIGHTS_CONFIG) -> dict[str, Any]:
    try:
        raw = path.read_bytes()
        config = json.loads(raw)
    except (OSError, json.JSONDecodeError) as exc:
        raise PilotRefused("metadata-only rights config is unavailable or invalid") from exc
    if not isinstance(config, dict):
        raise PilotRefused("metadata-only rights config must be an object")
    expected = "817cc6fba3b6c3b45aefa06c2a6c06cffe82518d82cc1f4cd8b231a56e793083"
    if hashlib.sha256(raw).hexdigest() != expected:
        raise PilotRefused("metadata-only rights config digest is not the approved version")
    validate_rights_config(config, SOURCE_ID)
    return config


def launch_local_pilot(
    *,
    rights_config: Mapping[str, Any],
    source_id: str,
    payload_opener: Callable[[], Any],
    resource_inspector: Callable[[], set[str]],
    docker_action: Callable[[Any], Any],
) -> Any:
    """Apply metadata and collision gates before source or Compose side effects."""
    validate_rights_config(rights_config, source_id)
    collisions = resource_inspector()
    if collisions:
        raise PilotRefused("resource name collision: " + ", ".join(sorted(collisions)))
    payload = payload_opener()
    return docker_action(payload)


def local_environment(values: Mapping[str, str]) -> dict[str, str]:
    validate_values(values)
    env = os.environ.copy()
    for key in (
        "COMPOSE_FILE", "COMPOSE_PROJECT_NAME", "COMPOSE_PROFILES", "COMPOSE_ENV_FILES",
        "DOCKER_CONTEXT", "DOCKER_HOST",
        "EIDOS_OWNER_LOCAL_RIGHTS_PATH", "EIDOS_OWNER_LOCAL_RIGHTS_SHA256",
        "EIDOS_OWNER_PILOT_TENANT_ID", "EIDOS_DELETION_LEDGER_PATH",
    ):
        env.pop(key, None)
    env.update(values)
    env["COMPOSE_PROJECT_NAME"] = PROJECT
    env["DATABASE_URL"] = values["EIDOS_V08_DATABASE_URL"]
    env["EIDOS_DATABASE_URL"] = values["EIDOS_V08_DATABASE_URL"]
    context = subprocess.run(
        ["docker", "context", "show"], cwd=ROOT, env=env, check=True,
        capture_output=True, text=True, timeout=8,
    ).stdout.strip()
    inspected = subprocess.run(
        ["docker", "context", "inspect", context], cwd=ROOT, env=env, check=True,
        capture_output=True, text=True, timeout=8,
    ).stdout
    try:
        endpoint = json.loads(inspected)[0]["Endpoints"]["docker"]["Host"]
    except (IndexError, KeyError, TypeError, json.JSONDecodeError) as exc:
        raise PilotRefused("could not verify the local Docker endpoint") from exc
    if not is_local_docker_endpoint(endpoint):
        raise PilotRefused("remote Docker context refused")
    return env


def inspect_collisions(env: Mapping[str, str]) -> set[str]:
    containers = subprocess.run(
        ["docker", "ps", "--all", "--quiet", "--filter", f"label=com.docker.compose.project={PROJECT}"],
        cwd=ROOT, env=dict(env), check=True, capture_output=True, text=True, timeout=8,
    ).stdout.splitlines()
    collisions = {f"container:{item.strip()}" for item in containers if item.strip()}
    named_container = subprocess.run(
        ["docker", "container", "inspect", "eidos_v08_synthetic_db"], cwd=ROOT,
        env=dict(env), check=False, capture_output=True, text=True, timeout=8,
    )
    if named_container.returncode == 0:
        collisions.add("container:eidos_v08_synthetic_db")
    elif "no such object" not in f"{named_container.stdout}\n{named_container.stderr}".lower() and "no such container" not in f"{named_container.stdout}\n{named_container.stderr}".lower():
        raise PilotRefused("could not inspect the exact v0.8 container name; refusing startup")
    result = subprocess.run(
        ["docker", "volume", "inspect", "--format", "{{json .Labels}}", VOLUME],
        cwd=ROOT, env=dict(env), check=False, capture_output=True, text=True, timeout=8,
    )
    if result.returncode == 0:
        collisions.add(f"volume:{VOLUME}")
    elif "no such volume" not in f"{result.stdout}\n{result.stderr}".lower():
        raise PilotRefused("could not inspect the exact v0.8 volume; refusing startup")
    network = subprocess.run(
        ["docker", "network", "inspect", "--format", "{{json .Labels}}", NETWORK],
        cwd=ROOT, env=dict(env), check=False, capture_output=True, text=True, timeout=8,
    )
    if network.returncode == 0:
        collisions.add(f"network:{NETWORK}")
    elif not (
        "no such network" in f"{network.stdout}\n{network.stderr}".lower()
        or f"network {NETWORK}" in f"{network.stdout}\n{network.stderr}".lower()
        and "not found" in f"{network.stdout}\n{network.stderr}".lower()
    ):
        raise PilotRefused("could not inspect the exact v0.8 network; refusing startup")
    with socket.socket() as listener:
        try:
            listener.bind(("127.0.0.1", int(DB_PORT)))
        except OSError:
            collisions.add(f"tcp:127.0.0.1:{DB_PORT}")
    image = subprocess.run(
        ["docker", "image", "inspect", IMAGE], cwd=ROOT, env=dict(env),
        check=False, capture_output=True, text=True, timeout=8,
    )
    if image.returncode:
        raise PilotRefused("pinned pgvector image is not local; network pulls are disabled")
    return collisions


def compose_command(env_path: Path) -> list[str]:
    return [
        "docker", "compose", "--project-name", PROJECT, "--profile", "local-pilot",
        "--file", str(ROOT / "compose.yaml"),
        "--env-file", str(ROOT / ".env.example"), "--env-file", str(env_path),
    ]


def validate_values(values: Mapping[str, str]) -> None:
    expected = {
        "EIDOS_V08_COMPOSE_PROJECT": PROJECT,
        "EIDOS_V08_DB_NAME": DB_NAME,
        "EIDOS_V08_DB_USER": DB_USER,
        "EIDOS_V08_DB_ADMIN_USER": DB_ADMIN,
        "EIDOS_V08_DB_PORT": DB_PORT,
    }
    if any(values.get(key) != value for key, value in expected.items()):
        raise PilotRefused("v0.8 database identity or port differs from its isolated target")
    if not values.get("EIDOS_V08_DB_PASSWORD") or not values.get("EIDOS_V08_DB_ADMIN_PASSWORD"):
        raise PilotRefused("v0.8 local role passwords must be present")
    if values["EIDOS_V08_DB_PASSWORD"] == values["EIDOS_V08_DB_ADMIN_PASSWORD"]:
        raise PilotRefused("v0.8 local app and admin role passwords must differ")
    url = urlsplit(values.get("EIDOS_V08_DATABASE_URL", ""))
    try:
        port = url.port
    except ValueError as exc:
        raise PilotRefused("v0.8 database URL is malformed") from exc
    if (
        url.scheme not in {"postgresql", "postgresql+psycopg"}
        or url.hostname not in {"127.0.0.1", "localhost"}
        or port != int(DB_PORT)
        or url.path != f"/{DB_NAME}"
        or url.username != DB_USER
        or url.password != values["EIDOS_V08_DB_PASSWORD"]
        or url.query or url.fragment
    ):
        raise PilotRefused("v0.8 database URL must target only the configured loopback app database")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("up", "migrate", "verify", "native-smoke", "reset"))
    args = parser.parse_args()
    try:
        # Cleanup must remain possible when rights metadata is missing or withdrawn.
        # Only exact owned Docker resources may be removed by the reset branch.
        rights = load_rights_config() if args.action != "reset" else None
        values = read_env_file(ROOT / "tests" / "environment" / ".env.v08.example")
        validate_values(values)
        env = local_environment(values)
    except (OSError, ValueError, subprocess.CalledProcessError) as exc:
        parser.error(str(exc))

    compose = compose_command(ROOT / "tests" / "environment" / ".env.v08.example")
    if args.action == "up":
        try:
            result = launch_local_pilot(
                rights_config=rights, source_id=SOURCE_ID, payload_opener=lambda: None,
                resource_inspector=lambda: inspect_collisions(env),
                docker_action=lambda _: subprocess.run(
                    [*compose, "up", "--pull", "never", "--detach", "--wait", SERVICE],
                    cwd=ROOT, env=env, check=False, timeout=120,
                ).returncode,
            )
        except (PilotRefused, subprocess.SubprocessError) as exc:
            parser.error(str(exc))
        return result

    if args.action == "reset":
        # Destructive cleanup is deliberately limited to this named project and volume.
        containers = subprocess.run(
            ["docker", "ps", "--all", "--quiet", "--filter", f"label=com.docker.compose.project={PROJECT}"],
            cwd=ROOT, env=env, check=True, capture_output=True, text=True, timeout=8,
        ).stdout.splitlines()
        for container_id in containers:
            labels_text = subprocess.run(
                ["docker", "inspect", "--format", "{{json .Config.Labels}}", container_id.strip()],
                cwd=ROOT, env=env, check=True, capture_output=True, text=True, timeout=8,
            ).stdout
            labels = json.loads(labels_text)
            if not isinstance(labels, dict) or labels.get("com.docker.compose.project") != PROJECT or labels.get("com.docker.compose.service") != SERVICE:
                parser.error("unknown same-project container; refusing v0.8 reset")
        volume = subprocess.run(
            ["docker", "volume", "inspect", "--format", "{{json .Labels}}", VOLUME],
            cwd=ROOT, env=env, check=False, capture_output=True, text=True, timeout=8,
        )
        if volume.returncode == 0:
            labels = json.loads(volume.stdout)
            required = {
                "io.eidos.owner": "EIDOS", "io.eidos.project": PROJECT,
                "io.eidos.volume": VOLUME, "com.docker.compose.project": PROJECT,
                "com.docker.compose.volume": VOLUME,
            }
            if not isinstance(labels, dict) or any(labels.get(k) != v for k, v in required.items()):
                parser.error("v0.8 volume ownership labels do not match; refusing reset")
        elif "no such volume" not in f"{volume.stdout}\n{volume.stderr}".lower():
            parser.error("could not inspect the exact v0.8 volume; refusing reset")
        named_container = subprocess.run(
            ["docker", "container", "inspect", "eidos_v08_synthetic_db"], cwd=ROOT,
            env=env, check=False, capture_output=True, text=True, timeout=8,
        )
        if named_container.returncode == 0:
            try:
                labels = json.loads(named_container.stdout)[0]["Config"]["Labels"]
            except (IndexError, KeyError, TypeError, json.JSONDecodeError):
                parser.error("could not verify exact v0.8 container labels; refusing reset")
            if not isinstance(labels, dict) or labels.get("com.docker.compose.project") != PROJECT or labels.get("com.docker.compose.service") != SERVICE:
                parser.error("named container is not owned by the v0.8 profile; refusing reset")
        elif "no such object" not in f"{named_container.stdout}\n{named_container.stderr}".lower() and "no such container" not in f"{named_container.stdout}\n{named_container.stderr}".lower():
            parser.error("could not inspect the exact v0.8 container; refusing reset")
        network = subprocess.run(
            ["docker", "network", "inspect", "--format", "{{json .Labels}}", NETWORK],
            cwd=ROOT, env=env, check=False, capture_output=True, text=True, timeout=8,
        )
        if network.returncode == 0:
            try:
                labels = json.loads(network.stdout)
            except json.JSONDecodeError:
                parser.error("could not verify exact v0.8 network labels; refusing reset")
            if (not isinstance(labels, dict)
                    or labels.get("com.docker.compose.project") != PROJECT
                    or labels.get("com.docker.compose.network") != "default"):
                parser.error("network is not owned by the v0.8 profile; refusing reset")
        elif not (
            "no such network" in f"{network.stdout}\n{network.stderr}".lower()
            or f"network {NETWORK}" in f"{network.stdout}\n{network.stderr}".lower()
            and "not found" in f"{network.stdout}\n{network.stderr}".lower()
        ):
            parser.error("could not inspect the exact v0.8 network; refusing reset")
        for container_id in sorted({item.strip() for item in containers if item.strip()}):
            subprocess.run(["docker", "container", "rm", "--force", container_id],
                           cwd=ROOT, env=env, check=True, timeout=30)
        if volume.returncode == 0:
            subprocess.run(["docker", "volume", "rm", VOLUME], cwd=ROOT,
                           env=env, check=True, timeout=30)
        if network.returncode == 0:
            subprocess.run(["docker", "network", "rm", NETWORK], cwd=ROOT,
                           env=env, check=True, timeout=30)
        remaining = subprocess.run(
            ["docker", "ps", "--all", "--quiet", "--filter", f"label=com.docker.compose.project={PROJECT}"],
            cwd=ROOT, env=env, check=True, capture_output=True, text=True, timeout=8,
        ).stdout.splitlines()
        if remaining:
            parser.error("v0.8 reset verification found remaining project containers")
        for command, label in ((["docker", "volume", "inspect", VOLUME], "volume"),
                               (["docker", "network", "inspect", NETWORK], "network"),
                               (["docker", "container", "inspect", "eidos_v08_synthetic_db"], "container")):
            check = subprocess.run(command, cwd=ROOT, env=env, check=False,
                                   capture_output=True, text=True, timeout=8)
            if check.returncode == 0:
                parser.error(f"v0.8 reset verification found remaining {label}")
        print("reset|eidos_v08_synthetic|owned-container-volume-network-absent")
        return 0

    if args.action == "migrate":
        command = [sys.executable, "-m", "alembic", "-c", str(ROOT / "migrations" / "alembic.ini"), "upgrade", "head"]
        return subprocess.run(command, cwd=ROOT, env=env, check=False, timeout=120).returncode

    if args.action == "verify":
        status = subprocess.run([*compose, "ps", "--status", "running", "--services"],
                                cwd=ROOT, env=env, check=False, capture_output=True, text=True, timeout=8)
        if status.returncode or SERVICE not in status.stdout.splitlines():
            parser.error("isolated v0.8 database is not running")
        import psycopg

        with psycopg.connect(values["EIDOS_V08_DATABASE_URL"]) as connection:
            row = connection.execute(
                "SELECT current_database(), current_user, "
                "(SELECT rolsuper FROM pg_roles WHERE rolname=current_user), "
                "(SELECT extversion FROM pg_extension WHERE extname='vector')"
            ).fetchone()
        if row != (DB_NAME, DB_USER, False, "0.8.7"):
            parser.error("v0.8 database identity or pgvector extension check failed")
        print("|".join(str(value) for value in row))
        return 0

    # The source is constructed in memory only after rights config validation.
    from e92_source import authored_control_export

    payload, manifest = authored_control_export()
    entry = rights["sources"][SOURCE_ID]
    if hashlib.sha256(payload).hexdigest() != entry["source_sha256"] or hashlib.sha256(manifest).hexdigest() != entry["manifest_sha256"]:
        parser.error("synthetic Native payload does not match the frozen rights metadata")
    import uuid

    from sqlalchemy import create_engine
    from eidos.application import import_native_exports
    from eidos.storage import PostgresRepository

    engine = create_engine(values["EIDOS_V08_DATABASE_URL"], pool_pre_ping=True)
    try:
        repository = PostgresRepository(engine)
        tenant_id = f"eidos-v08-{uuid.uuid4()}"
        request_id = f"eidos-v08-{uuid.uuid4()}"
        result = import_native_exports(
            [("e92-control-preference.json", payload)],
            export_namespace="eidos-authored-e92-control-v1", tenant_id=tenant_id,
            request_id=request_id, repository=repository,
            import_intent="eidos-v08-local-native-smoke",
        )
        if result.request.status != "completed":
            raise RuntimeError("Native synthetic import did not complete")
        repository.set_active_import_selection(tenant_id, [(request_id, 0)])
        print(f"native-import|{result.request.status}|{request_id}")
    finally:
        engine.dispose()
    return 0


if __name__ == "__main__":
    sys.exit(main())
