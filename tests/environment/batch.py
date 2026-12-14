"""Operate only the disposable EIDOS M7 Airflow/PostgreSQL batch profile."""

from __future__ import annotations

import argparse
import csv
import io
import json
import os
import re
import subprocess
import sys
from pathlib import Path

from db_guard import UnsafeDatabaseTarget, is_local_docker_endpoint

ROOT = Path(__file__).resolve().parents[2]
PROJECT = "eidos_m7_batch"
SERVICES = {"batch-db", "batch-volume-init", "batch-init", "batch-product-migrate", "batch-run"}
IMAGES = {
    "eidos_m7_batch-batch-volume-init:latest",
    "eidos_m7_batch-batch-init:latest",
    "eidos_m7_batch-batch-product-migrate:latest",
    "eidos_m7_batch-batch-run:latest",
}
VOLUMES = {
    "eidos_m7_batch_pgdata",
    "eidos_m7_batch_artifacts",
}
LABELS = {
    "io.eidos.owner": "EIDOS",
    "io.eidos.project": PROJECT,
}


def local_environment() -> dict[str, str]:
    """Remove caller-selected targets and require a local Docker context."""
    env = os.environ.copy()
    for key in ("COMPOSE_FILE", "COMPOSE_PROJECT_NAME", "COMPOSE_PROFILES", "COMPOSE_ENV_FILES",
                "DOCKER_CONTEXT", "DOCKER_HOST"):
        env.pop(key, None)
    env.update({
        "COMPOSE_PROJECT_NAME": PROJECT,
        "EIDOS_M7_DB_PORT": "55440",
        "EIDOS_M7_ADMIN_PASSWORD": "local_only_m7_admin_not_a_secret",
        "EIDOS_M7_INDEX_PASSWORD": "local_only_m7_index_not_a_secret",
        "EIDOS_M7_AIRFLOW_PASSWORD": "local_only_m7_airflow_not_a_secret",
    })
    code_version = subprocess.run(["git", "rev-parse", "HEAD"], cwd=ROOT, env=env,
                                  check=True, capture_output=True, text=True, timeout=8).stdout.strip()
    if not re.fullmatch(r"[0-9a-f]{40,64}", code_version):
        raise RuntimeError("Could not resolve an exact lowercase Git HEAD for batch lineage.")
    env["EIDOS_M7_CODE_VERSION"] = code_version
    context = subprocess.run(["docker", "context", "show"], cwd=ROOT, env=env,
                             check=True, capture_output=True, text=True, timeout=8).stdout.strip()
    inspected = subprocess.run(["docker", "context", "inspect", context], cwd=ROOT, env=env,
                               check=True, capture_output=True, text=True, timeout=8).stdout
    endpoint = json.loads(inspected)[0]["Endpoints"]["docker"]["Host"]
    if not is_local_docker_endpoint(endpoint):
        raise RuntimeError("The active Docker context is not local; EIDOS M7 actions are refused.")
    return env


def compose_command() -> list[str]:
    return ["docker", "compose", "--project-name", PROJECT, "--profile", "batch",
            "--file", str(ROOT / "compose.yaml"), "--env-file", str(ROOT / ".env.example")]


def inspect_owned_volumes(env: dict[str, str]) -> set[str]:
    """Refuse to attach to or remove any unowned volume with an M7 name."""
    existing: set[str] = set()
    for volume in sorted(VOLUMES):
        result = subprocess.run(["docker", "volume", "inspect", "--format", "{{json .Labels}}", volume],
                                cwd=ROOT, env=env, check=False, capture_output=True, text=True, timeout=8)
        if result.returncode:
            output = f"{result.stdout}\n{result.stderr}".lower()
            if "no such volume" in output:
                continue
            raise RuntimeError(f"Could not inspect exact EIDOS M7 volume {volume}; refusing action.")
        try:
            labels = json.loads(result.stdout)
        except json.JSONDecodeError as exc:
            raise RuntimeError(f"Could not read EIDOS M7 labels for {volume}; refusing action.") from exc
        expected = {**LABELS, "io.eidos.volume": volume,
                    "com.docker.compose.project": PROJECT,
                    "com.docker.compose.volume": volume}
        if not isinstance(labels, dict) or any(labels.get(k) != v for k, v in expected.items()):
            raise UnsafeDatabaseTarget(f"Existing {volume} lacks exact EIDOS M7 ownership labels.")
        existing.add(volume)
    return existing


