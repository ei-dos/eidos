from __future__ import annotations

from dataclasses import replace
from datetime import date
import json
import os
from pathlib import Path
import subprocess
import sys
from uuid import uuid4

import pytest
from sqlalchemy import create_engine, text

from eidos.hlm import (
    CATALOG_VERSION,
    RESOLVER_VERSION,
    HLMResolution,
)
from eidos.hlm.resolver import CAREER_DATA_ENGINEERING, MUSIC_PREFERENCE
from eidos.moonphase.domain import SLOT_COORDINATES
from eidos.pipeline import (
    StoredProjectionUnavailable,
    _merge_shared_stored_projections,
    project_active_stored_pdm_selection,
    project_stored_pdm_request,
)
from eidos.pdm.crosswalk import (
    CAREER_DATA_ENGINEERING_SLOT,
    CROSSWALK_VERSION,
    MAP_VERSION,
    MUSIC_PREFERENCE_SLOT,
    OBSERVATION_RULE_VERSION,
)
from eidos.storage import PostgresRepository


ROOT = Path(__file__).resolve().parents[1]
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
    value = f"m4-pipeline-{uuid4()}"
    _TENANTS.add(value)
    return value


def _fixture_payload() -> bytes:
    return (ROOT / "tests/fixtures/m1_synthetic.json").read_bytes()


def _completed_request(
    repo: PostgresRepository, tenant: str, payload: bytes, *, intent: str = "development"
) -> str:
    request_id = f"m4-request-{uuid4()}"
    repo.prepare_request(tenant, request_id, [payload], import_intents=[intent])
    assert repo.process_request(tenant, request_id, [payload], import_intents=[intent]).status == "completed"
    return request_id


def _cli(tenant: str, *arguments: str, database_url: str) -> dict[str, object]:
    env = {
        **os.environ,
        "EIDOS_DATABASE_URL": database_url,
        "PYTHONPATH": str(ROOT / "src"),
    }
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "eidos",
            "--tenant-id",
            tenant,
            *arguments,
        ],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


def _project(database_url: str, tenant: str, request_id: str):
    return _cli(
        tenant,
        "--action",
        "project",
        "--request-id",
        request_id,
        "--item-order",
        "0",
        "--start-date",
        "2026-01-01",
        "--end-date",
        "2026-01-02",
        "--timezone",
        "Asia/Seoul",
        database_url=database_url,
    )


def _snapshot_read(database_url: str, tenant: str, request_id: str, snapshot_id: str):
    return _cli(
        tenant,
        "--action",
        "snapshot-read",
        "--request-id",
        request_id,
        "--item-order",
        "0",
        "--stored-snapshot-id",
        snapshot_id,
        database_url=database_url,
    )


