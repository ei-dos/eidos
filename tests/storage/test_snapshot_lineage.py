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

import eidos.storage.repositories.common as repository_module
from eidos.hlm import resolve_fixture_candidate
from eidos.hlm import CATALOG_VERSION, RESOLVER_VERSION
from eidos.ingestion import parse_document
from eidos.pdm import observation_from_evidence
from eidos.pdm.crosswalk import (
    ALTERNATE_CROSSWALK_VERSION,
    ALTERNATE_MAP_VERSION,
    ALTERNATE_MUSIC_SLOT,
    CROSSWALK_VERSION,
    MAP_VERSION,
    OBSERVATION_RULE_VERSION,
    project_fixture_crosswalk,
)
from historical_rows import seed_historical_selection
from eidos.storage import PostgresRepository

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests/environment"))
from db_guard import read_env_file, validate_config  # noqa: E402

SOURCE_ID = "synthetic:canonical-conversation"
SOURCE_REVISION = "1"
TENANTS: set[str] = set()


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
    for tenant in tuple(TENANTS):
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
    TENANTS.clear()


def _tenant() -> str:
    tenant = f"snapshot-lineage-{uuid4()}"
    TENANTS.add(tenant)
    return tenant


def _seed_alias(repo: PostgresRepository, tenant: str, intent: str) -> str:
    payload = (ROOT / "tests/fixtures/m1_synthetic.json").read_bytes()
    conversation = parse_document(payload, import_intent=intent)
    request_id = f"lineage-request-{uuid4()}"
    repo.prepare_request(tenant, request_id, [payload], import_intents=[intent])
    assert repo.process_request(tenant, request_id, [payload], import_intents=[intent]).status == "completed"
    imported = repo.get_request_import(tenant, request_id, 0)
    assert imported is not None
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
    repo.persist_pdm_projection(
        tenant,
        imported["import"]["import_id"],
        projection,
        map_version=MAP_VERSION,
        crosswalk_version=CROSSWALK_VERSION,
    )
    return request_id


def _seed_selected_snapshot(repo: PostgresRepository, tenant: str):
    request_a = _seed_alias(repo, tenant, "development")
    request_b = _seed_alias(repo, tenant, "import-retry")
    selection = repo.set_active_import_selection(tenant, [(request_a, 0), (request_b, 0)])
    snapshot = seed_historical_selection(
        repo,
        tenant_id=tenant,
        start_date=date(2026, 1, 1),
        end_date=date(2026, 1, 2),
        timezone_name="Asia/Seoul",
    )
    assert snapshot.generation == selection.generation
    return request_a, request_b, snapshot


