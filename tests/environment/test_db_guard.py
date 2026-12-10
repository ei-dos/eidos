from __future__ import annotations

import json
from copy import deepcopy
from subprocess import CompletedProcess

import pytest

from db import require_owned_volume
from db_guard import (
    EXPECTED,
    EXPECTED_VOLUME_LABELS,
    UnsafeDatabaseTarget,
    is_local_docker_endpoint,
    validate_config,
    validate_volume_labels,
)


VALID = {
    **EXPECTED,
    "EIDOS_DB_PASSWORD": "local_only_not_a_secret",
    "EIDOS_DB_ADMIN_PASSWORD": "local_only_admin_not_a_secret",
    "EIDOS_DATABASE_URL": (
        "postgresql://eidos_m1_app:local_only_not_a_secret"
        "@127.0.0.1:55439/eidos_m1_test"
    ),
}


def test_accepts_only_the_dedicated_loopback_database() -> None:
    validate_config(VALID)


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("EIDOS_COMPOSE_PROJECT", "personal"),
        ("EIDOS_DB_NAME", "postgres"),
        ("EIDOS_DB_USER", "postgres"),
        ("EIDOS_DB_PORT", "5432"),
    ],
)
def test_rejects_alternate_compose_or_database_targets(key: str, value: str) -> None:
    config = deepcopy(VALID)
    config[key] = value
    with pytest.raises(UnsafeDatabaseTarget):
        validate_config(config)


@pytest.mark.parametrize(
    "url",
    [
        "postgresql://eidos_m1_app:pw@db:5432/eidos_m1_test",
        "postgresql://eidos_m1_app:pw@127.0.0.1:5432/eidos_m1_test",
        "postgresql://postgres:pw@127.0.0.1:55439/eidos_m1_test",
        "postgresql://eidos_m1_app:pw@127.0.0.1:55439/postgres",
        "postgresql://eidos_m1_app:pw@127.0.0.1:55439/eidos_m1_test?host=/tmp",
    ],
)
def test_rejects_unsafe_database_urls(url: str) -> None:
    config = deepcopy(VALID)
    config["EIDOS_DATABASE_URL"] = url
    with pytest.raises(UnsafeDatabaseTarget):
        validate_config(config)


def test_rejects_missing_or_shared_role_passwords() -> None:
    config = deepcopy(VALID)
    config["EIDOS_DB_PASSWORD"] = ""
    with pytest.raises(UnsafeDatabaseTarget):
        validate_config(config)

    config = deepcopy(VALID)
    config["EIDOS_DB_ADMIN_PASSWORD"] = config["EIDOS_DB_PASSWORD"]
    with pytest.raises(UnsafeDatabaseTarget):
        validate_config(config)


@pytest.mark.parametrize("endpoint", ["unix:///var/run/docker.sock", "npipe:////./pipe/docker_engine"])
def test_accepts_local_docker_sockets(endpoint: str) -> None:
    assert is_local_docker_endpoint(endpoint)


@pytest.mark.parametrize("endpoint", ["tcp://docker.example:2376", "ssh://host/run/docker.sock"])
def test_rejects_remote_docker_contexts(endpoint: str) -> None:
    assert not is_local_docker_endpoint(endpoint)


def test_accepts_volume_with_exact_eidos_m1_ownership_labels() -> None:
    validate_volume_labels(EXPECTED_VOLUME_LABELS)


@pytest.mark.parametrize(
    "labels",
    [
        {},
        {"io.eidos.owner": "EIDOS", "io.eidos.project": "other"},
        {**EXPECTED_VOLUME_LABELS, "io.eidos.project": "other"},
        {**EXPECTED_VOLUME_LABELS, "com.docker.compose.project": "other"},
        {**EXPECTED_VOLUME_LABELS, "com.docker.compose.volume": "personal_data"},
    ],
)
def test_refuses_unlabeled_or_foreign_volumes(labels: dict[str, str]) -> None:
    with pytest.raises(UnsafeDatabaseTarget):
        validate_volume_labels(labels)


@pytest.mark.parametrize(
    "labels",
    [
        {},
        {**EXPECTED_VOLUME_LABELS, "io.eidos.project": "other"},
        {**EXPECTED_VOLUME_LABELS, "com.docker.compose.project": "other"},
    ],
)
def test_preflight_refuses_unowned_existing_volume(labels: dict[str, str], monkeypatch) -> None:
    result = CompletedProcess(
        args=["docker", "volume", "inspect"],
        returncode=0,
        stdout=json.dumps(labels),
        stderr="",
    )
    monkeypatch.setattr("db.subprocess.run", lambda *args, **kwargs: result)

    with pytest.raises(UnsafeDatabaseTarget):
        require_owned_volume({})


def test_preflight_allows_an_exactly_owned_volume(monkeypatch) -> None:
    result = CompletedProcess(
        args=["docker", "volume", "inspect"],
        returncode=0,
        stdout=json.dumps(EXPECTED_VOLUME_LABELS),
        stderr="",
    )
    monkeypatch.setattr("db.subprocess.run", lambda *args, **kwargs: result)

    require_owned_volume({})
