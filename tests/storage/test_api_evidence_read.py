from __future__ import annotations

import os
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from pathlib import Path
from threading import Event, Lock, current_thread
from uuid import uuid4

import pytest
from sqlalchemy import create_engine, text

from eidos.hlm import resolve_fixture_candidate
from eidos.ingestion import parse_document
from eidos.moonphase import aggregate_fixture, utc_bounds_for_local_dates
from eidos.pdm import observation_from_evidence
from eidos.pdm.crosswalk import (
    CROSSWALK_VERSION,
    MAP_VERSION,
    OBSERVATION_RULE_VERSION,
    project_fixture_crosswalk,
)
from eidos.storage import PostgresRepository
from eidos.storage.repositories import common as repository_module

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests/environment"))
from db_guard import read_env_file, validate_config  # noqa: E402

_TENANTS: set[str] = set()


@pytest.fixture(scope="session")
def database_url() -> str:
    values = read_env_file(ROOT / ".env")
    validate_config(values)
    url = os.environ.get("DATABASE_URL", values["EIDOS_DATABASE_URL"])
    validate_config({**values, "EIDOS_DATABASE_URL": url})
    return url


@pytest.fixture(scope="session")
def engine(database_url: str):
    created = create_engine(database_url, pool_pre_ping=True)
    yield created
    created.dispose()


@pytest.fixture
def repo(engine):
    repository = PostgresRepository(engine)
    yield repository
    for tenant in tuple(_TENANTS):
        with engine.begin() as connection:
            connection.execute(text("SELECT set_config('eidos.tenant_id', :tenant, true)"), {"tenant": tenant})
            for table in (
                "eidos_moonphase_snapshots",
                "eidos_import_request_items",
                "eidos_import_requests",
                "eidos_pdm_memberships",
                "eidos_pdm_unassigned",
                "eidos_pdm_import_observation_refs",
                "eidos_pdm_observations",
                "eidos_imports",
                "eidos_source_identity_fences",
            ):
                connection.execute(text(f"DELETE FROM {table} WHERE tenant_id=:tenant"), {"tenant": tenant})
    _TENANTS.clear()


def _tenant() -> str:
    tenant = f"api-evidence-test-{uuid4()}"
    _TENANTS.add(tenant)
    return tenant


def _project(repo: PostgresRepository, tenant: str, start: date, end: date, zone: str):
    payload = (ROOT / "tests/fixtures/m1_synthetic.json").read_bytes()
    request_id = f"api-evidence-{uuid4()}"
    repo.prepare_request(tenant, request_id, [payload])
    assert repo.process_request(tenant, request_id, [payload]).status == "completed"
    stored = repo.get_request_import(tenant, request_id, 0)
    assert stored is not None

    conversation = parse_document(payload)
    messages = {message.source_message_id: message for message in conversation.messages}
    observations = tuple(
        observation
        for span in conversation.evidence_spans
        if (observation := observation_from_evidence(
            messages[span.source_message_id],
            span,
            resolver=resolve_fixture_candidate, observation_id=f"pdm-observation:{span.evidence_id}",
            observation_type="direct_user",
            observation_version=OBSERVATION_RULE_VERSION,
            source_id=conversation.provenance.source_id,
            source_revision=conversation.provenance.source_revision,
        )) is not None
    )
    projection = project_fixture_crosswalk(observations)
    imported = stored["import"]
    repo.persist_pdm_projection(
        tenant,
        imported["import_id"],
        projection,
        map_version=MAP_VERSION,
        crosswalk_version=CROSSWALK_VERSION,
    )
    start_utc, end_utc = utc_bounds_for_local_dates(start, end, zone)
    snapshot = aggregate_fixture(
        projection.observations,
        projection.memberships,
        projection.unassigned,
        selection_version="pdm-selection:m2-fixture:v0.1.0",
        start_utc=start_utc,
        end_utc=end_utc,
        timezone_name=zone,
    )
    persisted = repo.persist_moonphase_snapshot(tenant, snapshot, [(request_id, 0)])
    return request_id, persisted.stored_snapshot_id, snapshot