def test_snapshot_lineage_returns_fieldwise_db_metadata_for_shared_active_alias(
    repo: PostgresRepository,
) -> None:
    tenant = _tenant()
    request_a, request_b, snapshot = _seed_selected_snapshot(repo, tenant)
    lineage = repo.get_snapshot_cell_lineage(
        tenant,
        snapshot.stored_snapshot_id,
        request_b,
        0,
        "pdm:slot:fixture:preferences:music",
        "E1",
    )
    assert lineage is not None

    stored = repo.get_request_import(tenant, request_b, 0)
    request = repo.get_request(tenant, request_b)
    assert stored is not None and request is not None
    projection = repo.get_pdm_projection(tenant, stored["import"]["import_id"])
    assert projection is not None
    item = request["items"][0]
    message = next(row for row in stored["messages"] if row["source_message_id"] == "M1")
    span = next(row for row in stored["evidence"] if row["evidence_id"] == "E1")
    observation = next(row for row in projection.observations if row.evidence_id == "E1")
    membership = next(row for row in projection.memberships if row.observation_id == observation.observation_id)
    resolution = observation.hlm_resolution
    aliases = repo.get_active_import_selection(tenant)
    assert aliases is not None
    with repo._engine.begin() as connection:
        connection.execute(text("SELECT set_config('eidos.tenant_id', :tenant, true)"), {"tenant": tenant})
        snapshot_row = connection.execute(text(
            "SELECT stored_snapshot_id,content_snapshot_id,active_selection_generation,selection_version,"
            "observation_rule_versions,map_version,crosswalk_version,formula_version,geometry_version "
            "FROM eidos_moonphase_snapshots WHERE tenant_id=:tenant AND stored_snapshot_id=:id"
        ), {"tenant": tenant, "id": snapshot.stored_snapshot_id}).mappings().one()

    assert lineage["request"] == {
        "request_id": request_b,
        "item_order": 0,
        "status": request["request"]["status"],
    }
    assert lineage["imported"] == {
        "import_id": str(stored["import"]["import_id"]),
        "status": stored["import"]["status"],
        "intent": item["import_intent"],
        "source_kind": stored["import"]["source_kind"],
        "source_id": stored["import"]["source_id"],
        "source_revision": stored["import"]["source_revision"],
        "source_sha256": stored["import"]["source_sha256"],
        "contract_version": stored["import"]["contract_version"],
        "parser_version": stored["import"]["parser_version"],
    }
    assert lineage["message"] == {
        "source_message_id": message["source_message_id"],
        "message_order": message["message_order"],
        "role": message["role"],
        "locator": message["locator"],
        "source_time_state": message["source_time_state"],
        "source_time_original": message["source_time_original"],
        "source_time_zone": message["source_time_zone"],
        "source_time_utc": message["source_time_utc"],
    }
    assert lineage["evidence"] == {
        "evidence_id": span["evidence_id"],
        "content_part_id": span["content_part_id"],
        "start_offset": span["start_offset"],
        "end_offset": span["end_offset"],
        "text_sha256": span["text_sha256"],
    }
    assert lineage["hlm"] == {
        "resolution_id": resolution.resolution_id,
        "catalog_version": resolution.catalog_version,
        "resolver_version": resolution.resolver_version,
        "decision": resolution.decision,
        "concept_id": resolution.concept_id,
        "candidate_ids": resolution.candidate_ids,
        "reason_code": resolution.reason_code,
    }
    assert lineage["hlm"]["catalog_version"] == CATALOG_VERSION
    assert lineage["hlm"]["resolver_version"] == RESOLVER_VERSION
    assert lineage["pdm"] == {
        "observation_id": observation.observation_id,
        "observation_version": observation.observation_version,
        "observation_type": observation.observation_type,
        "observation_source_id": observation.source_id,
        "observation_source_revision": observation.source_revision,
        "observation_message_id": observation.source_message_id,
        "observation_message_locator": observation.source_message_locator,
        "observation_role": observation.source_role,
        "observation_part_id": observation.content_part_id,
        "observation_start_offset": observation.evidence_start,
        "observation_end_offset": observation.evidence_end,
        "observation_text_sha256": observation.evidence_sha256_utf8,
        "observation_time_state": observation.source_time_state,
        "observation_time_original": observation.source_time_original,
        "observation_time_zone": observation.source_time_zone,
        "observation_time_utc": message["source_time_utc"],
        "map_version": membership.map_version,
        "crosswalk_version": membership.crosswalk_version,
        "membership_reason": membership.reason,
        "membership_weight": membership.weight,
    }
    assert lineage["snapshot"] == {
        "stored_snapshot_id": snapshot_row["stored_snapshot_id"],
        "snapshot_id": snapshot_row["content_snapshot_id"],
        "active_selection_generation": snapshot_row["active_selection_generation"],
        "active_aliases": tuple({
            "request_id": request_id,
            "item_order": item_order,
            "import_id": str(import_id),
        } for request_id, item_order, import_id in aliases.aliases),
        "selection_version": snapshot_row["selection_version"],
        "observation_rule_versions": tuple(snapshot_row["observation_rule_versions"]),
        "map_version": snapshot_row["map_version"],
        "crosswalk_version": snapshot_row["crosswalk_version"],
        "formula_version": snapshot_row["formula_version"],
        "geometry_version": snapshot_row["geometry_version"],
    }
    assert {alias["request_id"] for alias in lineage["snapshot"]["active_aliases"]} == {
        request_a, request_b
    }
    assert "음악을 좋아해." not in repr(lineage)


def test_snapshot_lineage_requires_current_generation_selected_cell_and_tenant(
    repo: PostgresRepository,
) -> None:
    tenant = _tenant()
    other_tenant = _tenant()
    request_a, request_b, snapshot = _seed_selected_snapshot(repo, tenant)
    args = (
        tenant,
        snapshot.stored_snapshot_id,
        request_b,
        0,
        "pdm:slot:fixture:preferences:music",
        "E1",
    )
    assert repo.get_snapshot_cell_lineage(*args) is not None
    assert repo.get_snapshot_cell_lineage(other_tenant, *args[1:]) is None
    assert repo.get_snapshot_cell_lineage(tenant, *args[1:-1], "E6") is None
    assert repo.get_snapshot_cell_lineage(
        tenant, snapshot.stored_snapshot_id, request_b, 0,
        "pdm:slot:fixture:goals_aspirations:career:data-engineering", "E1",
    ) is None

    assert repo.set_active_import_selection(tenant, [(request_b, 0)]).generation == snapshot.generation + 1
    assert repo.get_snapshot_cell_lineage(*args) is None
    assert repo.set_active_import_selection(tenant, [(request_a, 0), (request_b, 0)]).generation == snapshot.generation + 2
    assert repo.get_snapshot_cell_lineage(*args) is None
    assert repo.delete_source(tenant, SOURCE_ID, SOURCE_REVISION)
    assert repo.get_snapshot_cell_lineage(*args) is None