def test_cli_projects_stored_fixture_replays_reads_and_blocks_deleted_request(
    repo: PostgresRepository, database_url: str
) -> None:
    tenant = _tenant()
    request_id = _completed_request(repo, tenant, _fixture_payload())

    first = _project(database_url, tenant, request_id)
    assert first["observation_count"] == 5
    assert first["membership_count"] == 4
    assert first["unassigned_count"] == 1
    assert first["project_replayed"] is False
    assert first["snapshot_replayed"] is False
    snapshot = first["snapshot"]
    assert snapshot["selection_version"] == "pdm-selection:m2-fixture:v0.1.0"
    assert snapshot["map_version"] == MAP_VERSION
    assert snapshot["crosswalk_version"] == CROSSWALK_VERSION
    assert snapshot["formula_version"] == "moonphase-formula:m2-fixture:v0.1.0"
    assert snapshot["geometry_version"] == "moonphase-geometry:m2-fixture:v0.1.0"
    assert snapshot["timezone_name"] == "Asia/Seoul"
    assert snapshot["start_utc"] == "2025-12-31T15:00:00Z"
    assert snapshot["end_utc"] == "2026-01-02T15:00:00Z"
    assert snapshot["active_cell_count"] == 2
    assert snapshot["unknown_time_observation_count"] == 1
    assert snapshot["unassigned_count"] == 1
    cells = {cell["slot_id"]: cell for cell in snapshot["cell_states"]}
    assert cells[MUSIC_PREFERENCE_SLOT] == {
        "slot_id": MUSIC_PREFERENCE_SLOT,
        "coordinates": list(SLOT_COORDINATES[MUSIC_PREFERENCE_SLOT]),
        "frequency": 2.0,
        "brightness": 0.6667,
        "observation_count": 2,
        "observation_ids": ["pdm-observation:E1", "pdm-observation:E3"],
    }
    assert cells[CAREER_DATA_ENGINEERING_SLOT] == {
        "slot_id": CAREER_DATA_ENGINEERING_SLOT,
        "coordinates": list(SLOT_COORDINATES[CAREER_DATA_ENGINEERING_SLOT]),
        "frequency": 1.0,
        "brightness": 0.5,
        "observation_count": 1,
        "observation_ids": ["pdm-observation:E2"],
    }

    imported = repo.get_request_import(tenant, request_id, 0)
    assert imported is not None
    import_id = imported["import"]["import_id"]
    projection = repo.get_pdm_projection(tenant, import_id)
    assert projection is not None
    by_evidence = {item.evidence_id: item for item in projection.observations}
    assert set(by_evidence) == {"E1", "E2", "E3", "E4", "E5"}
    assert all(item.observation_version == OBSERVATION_RULE_VERSION for item in by_evidence.values())
    for evidence_id, concept_id in (
        ("E1", MUSIC_PREFERENCE),
        ("E2", CAREER_DATA_ENGINEERING),
        ("E3", MUSIC_PREFERENCE),
        ("E5", MUSIC_PREFERENCE),
    ):
        resolution = by_evidence[evidence_id].hlm_resolution
        assert isinstance(resolution, HLMResolution)
        assert resolution.catalog_version == CATALOG_VERSION
        assert resolution.resolver_version == RESOLVER_VERSION
        assert resolution.decision == "mapped"
        assert resolution.concept_id == concept_id
        assert resolution.confidence is None
    assert isinstance(by_evidence["E4"].hlm_resolution, HLMResolution)
    assert by_evidence["E4"].hlm_resolution.decision == "abstain"
    assert by_evidence["E4"].hlm_resolution.concept_id is None
    assert by_evidence["E4"].hlm_resolution.candidate_ids == ()
    assert {item.observation_id: item.reason for item in projection.unassigned}["pdm-observation:E4"] == "ambiguous"
    assert by_evidence["E5"].source_time_state == "unknown"
    assert by_evidence["E5"].source_time_utc is None
    assert "pdm-observation:E5" not in {
        observation_id for cell in snapshot["cell_states"] for observation_id in cell["observation_ids"]
    }
    assert not any(item.evidence_id == "E6" for item in projection.observations)

    replay = _project(database_url, tenant, request_id)
    assert replay["project_replayed"] is True
    assert replay["snapshot_replayed"] is True
    assert replay["stored_snapshot_id"] == first["stored_snapshot_id"]
    assert replay["content_snapshot_id"] == first["content_snapshot_id"]
    assert replay["snapshot"] == snapshot

    readback = _snapshot_read(database_url, tenant, request_id, first["stored_snapshot_id"])
    assert readback["found"] is True
    assert readback["snapshot"] == snapshot
    assert repo.delete_request(tenant, request_id)
    stale = _snapshot_read(database_url, tenant, request_id, first["stored_snapshot_id"])
    assert stale == {"found": False, "snapshot": None}


def _pdm_storage_state(repo: PostgresRepository, tenant: str, import_id) -> tuple[object, ...]:
    with repo._engine.begin() as connection:
        connection.execute(
            text("SELECT set_config('eidos.tenant_id', :tenant, true)"), {"tenant": tenant}
        )
        refs = connection.execute(text(
            "SELECT observation_id,observation_row_id,evidence_id,hlm_resolution_id "
            "FROM eidos_pdm_import_observation_refs WHERE tenant_id=:tenant AND import_id=:import_id "
            "ORDER BY observation_id"
        ), {"tenant": tenant, "import_id": import_id}).mappings().all()
        memberships = connection.execute(text(
            "SELECT m.observation_row_id,m.slot_id,m.map_version,m.crosswalk_version,m.reason,m.weight "
            "FROM eidos_pdm_memberships m JOIN eidos_pdm_import_observation_refs r "
            "ON r.tenant_id=m.tenant_id AND r.observation_row_id=m.observation_row_id "
            "WHERE r.tenant_id=:tenant AND r.import_id=:import_id "
            "ORDER BY m.observation_row_id,m.map_version,m.crosswalk_version,m.slot_id"
        ), {"tenant": tenant, "import_id": import_id}).mappings().all()
        unassigned = connection.execute(text(
            "SELECT u.observation_row_id,u.map_version,u.crosswalk_version,u.reason "
            "FROM eidos_pdm_unassigned u JOIN eidos_pdm_import_observation_refs r "
            "ON r.tenant_id=u.tenant_id AND r.observation_row_id=u.observation_row_id "
            "WHERE r.tenant_id=:tenant AND r.import_id=:import_id "
            "ORDER BY u.observation_row_id,u.map_version,u.crosswalk_version"
        ), {"tenant": tenant, "import_id": import_id}).mappings().all()
    return (
        tuple(tuple(row.values()) for row in refs),
        len(refs),
        tuple(tuple(row.values()) for row in memberships),
        len(memberships),
        tuple(tuple(row.values()) for row in unassigned),
        len(unassigned),
    )


