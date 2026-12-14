"""Operate only the disposable EIDOS M7 Airflow/PostgreSQL batch profile."""

from __future__ import annotations

import argparse
import csv
import io
import json
import os
import subprocess
import sys
from pathlib import Path

from db_guard import UnsafeDatabaseTarget, is_local_docker_endpoint

ROOT = Path(__file__).resolve().parents[2]
PROJECT = "eidos_m7_batch"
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
        "EIDOS_M7_CODE_VERSION": "d551660763dce4ac952cbc58a25e9088100a816a",
    })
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


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("up", "migrate", "run", "query", "cleanup"))
    args = parser.parse_args()
    try:
        env = local_environment()
        existing_volumes = inspect_owned_volumes(env)
    except (OSError, subprocess.CalledProcessError, subprocess.TimeoutExpired,
            KeyError, IndexError, json.JSONDecodeError) as exc:
        parser.error(f"Could not verify local Docker target/volume ownership: {exc}")
    except (UnsafeDatabaseTarget, RuntimeError) as exc:
        parser.error(str(exc))

    if args.action == "up" and existing_volumes:
        parser.error("M7 volumes already exist; run cleanup first so up starts with fresh volumes.")

    compose = compose_command()
    if args.action == "up":
        command = [*compose, "up", "--detach", "--wait", "batch-db"]
    elif args.action == "migrate":
        command = [*compose, "run", "--rm", "batch-init"]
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
    else:
        command = [*compose, "down", "--volumes", "--remove-orphans"]

    try:
        result = subprocess.run(command, cwd=ROOT, env=env, check=False,
                                timeout=600 if args.action in {"migrate", "run"} else 60)
    except subprocess.TimeoutExpired:
        print(f"M7 {args.action} exceeded its bounded command timeout.", file=sys.stderr)
        return 124
    if result.returncode:
        return result.returncode
    if args.action == "cleanup":
        # Verify all task-owned volumes are gone after Compose teardown.
        for volume in sorted(VOLUMES):
            check = subprocess.run(["docker", "volume", "inspect", volume], cwd=ROOT, env=env,
                                   check=False, capture_output=True, text=True, timeout=8)
            if check.returncode == 0:
                print(f"EIDOS M7 cleanup left volume {volume} present.", file=sys.stderr)
                return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