def inspect_owned_containers(env: dict[str, str]) -> set[str]:
    """Return only known M7 service containers; refuse unknown project peers."""
    result = subprocess.run(
        ["docker", "ps", "--all", "--quiet", "--filter", f"label=com.docker.compose.project={PROJECT}"],
        cwd=ROOT, env=env, check=True, capture_output=True, text=True, timeout=8,
    )
    container_ids = {line.strip() for line in result.stdout.splitlines() if line.strip()}
    for container_id in container_ids:
        inspected = subprocess.run(
            ["docker", "inspect", "--format", "{{json .Config.Labels}}", container_id],
            cwd=ROOT, env=env, check=True, capture_output=True, text=True, timeout=8,
        )
        try:
            labels = json.loads(inspected.stdout)
        except json.JSONDecodeError as exc:
            raise RuntimeError("Could not verify an M7 project container; refusing cleanup.") from exc
        if (not isinstance(labels, dict)
                or labels.get("com.docker.compose.project") != PROJECT
                or labels.get("com.docker.compose.service") not in SERVICES):
            raise UnsafeDatabaseTarget("Unknown same-project container detected; refusing M7 cleanup.")
    return container_ids


def inspect_owned_images(env: dict[str, str], project_containers: set[str]) -> set[str]:
    """Return exact M7 image tags; refuse to remove an image used elsewhere."""
    existing: set[str] = set()
    for image in sorted(IMAGES):
        inspected = subprocess.run(["docker", "image", "inspect", "--format", "{{json .RepoTags}}", image],
                                   cwd=ROOT, env=env, check=False, capture_output=True, text=True, timeout=8)
        if inspected.returncode:
            if "no such image" in f"{inspected.stdout}\n{inspected.stderr}".lower():
                continue
            raise RuntimeError(f"Could not inspect exact EIDOS M7 image {image}; refusing cleanup.")
        try:
            tags = json.loads(inspected.stdout)
        except json.JSONDecodeError as exc:
            raise RuntimeError(f"Could not read tags for EIDOS M7 image {image}; refusing cleanup.") from exc
        if not isinstance(tags, list) or image not in tags:
            raise UnsafeDatabaseTarget(f"Image reference {image} does not identify its exact expected tag.")
        users = subprocess.run(["docker", "ps", "--all", "--quiet", "--filter", f"ancestor={image}"],
                               cwd=ROOT, env=env, check=True, capture_output=True, text=True, timeout=8)
        user_ids = {line.strip() for line in users.stdout.splitlines() if line.strip()}
        if user_ids - project_containers:
            raise UnsafeDatabaseTarget(f"A non-M7 container references {image}; refusing image removal.")
        existing.add(image)
    return existing


def network_is_absent(result: subprocess.CompletedProcess[str], network: str) -> bool:
    output = f"{result.stdout}\n{result.stderr}".lower()
    return "no such network" in output or f"network {network.lower()} not found" in output