def test_date_range_projection_reads_stored_pdm_without_mutation(
    repo: PostgresRepository, database_url: str
) -> None:
    tenant = _tenant()
    request_id = _completed_request(repo, tenant, _fixture_payload())
    _project(database_url, tenant, request_id)
    stored = repo.get_request_import(tenant, request_id, 0)
    assert stored is not None
    import_id = stored["import"]["import_id"]
    before = _pdm_storage_state(repo, tenant, import_id)

    first = project_stored_pdm_request(
        repo,
        tenant_id=tenant,
        request_id=request_id,
        item_order=0,
        start_date=date(2026, 1, 1),
        end_date=date(2026, 1, 1),
        timezone_name="UTC",
    )
    assert first.replayed is False
    assert first.snapshot.start_utc.isoformat() == "2026-01-01T00:00:00+00:00"
    assert first.snapshot.end_utc.isoformat() == "2026-01-02T00:00:00+00:00"
    cells = {cell.slot_id: cell for cell in first.snapshot.cell_states}
    assert set(cells) == {MUSIC_PREFERENCE_SLOT, CAREER_DATA_ENGINEERING_SLOT}
    assert cells[MUSIC_PREFERENCE_SLOT].brightness == 0.5

    replay = project_stored_pdm_request(
        repo,
        tenant_id=tenant,
        request_id=request_id,
        item_order=0,
        start_date=date(2026, 1, 1),
        end_date=date(2026, 1, 1),
        timezone_name="UTC",
    )
    assert replay.replayed is True
    assert replay.stored_snapshot_id == first.stored_snapshot_id
    assert replay.snapshot == first.snapshot
    assert _pdm_storage_state(repo, tenant, import_id) == before


def test_date_range_projection_rejects_noncanonical_source_kind(
    repo: PostgresRepository, database_url: str
) -> None:
    tenant = _tenant()
    request_id = _completed_request(repo, tenant, _fixture_payload())
    _project(database_url, tenant, request_id)
    stored = repo.get_request_import(tenant, request_id, 0)
    assert stored is not None
    import_id = stored["import"]["import_id"]
    with repo._engine.begin() as connection:
        connection.execute(
            text("SELECT set_config('eidos.tenant_id', :tenant, true)"), {"tenant": tenant}
        )
        connection.execute(text(
            "UPDATE eidos_imports SET source_kind='synthetic_unapproved' "
            "WHERE tenant_id=:tenant AND import_id=:import_id"
        ), {"tenant": tenant, "import_id": import_id})

    with pytest.raises(StoredProjectionUnavailable):
        project_stored_pdm_request(
            repo,
            tenant_id=tenant,
            request_id=request_id,
            item_order=0,
            start_date=date(2026, 1, 1),
            end_date=date(2026, 1, 1),
            timezone_name="UTC",
        )