def test_cell_evidence_read_returns_only_exact_active_user_spans(repo: PostgresRepository) -> None:
    tenant = _tenant()
    request_id, snapshot_id, _ = _project(
        repo, tenant, date(2026, 1, 1), date(2026, 1, 2), "UTC"
    )

    evidence = repo.get_snapshot_cell_evidence(
        tenant, snapshot_id, request_id, 0, "pdm:slot:fixture:preferences:music"
    )
    assert evidence is not None
    assert [item["evidence_id"] for item in evidence] == ["E1", "E3"]
    assert all(item["source_role"] == "user" for item in evidence)
    assert all(item["start_offset"] == 0 and item["end_offset"] == 8 for item in evidence)
    assert all(item["text_sha256"] == "1d28ff0ae2e57bbb181e1dd1157cf41d1c82ec17403d6a1e9bcf752d8eb46350" for item in evidence)
    assert all(item["exact_text"] == "음악을 좋아해." for item in evidence)
    assert repo.get_snapshot_cell_evidence(
        tenant, snapshot_id, request_id, 0, "invalid:slot"
    ) is None


def test_valid_inactive_cell_is_unobserved_without_source_text(repo: PostgresRepository) -> None:
    tenant = _tenant()
    request_id, snapshot_id, snapshot = _project(
        repo, tenant, date(2026, 1, 2), date(2026, 1, 2), "Asia/Seoul"
    )
    assert snapshot.status == "ready"
    assert len(snapshot.cell_states) == 1

    evidence = repo.get_snapshot_cell_evidence(
        tenant,
        snapshot_id,
        request_id,
        0,
        "pdm:slot:fixture:goals_aspirations:career:data-engineering",
    )
    assert evidence == []


def test_cross_tenant_request_and_source_deletion_hide_stale_evidence(repo: PostgresRepository) -> None:
    tenant = _tenant()
    other_tenant = _tenant()
    request_id, snapshot_id, _ = _project(
        repo, tenant, date(2026, 1, 1), date(2026, 1, 2), "UTC"
    )
    args = (snapshot_id, request_id, 0, "pdm:slot:fixture:preferences:music")
    assert repo.get_snapshot_cell_evidence(other_tenant, *args) is None
    assert repo.delete_request(tenant, request_id)
    assert repo.get_snapshot_cell_evidence(tenant, *args) is None

    source_tenant = _tenant()
    source_request, source_snapshot, _ = _project(
        repo, source_tenant, date(2026, 1, 1), date(2026, 1, 2), "UTC"
    )
    assert repo.delete_source(source_tenant, "synthetic:canonical-conversation", "1")
    assert repo.get_snapshot_cell_evidence(
        source_tenant,
        source_snapshot,
        source_request,
        0,
        "pdm:slot:fixture:preferences:music",
    ) is None


def test_evidence_read_and_request_delete_serialize_on_source_lock(
    repo: PostgresRepository, monkeypatch: pytest.MonkeyPatch
) -> None:
    tenant = _tenant()
    request_id, snapshot_id, _ = _project(
        repo, tenant, date(2026, 1, 1), date(2026, 1, 2), "UTC"
    )
    args = (tenant, snapshot_id, request_id, 0, "pdm:slot:fixture:preferences:music")
    lock_acquired = Event()
    allow_reader_to_finish = Event()
    delete_started = Event()
    first_call_guard = Lock()
    reader_paused = False
    original_lock_identities = repository_module._lock_identities

    def gated_lock_identities(connection, identities) -> None:
        nonlocal reader_paused
        original_lock_identities(connection, identities)
        with first_call_guard:
            pause = current_thread().name.startswith("evidence_") and not reader_paused
            if pause:
                reader_paused = True
        if pause:
            lock_acquired.set()
            assert allow_reader_to_finish.wait(timeout=5)

    monkeypatch.setattr(repository_module, "_lock_identities", gated_lock_identities)
    with ThreadPoolExecutor(max_workers=2, thread_name_prefix="evidence") as workers:
        read = workers.submit(lambda: repo.get_snapshot_cell_evidence(*args))
        assert lock_acquired.wait(timeout=5)

        def delete_request() -> bool:
            delete_started.set()
            return repo.delete_request(tenant, request_id)

        deletion = workers.submit(delete_request)
        assert delete_started.wait(timeout=5)
        assert not deletion.done(), "delete must wait while evidence read holds the source lock"
        allow_reader_to_finish.set()
        evidence = read.result(timeout=5)
        assert evidence is not None and [row["evidence_id"] for row in evidence] == ["E1", "E3"]
        assert deletion.result(timeout=5) is True

    assert repo.get_snapshot_cell_evidence(*args) is None
