from __future__ import annotations

import json
from pathlib import Path

import pytest
from batch import (
    LABELS,
    PROJECT,
    VOLUMES,
    inspect_owned_containers,
    inspect_owned_images,
    inspect_owned_volumes,
    local_environment,
    network_is_absent,
)
from db_guard import UnsafeDatabaseTarget

from eidos.batch.release import freeze_release


def test_batch_profile_has_separate_pinned_services_and_volumes() -> None:
    compose = (Path(__file__).resolve().parents[2] / "compose.yaml").read_text()
    assert "name: eidos_m1" in compose
    assert "profiles: [batch]" in compose
    assert "EIDOS_BATCH_CODE_VERSION: ${EIDOS_M7_CODE_VERSION:-}" in compose
    assert "d551660763dce4ac952cbc58a25e9088100a816a" not in compose
    dockerfile = (Path(__file__).resolve().parents[2] / "airflow" / "Dockerfile").read_text()
    assert "apache/airflow:3.2.1-python3.12@sha256:0956e3ba2053a4bf3e80cc34c08e6ec25779aaf57a50f3e77f216834a4f9c629" in dockerfile
    assert "postgres:18.7-bookworm@sha256:e742a2668255221388004f3a42b6150a2103f5054ab3a4a93ae9e4f01e551c35" in compose
    assert all(volume in compose for volume in VOLUMES)
    assert "batch-run" in compose and "batch-db" in compose
    lock = (Path(__file__).resolve().parents[2] / "airflow" / "requirements.lock").read_text()
    assert "--require-hashes" in dockerfile
    assert "psycopg==3.3.10" in lock and "psycopg-binary==3.3.10" in lock
    assert lock.count("--hash=sha256:") == 3


def test_checked_in_manifest_recreates_byte_for_byte(tmp_path: Path) -> None:
    root = Path(__file__).resolve().parents[2]
    payload_path = root / "tests" / "fixtures" / "batch_release.json"
    manifest_path = root / "tests" / "fixtures" / "batch_release.manifest.json"
    recorded = json.loads(manifest_path.read_bytes())
    recreated = tmp_path / "recreated.manifest.json"
    freeze_release(
        payload_path,
        recreated,
        release_id=recorded["release_id"],
        source_id=recorded["source_id"],
        revision=recorded["revision"],
        kind=recorded["kind"],
        rights_basis=recorded["rights_basis"],
        rights_reference=recorded["rights_reference"],
        frozen_at=recorded["frozen_at"],
    )
    assert recreated.read_bytes() == manifest_path.read_bytes()


def test_batch_profile_runs_existing_product_alembic_chain_before_dag() -> None:
    compose = (Path(__file__).resolve().parents[2] / "compose.yaml").read_text()
    assert "command: [\"airflow\", \"db\", \"migrate\"]" in compose
    assert "command: [\"exec alembic -c /opt/eidos/migrations/alembic.ini upgrade head\"]" in compose
    assert "entrypoint: [\"/bin/bash\", \"-c\"]" in compose
    assert "./migrations:/opt/eidos/migrations:ro" in compose
    assert "DATABASE_URL: postgresql+psycopg://eidos_m7_index:" in compose
    assert "batch-product-migrate:\n        condition: service_completed_successfully" in compose
    assert "0008_batch_artifact_lineage" in (Path(__file__).resolve().parents[2] / "migrations" / "versions" / "0008_batch_artifact_lineage.py").read_text()


def test_batch_helper_uses_local_isolated_project(monkeypatch) -> None:
    monkeypatch.setenv("DOCKER_HOST", "tcp://remote.invalid:2376")
    monkeypatch.setenv("COMPOSE_PROJECT_NAME", "personal")
    def run(args, **kwargs):
        if args[:2] == ["git", "rev-parse"]:
            stdout = "a" * 40
        elif args[1:3] == ["context", "show"]:
            stdout = "default"
        else:
            stdout = json.dumps([
                {"Endpoints": {"docker": {"Host": "unix:///var/run/docker.sock"}}}
            ])
        return type("R", (), {"stdout": stdout})()

    monkeypatch.setattr("batch.subprocess.run", run)
    env = local_environment()
    assert env["COMPOSE_PROJECT_NAME"] == PROJECT
    assert "DOCKER_HOST" not in env
    assert env["EIDOS_M7_CODE_VERSION"] == "a" * 40


def test_existing_batch_volume_must_have_exact_owner_labels(monkeypatch) -> None:
    def owned(*args, **kwargs):
        volume = args[0][-1]
        labels = {**LABELS, "io.eidos.volume": volume,
                  "com.docker.compose.project": PROJECT,
                  "com.docker.compose.volume": volume}
        return type("R", (), {"returncode": 0, "stdout": json.dumps(labels), "stderr": ""})()

    monkeypatch.setattr("batch.subprocess.run", owned)
    assert inspect_owned_volumes({}) == VOLUMES

    def foreign(*args, **kwargs):
        volume = args[0][-1]
        labels = {**LABELS, "io.eidos.volume": volume,
                  "com.docker.compose.project": PROJECT,
                  "com.docker.compose.volume": volume}
        changed = {**labels, "io.eidos.project": "other"}
        return type("R", (), {"returncode": 0, "stdout": json.dumps(changed), "stderr": ""})()

    monkeypatch.setattr("batch.subprocess.run", foreign)
    with pytest.raises(UnsafeDatabaseTarget):
        inspect_owned_volumes({})


def test_cleanup_refuses_unknown_same_project_container(monkeypatch) -> None:
    def inspect(args, **kwargs):
        if args[1:3] == ["ps", "--all"]:
            return type("R", (), {"stdout": "container-1\n"})()
        labels = {"com.docker.compose.project": PROJECT,
                  "com.docker.compose.service": "unknown-service"}
        return type("R", (), {"stdout": json.dumps(labels)})()

    monkeypatch.setattr("batch.subprocess.run", inspect)
    with pytest.raises(UnsafeDatabaseTarget, match="Unknown same-project container"):
        inspect_owned_containers({})


def test_cleanup_does_not_use_compose_orphan_removal() -> None:
    helper = (Path(__file__).resolve().parents[2] / "tests" / "environment" / "batch.py").read_text()
    assert "--remove-orphans" not in helper
    assert '["docker", "container", "rm", "--force", container_id]' in helper
    assert '["docker", "image", "rm", image]' in helper
    assert "ancestor={image}" in helper


def test_image_cleanup_refuses_shared_container_use(monkeypatch) -> None:
    def run(args, **kwargs):
        if args[1:3] == ["image", "inspect"]:
            return type("R", (), {"returncode": 0, "stdout": json.dumps([args[-1]]), "stderr": ""})()
        return type("R", (), {"returncode": 0, "stdout": "shared-container\n", "stderr": ""})()

    monkeypatch.setattr("batch.subprocess.run", run)
    with pytest.raises(UnsafeDatabaseTarget, match="non-M7 container references"):
        inspect_owned_images({}, set())


def test_cleanup_recognizes_only_missing_target_network() -> None:
    from subprocess import CompletedProcess

    absent = CompletedProcess(args=[], returncode=1, stdout="",
                              stderr="Error response from daemon: network eidos_m7_batch_default not found")
    unrelated_error = CompletedProcess(args=[], returncode=1, stdout="", stderr="daemon unavailable")
    assert network_is_absent(absent, "eidos_m7_batch_default")
    assert not network_is_absent(unrelated_error, "eidos_m7_batch_default")