def test_v02_cell_lineage_is_bound_to_alternate_snapshot_versions(repo: PostgresRepository) -> None:
    tenant = _tenant()
    other_tenant = _tenant()
    request_a, request_b, v01 = _seed_selected_snapshot(repo, tenant)
    v02 = seed_historical_selection(
        repo,
        tenant_id=tenant,
        start_date=date(2026, 1, 1),
        end_date=date(2026, 1, 2),
        timezone_name="Asia/Seoul",
        fixture_mode="v0.2.0",
    )
    assert v02.stored_snapshot_id != v01.stored_snapshot_id
    assert repo.get_moonphase_snapshot(tenant, v01.stored_snapshot_id, request_a, 0) is not None
    assert repo.get_snapshot_cell_lineage(
        tenant, v01.stored_snapshot_id, request_b, 0, ALTERNATE_MUSIC_SLOT, "E1"
    ) is None
    lineage = repo.get_snapshot_cell_lineage(
        tenant, v02.stored_snapshot_id, request_b, 0, ALTERNATE_MUSIC_SLOT, "E1"
    )
    assert lineage is not None
    assert lineage["pdm"]["observation_id"] == "pdm-observation:E1"
    assert lineage["pdm"]["map_version"] == ALTERNATE_MAP_VERSION
    assert lineage["pdm"]["crosswalk_version"] == ALTERNATE_CROSSWALK_VERSION
    assert lineage["pdm"]["observation_source_id"] == SOURCE_ID
    evidence = repo.get_snapshot_cell_evidence(
        tenant, v02.stored_snapshot_id, request_b, 0, ALTERNATE_MUSIC_SLOT
    )
    assert evidence is not None and {item["evidence_id"] for item in evidence} == {"E1", "E3"}
    assert repo.get_snapshot_cell_lineage(
        other_tenant, v02.stored_snapshot_id, request_b, 0, ALTERNATE_MUSIC_SLOT, "E1"
    ) is None
    assert repo.get_snapshot_cell_evidence(
        other_tenant, v02.stored_snapshot_id, request_b, 0, ALTERNATE_MUSIC_SLOT
    ) is None


def test_snapshot_lineage_unobserved_cell_and_read_delete_lock_order(
    repo: PostgresRepository,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    tenant = _tenant()
    request_a, request_b = _seed_alias(repo, tenant, "development"), _seed_alias(repo, tenant, "import-retry")
    repo.set_active_import_selection(tenant, [(request_a, 0), (request_b, 0)])
    empty_snapshot = seed_historical_selection(
        repo,
        tenant_id=tenant,
        start_date=date(2026, 1, 10),
        end_date=date(2026, 1, 10),
        timezone_name="UTC",
    )
    assert repo.get_snapshot_cell_lineage(
        tenant,
        empty_snapshot.stored_snapshot_id,
        request_b,
        0,
        "pdm:slot:fixture:preferences:music",
        "E1",
    ) is None

    populated_snapshot = seed_historical_selection(
        repo,
        tenant_id=tenant,
        start_date=date(2026, 1, 1),
        end_date=date(2026, 1, 2),
        timezone_name="Asia/Seoul",
    )
    args = (
        tenant,
        populated_snapshot.stored_snapshot_id,
        request_b,
        0,
        "pdm:slot:fixture:preferences:music",
        "E1",
    )
    lock_acquired, allow_reader_to_finish, delete_started = Event(), Event(), Event()
    first_call_guard = Lock()
    reader_paused = False
    original_lock = repository_module._lock_identities

    def gated_lock(connection, identities) -> None:
        nonlocal reader_paused
        original_lock(connection, identities)
        with first_call_guard:
            pause = current_thread().name.startswith("lineage_reader") and not reader_paused
            if pause:
                reader_paused = True
        if pause:
            lock_acquired.set()
            assert allow_reader_to_finish.wait(timeout=5)

    monkeypatch.setattr(repository_module, "_lock_identities", gated_lock)
    with ThreadPoolExecutor(max_workers=2, thread_name_prefix="lineage_reader") as workers:
        read = workers.submit(lambda: repo.get_snapshot_cell_lineage(*args))
        assert lock_acquired.wait(timeout=5)

        def delete_source() -> bool:
            delete_started.set()
            return repo.delete_source(tenant, SOURCE_ID, SOURCE_REVISION)

        deletion = workers.submit(delete_source)
        assert delete_started.wait(timeout=5)
        assert not deletion.done(), "source deletion must wait while lineage read holds the identity lock"
        allow_reader_to_finish.set()
        result = read.result(timeout=5)
        assert result is not None and result["evidence"]["evidence_id"] == "E1"
        assert deletion.result(timeout=5) is True

    assert repo.get_snapshot_cell_lineage(*args) is None
