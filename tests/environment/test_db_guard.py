from __future__ import annotations

from copy import deepcopy

import pytest

from db_guard import (
    EXPECTED,
    UnsafeDatabaseTarget,
    is_local_docker_endpoint,
    validate_config,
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