def cleanup_owned_resources(env: dict[str, str], existing_volumes: set[str]) -> None:
    """Delete only verified M7 containers, volumes, and the exact default network."""
    containers = inspect_owned_containers(env)
    images = inspect_owned_images(env, containers)
    network = "eidos_m7_batch_default"
    inspected = subprocess.run(["docker", "network", "inspect", "--format", "{{json .Labels}}", network],
                               cwd=ROOT, env=env, check=False, capture_output=True, text=True, timeout=8)
    network_exists = inspected.returncode == 0
    if network_exists:
        try:
            labels = json.loads(inspected.stdout)
        except json.JSONDecodeError as exc:
            raise RuntimeError("Could not verify the exact M7 network; refusing cleanup.") from exc
        if (not isinstance(labels, dict)
                or labels.get("com.docker.compose.project") != PROJECT
                or labels.get("com.docker.compose.network") != "default"):
            raise UnsafeDatabaseTarget("The M7 network name is owned by another project; refusing cleanup.")
    elif not network_is_absent(inspected, network):
        raise RuntimeError("Could not inspect the exact EIDOS M7 network; refusing cleanup.")

    for container_id in sorted(containers):
        subprocess.run(["docker", "container", "rm", "--force", container_id], cwd=ROOT,
                       env=env, check=True, timeout=30)
    for image in sorted(images):
        subprocess.run(["docker", "image", "rm", image], cwd=ROOT, env=env,
                       check=True, timeout=30)
    for volume in sorted(existing_volumes):
        subprocess.run(["docker", "volume", "rm", volume], cwd=ROOT, env=env,
                       check=True, timeout=30)

    if network_exists:
        subprocess.run(["docker", "network", "rm", network], cwd=ROOT, env=env,
                       check=True, timeout=30)

    network_check = subprocess.run(["docker", "network", "inspect", network], cwd=ROOT, env=env,
                                   check=False, capture_output=True, text=True, timeout=8)
    network_remains = network_check.returncode == 0
    if not network_remains and not network_is_absent(network_check, network):
        raise RuntimeError("Could not verify that the exact EIDOS M7 network was removed.")
    remaining_containers = inspect_owned_containers(env)
    remaining_volumes = inspect_owned_volumes(env)
    remaining_images = inspect_owned_images(env, remaining_containers)
    if remaining_containers or remaining_volumes or remaining_images or network_remains:
        raise RuntimeError("Exact M7 cleanup verification found remaining owned resources.")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("up", "airflow-migrate", "product-migrate", "run", "query", "cleanup"))
    args = parser.parse_args()
    try:
        env = local_environment()
        existing_volumes = inspect_owned_volumes(env)
        existing_containers = inspect_owned_containers(env) if args.action == "up" else set()
    except (OSError, subprocess.CalledProcessError, subprocess.TimeoutExpired,
            KeyError, IndexError, json.JSONDecodeError) as exc:
        parser.error(f"Could not verify local Docker target/volume ownership: {exc}")
    except (UnsafeDatabaseTarget, RuntimeError) as exc:
        parser.error(str(exc))

    if args.action == "up" and (existing_volumes or existing_containers):
        parser.error("M7 resources already exist; run cleanup first so up starts with fresh resources.")

    compose = compose_command()
    if args.action == "cleanup":
        try:
            cleanup_owned_resources(env, existing_volumes)
        except (OSError, subprocess.CalledProcessError, subprocess.TimeoutExpired,
                UnsafeDatabaseTarget, RuntimeError) as exc:
            print(f"M7 cleanup refused or failed safely: {exc}", file=sys.stderr)
            return 1
        return 0
    if args.action == "up":
        command = [*compose, "up", "--detach", "--wait", "batch-db"]
    elif args.action == "airflow-migrate":
        command = [*compose, "run", "--rm", "batch-init"]
    elif args.action == "product-migrate":
        command = [*compose, "run", "--rm", "batch-product-migrate"]
    elif args.action == "run":
        command = [*compose, "run", "--rm", "batch-run"]
    elif args.action == "query":
        sql = [*compose, "exec", "--no-TTY", "--env", "PGPASSWORD=local_only_m7_index_not_a_secret",
               "batch-db", "psql", "--host=127.0.0.1", "--username=eidos_m7_index",
               "--dbname=eidos_m7_batch", "--csv", "--command",
               "SELECT release_id, release_revision, run_id, attempt, transform_version, artifact_sha256 FROM eidos_batch_artifact_lineage ORDER BY release_id, run_id, attempt;"]
        rows = subprocess.run(sql, cwd=ROOT, env=env, check=False, capture_output=True, text=True)
        if rows.returncode:
            return rows.returncode
        csv_rows = list(csv.DictReader(io.StringIO(rows.stdout)))
        artifact = [*compose, "run", "--rm", "--no-deps", "batch-run", "python",
                    "/opt/airflow/check_artifact.py"]
        current = subprocess.run(artifact, cwd=ROOT, env=env, check=False, capture_output=True, text=True)
        if current.returncode:
            print(current.stderr, file=sys.stderr)
            return current.returncode
        try:
            current_row = json.loads(current.stdout.strip().splitlines()[-1])
        except (json.JSONDecodeError, IndexError) as exc:
            print("Could not read the current artifact verification result.", file=sys.stderr)
            return 1
        if not any(row["release_id"] == current_row["release_id"]
                   and row["release_revision"] == current_row["release_revision"]
                   and row["run_id"] == current_row["run_id"]
                   and row["artifact_sha256"] == current_row["artifact_sha256"]
                   for row in csv_rows):
            print("Current artifact has no matching SQL lineage row.", file=sys.stderr)
            return 1
        print(rows.stdout, end="")
        print(json.dumps({"current_artifact_matches_sql": True, **current_row}, sort_keys=True))
        return 0
    try:
        result = subprocess.run(command, cwd=ROOT, env=env, check=False,
                                timeout=600 if args.action in {"airflow-migrate", "product-migrate", "run"} else 60)
    except subprocess.TimeoutExpired:
        print(f"M7 {args.action} exceeded its bounded command timeout.", file=sys.stderr)
        return 124
    return result.returncode


if __name__ == "__main__":
    sys.exit(main())