def test_other_valid_source_reusing_e1_abstains_without_losing_observation(
    repo: PostgresRepository, database_url: str
) -> None:
    tenant = _tenant()
    document = json.loads(_fixture_payload())
    document["source"]["source_id"] = "synthetic:other-conversation"
    document["source"]["revision"] = "1"
    request_id = _completed_request(
        repo, tenant, json.dumps(document, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    )

    result = _project(database_url, tenant, request_id)
    assert result["observation_count"] == 5
    assert result["membership_count"] == 0
    assert result["unassigned_count"] == 5
    imported = repo.get_request_import(tenant, request_id, 0)
    assert imported is not None
    projection = repo.get_pdm_projection(tenant, imported["import"]["import_id"])
    assert projection is not None
    e1 = next(item for item in projection.observations if item.evidence_id == "E1")
    assert e1.source_id == "synthetic:other-conversation"
    assert isinstance(e1.hlm_resolution, HLMResolution)
    assert e1.hlm_resolution.decision == "abstain"
    assert e1.hlm_resolution.concept_id is None
    assert e1.hlm_resolution.candidate_ids == ()
    assert e1.hlm_resolution.reason_code == "unsupported"
    assert projection.memberships == ()


def _active_projection(repo: PostgresRepository, tenant: str, start: date, end: date):
    return project_active_stored_pdm_selection(
        repo,
        tenant_id=tenant,
        start_date=start,
        end_date=end,
        timezone_name="Asia/Seoul",
    )


def test_active_selection_deduplicates_shared_pdm_replays_and_preserves_pdm(
    repo: PostgresRepository, database_url: str
) -> None:
    tenant = _tenant()
    payload = _fixture_payload()
    request_a = _completed_request(repo, tenant, payload, intent="development")
    request_b = _completed_request(repo, tenant, payload, intent="import-retry")
    _project(database_url, tenant, request_a)
    _project(database_url, tenant, request_b)
    imported_a = repo.get_request_import(tenant, request_a, 0)
    imported_b = repo.get_request_import(tenant, request_b, 0)
    assert imported_a is not None and imported_b is not None
    import_a = imported_a["import"]["import_id"]
    import_b = imported_b["import"]["import_id"]
    assert import_a != import_b
    before = (_pdm_storage_state(repo, tenant, import_a), _pdm_storage_state(repo, tenant, import_b))

    selected = repo.set_active_import_selection(tenant, [(request_a, 0), (request_b, 0)])
    selection_replay = repo.set_active_import_selection(tenant, [(request_b, 0), (request_a, 0)])
    assert selection_replay.replayed is True
    assert selection_replay.generation == selected.generation
    first = _active_projection(repo, tenant, date(2026, 1, 1), date(2026, 1, 2))
    assert first.replayed is False
    assert first.generation == selected.generation
    assert first.aliases == tuple(sorted((
        (request_a, 0, str(import_a)), (request_b, 0, str(import_b))
    )))
    with repo._engine.begin() as connection:
        connection.execute(
            text("SELECT set_config('eidos.tenant_id', :tenant, true)"), {"tenant": tenant}
        )
        snapshot_row = connection.execute(text(
            "SELECT active_selection_generation FROM eidos_moonphase_snapshots "
            "WHERE tenant_id=:tenant AND stored_snapshot_id=:snapshot_id"
        ), {"tenant": tenant, "snapshot_id": first.stored_snapshot_id}).one()
        snapshot_aliases = connection.execute(text(
            "SELECT request_id,item_order,import_id FROM eidos_moonphase_selection_refs "
            "WHERE tenant_id=:tenant AND stored_snapshot_id=:snapshot_id ORDER BY request_id,item_order"
        ), {"tenant": tenant, "snapshot_id": first.stored_snapshot_id}).all()
    assert snapshot_row.active_selection_generation == selected.generation
    assert tuple((row.request_id, row.item_order, str(row.import_id)) for row in snapshot_aliases) == first.aliases
    assert (first.observation_count, first.membership_count, first.unassigned_count) == (5, 4, 1)
    assert first.snapshot.unknown_time_observation_count == 1
    assert len(first.snapshot.unassigned) == 1
    assert first.snapshot.unassigned[0].observation_id == "pdm-observation:E4"
    cells = {cell.slot_id: cell for cell in first.snapshot.cell_states}
    assert cells[MUSIC_PREFERENCE_SLOT].frequency == 2.0
    assert cells[MUSIC_PREFERENCE_SLOT].brightness == 0.6667
    assert cells[MUSIC_PREFERENCE_SLOT].observation_ids == (
        "pdm-observation:E1", "pdm-observation:E3"
    )
    assert cells[CAREER_DATA_ENGINEERING_SLOT].frequency == 1.0
    assert cells[CAREER_DATA_ENGINEERING_SLOT].brightness == 0.5
    assert "pdm-observation:E5" not in {
        observation_id for cell in cells.values() for observation_id in cell.observation_ids
    }
    assert all(
        observation_id != "pdm-observation:E6"
        for cell in cells.values() for observation_id in cell.observation_ids
    )
    assert first.snapshot.map_version == MAP_VERSION
    assert first.snapshot.crosswalk_version == CROSSWALK_VERSION
    assert first.snapshot.observation_rule_versions == (OBSERVATION_RULE_VERSION,)
    for imported in (imported_a, imported_b):
        projection = repo.get_pdm_projection(tenant, imported["import"]["import_id"])
        assert projection is not None
        assert {item.evidence_id for item in projection.observations} == {"E1", "E2", "E3", "E4", "E5"}
        assert all(item.observation_version == OBSERVATION_RULE_VERSION for item in projection.observations)
        assert all(
            item.hlm_resolution is not None
            and item.hlm_resolution.catalog_version == CATALOG_VERSION
            and item.hlm_resolution.resolver_version == RESOLVER_VERSION
            and item.hlm_resolution.confidence is None
            for item in projection.observations
        )

    replay = _active_projection(repo, tenant, date(2026, 1, 1), date(2026, 1, 2))
    assert replay.replayed is True
    assert replay.generation == first.generation
    assert replay.stored_snapshot_id == first.stored_snapshot_id
    assert replay.snapshot == first.snapshot
    assert (_pdm_storage_state(repo, tenant, import_a), _pdm_storage_state(repo, tenant, import_b)) == before


def test_active_selection_delete_a_stales_snapshot_and_reprojects_b_then_last_delete_stales(
    repo: PostgresRepository, database_url: str
) -> None:
    tenant = _tenant()
    payload = _fixture_payload()
    request_a = _completed_request(repo, tenant, payload, intent="development")
    request_b = _completed_request(repo, tenant, payload, intent="import-retry")
    _project(database_url, tenant, request_a)
    _project(database_url, tenant, request_b)
    repo.set_active_import_selection(tenant, [(request_a, 0), (request_b, 0)])
    combined = _active_projection(repo, tenant, date(2026, 1, 1), date(2026, 1, 2))
    assert repo.get_snapshot_cell_evidence(
        tenant, combined.stored_snapshot_id, request_b, 0, MUSIC_PREFERENCE_SLOT
    )

    assert repo.delete_request(tenant, request_a)
    assert repo.get_moonphase_snapshot(tenant, combined.stored_snapshot_id, request_b, 0) is None
    assert repo.get_snapshot_cell_evidence(
        tenant, combined.stored_snapshot_id, request_b, 0, MUSIC_PREFERENCE_SLOT
    ) is None
    b_selection = repo.get_active_import_selection(tenant)
    assert b_selection is not None
    assert [(request_id, order) for request_id, order, _ in b_selection.aliases] == [(request_b, 0)]
    b_only = _active_projection(repo, tenant, date(2026, 1, 1), date(2026, 1, 2))
    assert b_only.generation == b_selection.generation
    assert (b_only.observation_count, b_only.membership_count, b_only.unassigned_count) == (5, 4, 1)
    assert {cell.slot_id: cell.brightness for cell in b_only.snapshot.cell_states} == {
        MUSIC_PREFERENCE_SLOT: 0.6667,
        CAREER_DATA_ENGINEERING_SLOT: 0.5,
    }

    assert repo.delete_source(tenant, "synthetic:canonical-conversation", "1")
    assert repo.get_moonphase_snapshot(tenant, b_only.stored_snapshot_id, request_b, 0) is None
    empty = repo.get_active_import_selection(tenant)
    assert empty is not None and empty.aliases == ()
    with pytest.raises(StoredProjectionUnavailable):
        _active_projection(repo, tenant, date(2026, 1, 1), date(2026, 1, 2))


def test_active_selection_is_tenant_scoped_and_rejects_conflicting_shared_lineage(
    repo: PostgresRepository, database_url: str
) -> None:
    tenant = _tenant()
    other_tenant = _tenant()
    request_id = _completed_request(repo, tenant, _fixture_payload())
    _project(database_url, tenant, request_id)
    stored = repo.get_request_import(tenant, request_id, 0)
    assert stored is not None
    import_id = stored["import"]["import_id"]
    projection = repo.get_pdm_projection(tenant, import_id)
    assert projection is not None
    conflicting_memberships = tuple(
        replace(row, slot_id="pdm:slot:fixture:conflict") if row.observation_id == "pdm-observation:E1" else row
        for row in projection.memberships
    )
    conflicting_projection = replace(projection, memberships=conflicting_memberships)
    with pytest.raises(StoredProjectionUnavailable):
        _merge_shared_stored_projections((projection, conflicting_projection))

    repo.set_active_import_selection(tenant, [(request_id, 0)])
    with pytest.raises(StoredProjectionUnavailable):
        _active_projection(repo, other_tenant, date(2026, 1, 1), date(2026, 1, 2))


def test_source_deletion_blocks_cli_snapshot_read(repo: PostgresRepository, database_url: str) -> None:
    tenant = _tenant()
    request_id = _completed_request(repo, tenant, _fixture_payload())
    result = _project(database_url, tenant, request_id)
    assert _snapshot_read(database_url, tenant, request_id, result["stored_snapshot_id"])["found"] is True

    assert repo.delete_source(tenant, "synthetic:canonical-conversation", "1")
    stale = _snapshot_read(database_url, tenant, request_id, result["stored_snapshot_id"])
    assert stale == {"found": False, "snapshot": None}
