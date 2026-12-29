from __future__ import annotations

import pytest

from e92_source import authored_control_export
from v08_pilot import (
    PilotRefused,
    SOURCE_ID,
    load_rights_config,
    launch_local_pilot,
    validate_values,
)


def test_unknown_rights_refuse_before_payload_open_or_docker_action() -> None:
    calls: list[str] = []
    config = load_rights_config()

    with pytest.raises(PilotRefused, match="rights"):
        launch_local_pilot(
            rights_config=config,
            source_id="unregistered-source",
            payload_opener=lambda: calls.append("payload-open"),
            resource_inspector=lambda: calls.append("docker-inspect") or set(),
            docker_action=lambda: calls.append("docker-action"),
        )

    assert calls == []


def test_actual_scope_must_remain_closed_before_payload_or_docker() -> None:
    calls: list[str] = []
    config = load_rights_config()
    config["actual_source_scope"]["allowed_paths"] = ["/some-source"]

    with pytest.raises(PilotRefused, match="actual source scope"):
        launch_local_pilot(
            rights_config=config,
            source_id=SOURCE_ID,
            payload_opener=lambda: calls.append("payload-open"),
            resource_inspector=lambda: calls.append("docker-inspect") or set(),
            docker_action=lambda _: calls.append("docker-action"),
        )
    assert calls == []


def test_owned_reset_remains_available_if_rights_file_is_withdrawn(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import subprocess
    import sys
    import v08_pilot

    def unavailable_rights():
        raise PilotRefused("rights file withdrawn")

    def absent_resources(command, **_kwargs):
        if "rm" in command:
            raise AssertionError("no resources were owned for removal")
        if "ps" in command:
            return subprocess.CompletedProcess(command, 0, "", "")
        if "container" in command:
            reason = "No such object"
        elif "volume" in command:
            reason = "No such volume"
        else:
            reason = "No such network"
        return subprocess.CompletedProcess(command, 1, "", reason)

    monkeypatch.setattr(v08_pilot, "load_rights_config", unavailable_rights)
    monkeypatch.setattr(v08_pilot, "local_environment", lambda _values: {})
    monkeypatch.setattr(v08_pilot.subprocess, "run", absent_resources)
    monkeypatch.setattr(sys, "argv", ["v08_pilot.py", "reset"])
    assert v08_pilot.main() == 0


def test_resource_collision_refuses_before_payload_open_or_docker_action() -> None:
    calls: list[str] = []

    with pytest.raises(PilotRefused, match="collision"):
        launch_local_pilot(
            rights_config=load_rights_config(),
            source_id=SOURCE_ID,
            payload_opener=lambda: calls.append("payload-open"),
            resource_inspector=lambda: calls.append("docker-inspect") or {"eidos_v08_pgdata"},
            docker_action=lambda _: calls.append("docker-action"),
        )

    assert calls == ["docker-inspect"]


def test_checked_in_metadata_matches_only_the_approved_synthetic_source() -> None:
    import hashlib

    payload, manifest = authored_control_export()
    config = load_rights_config()
    entry = config["sources"][SOURCE_ID]
    assert entry["source_sha256"] == hashlib.sha256(payload).hexdigest()
    assert entry["manifest_sha256"] == hashlib.sha256(manifest).hexdigest()


def test_v08_database_identity_is_separate_and_loopback_only() -> None:
    from db_guard import read_env_file
    from pathlib import Path

    path = Path(__file__).resolve().parent / ".env.v08.example"
    values = read_env_file(path)
    validate_values(values)
    values["EIDOS_V08_DATABASE_URL"] = values["EIDOS_V08_DATABASE_URL"].replace("127.0.0.1", "db")
    with pytest.raises(PilotRefused, match="loopback"):
        validate_values(values)


def test_local_profile_is_optional_and_pins_isolated_vector_database() -> None:
    from pathlib import Path

    root = Path(__file__).resolve().parents[2]
    compose = (root / "compose.yaml").read_text(encoding="utf-8")
    assert "name: eidos_m1" in compose
    assert "v08-db:\n    profiles: [local-pilot]" in compose
    assert "container_name: eidos_v08_synthetic_db" in compose
    assert '"127.0.0.1:${EIDOS_V08_DB_PORT:?use tests/environment/.env.v08.example}:5432"' in compose
    assert "eidos_v08_synthetic_pgdata" in compose
    assert "pgvector/pgvector:0.8.7-pg18-bookworm@sha256:38681dc6eaf55308e2a4c6de392d131652dcfac70e1263e35cd9b5ea3fe39782" in compose
    service_db = compose.split("  db:\n", 1)[1].split("  batch-db:\n", 1)[0]
    assert "profiles:" not in service_db


def test_reset_removes_only_exact_owned_resources() -> None:
    from pathlib import Path

    helper = (Path(__file__).resolve().parent / "v08_pilot.py").read_text(encoding="utf-8")
    assert '"docker", "container", "rm", "--force", container_id' in helper
    assert '["docker", "volume", "rm", VOLUME]' in helper
    assert '["docker", "network", "rm", NETWORK]' in helper
    assert '"down", "--volumes"' not in helper



def test_synthetic_target_cannot_name_owner_pilot_resources():
    from pathlib import Path
    from urllib.parse import urlsplit
    from db_guard import read_env_file
    import v08_pilot

    values = read_env_file(Path(__file__).resolve().parent / ".env.v08.example")
    url = urlsplit(values["EIDOS_V08_DATABASE_URL"])
    assert (v08_pilot.PROJECT, v08_pilot.VOLUME, v08_pilot.NETWORK) == (
        "eidos_v08_synthetic", "eidos_v08_synthetic_pgdata", "eidos_v08_synthetic_default",
    )
    assert url.port != 55441
    assert url.path != "/eidos_v08_test"
    assert url.username != "eidos_v08_app"
    owner_values = dict(values, EIDOS_V08_DB_PORT="55441", EIDOS_V08_DB_NAME="eidos_v08_test")
    with pytest.raises(PilotRefused, match="identity or port"):
        validate_values(owner_values)



def test_synthetic_environment_does_not_inherit_owner_database_or_rights(monkeypatch):
    from pathlib import Path
    from subprocess import CompletedProcess
    from db_guard import read_env_file
    import v08_pilot

    values = read_env_file(Path(__file__).resolve().parent / ".env.v08.example")
    monkeypatch.setenv("EIDOS_DATABASE_URL", "postgresql://owner@127.0.0.1:55441/owner")
    monkeypatch.setenv("EIDOS_OWNER_LOCAL_RIGHTS_PATH", "/private/owner-rights")
    monkeypatch.setenv("EIDOS_OWNER_LOCAL_RIGHTS_SHA256", "ignored")
    monkeypatch.setenv("EIDOS_OWNER_PILOT_TENANT_ID", "owner")
    def fake_docker(command, **kwargs):
        body = "desktop-linux" if command[-1] == "show" else '[{"Endpoints":{"docker":{"Host":"unix:///var/run/docker.sock"}}}]'
        return CompletedProcess(command, 0, body, "")
    monkeypatch.setattr(v08_pilot.subprocess, "run", fake_docker)
    env = v08_pilot.local_environment(values)
    assert env["DATABASE_URL"] == env["EIDOS_DATABASE_URL"] == values["EIDOS_V08_DATABASE_URL"]
    assert all(key not in env for key in (
        "EIDOS_OWNER_LOCAL_RIGHTS_PATH", "EIDOS_OWNER_LOCAL_RIGHTS_SHA256", "EIDOS_OWNER_PILOT_TENANT_ID",
    ))
