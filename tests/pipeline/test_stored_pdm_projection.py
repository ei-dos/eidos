from __future__ import annotations

import json
import os
import subprocess
import sys
from copy import deepcopy
from dataclasses import replace
from datetime import date, datetime, timezone
from pathlib import Path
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
from eidos.pdm.crosswalk import (
    ALTERNATE_CROSSWALK_VERSION,
    ALTERNATE_MAP_VERSION,
    ALTERNATE_MUSIC_SLOT,
    CAREER_DATA_ENGINEERING_SLOT,
    CROSSWALK_VERSION,
    MAP_VERSION,
    MUSIC_PREFERENCE_SLOT,
    OBSERVATION_RULE_VERSION,
)
from eidos.storage.evidence import StoredProjectionUnavailable
from eidos.application.diagnostics.fixture_import import (
    _contract_selectors_by_digest,
)
from eidos.application.diagnostics.projection import (
    _merge_shared_stored_projections,
    _validate_selected_fixture_import,
    _validate_selected_fixture_item,
    project_active_stored_pdm_selection,
    project_stored_pdm_request,
    project_stored_request,
)
from eidos.application import import_native_exports
from eidos.storage import PostgresRepository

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
    value = f"m4-pipeline-{uuid4()}"
    _TENANTS.add(value)
    return value


def _fixture_payload() -> bytes:
    return (ROOT / "tests/fixtures/m1_synthetic.json").read_bytes()


def _overlap_fixture_payload() -> bytes:
    return (ROOT / "tests/fixtures/overlap_synthetic.json").read_bytes()


def _native_utterance_export(conversation_id: str, utterance: str) -> tuple[str, bytes]:
    file_id = f"e77-synthetic/{conversation_id}.json"
    message_id = f"{conversation_id}-user"
    node_id = f"node-{message_id}"
    document = [{
        "id": conversation_id,
        "create_time": 1767225600.0,
        "update_time": 1767225601.0,
        "current_node": node_id,
        "mapping": {
            "root": {"id": "root", "message": None, "parent": None, "children": [node_id]},
            node_id: {
                "id": node_id,
                "parent": "root",
                "children": [],
                "message": {
                    "id": message_id,
                    "author": {"role": "user"},
                    "create_time": 1767225600.0,
                    "content": {"content_type": "text", "parts": [utterance]},
                },
            },
        },
    }]
    return file_id, json.dumps(document, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


def _contract_selector_for_digest(payloads, source_digest: str) -> str | None:
    from hashlib import sha256
    for payload in payloads:
        if not isinstance(payload, bytes):
            continue
        if sha256(payload).hexdigest() != source_digest:
            continue
        try:
            document = json.loads(payload.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            return None
        return document.get("contract_version") if isinstance(document, dict) else None
    return None


def test_batched_quarantine_selector_matches_per_record_lookup():
    from hashlib import sha256

    payloads = [{"malformed": True}, b'{"contract_version":"m2"}', b"not json",
                b'{"contract_version":"m1"}']
    byte_payloads = [payload for payload in payloads if isinstance(payload, bytes)]
    digests = [sha256(payload).hexdigest() for payload in byte_payloads]
    expected = {digest: _contract_selector_for_digest(byte_payloads, digest) for digest in set(digests)}
    assert _contract_selectors_by_digest(payloads, digests) == expected


def test_selected_fixture_source_validation_requires_matching_alias_identity():
    from eidos.application.diagnostics.projection import (
        _FIXTURE_SOURCE_DIGESTS,
        _FIXTURE_SOURCE_ID,
        _FIXTURE_SOURCE_KIND,
    )

    item = {"item_status": "accepted", "import_id": "import-1", "source_id": _FIXTURE_SOURCE_ID,
            "source_revision": "1", "source_sha256": _FIXTURE_SOURCE_DIGESTS["1"]}
    stored = {"import": {"status": "accepted", "import_id": "import-1",
                         "source_kind": _FIXTURE_SOURCE_KIND, "source_id": item["source_id"],
                         "source_revision": item["source_revision"], "source_sha256": item["source_sha256"]}}
    _validate_selected_fixture_item(item)
    assert _validate_selected_fixture_item(item, expected_import_id="import-1") is None
    assert _validate_selected_fixture_import(item, stored, exact_import_id=True) is stored["import"]
    with pytest.raises(StoredProjectionUnavailable):
        _validate_selected_fixture_item(item, expected_import_id="other")
    numeric_item = {**item, "import_id": 1}
    numeric_stored = {"import": {**stored["import"], "import_id": "1"}}
    with pytest.raises(StoredProjectionUnavailable):
        _validate_selected_fixture_import(numeric_item, numeric_stored, exact_import_id=True)


def test_quarantine_selector_batch_matches_legacy_lookup_and_deduplicates_digests():
    payloads = [b'{"contract_version":"m2"}', b"not json", b'{"contract_version":"m2"}']
    digests = [__import__("hashlib").sha256(item).hexdigest() for item in payloads]
    expected = {digest: _contract_selector_for_digest(payloads, digest) for digest in set(digests)}
    actual = _contract_selectors_by_digest(payloads, digests)
    assert actual == expected
    assert len(actual) == 2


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


def test_native_utterance_evidence_flows_to_music_cell_abstention_and_deletion(
    repo: PostgresRepository,
) -> None:
    tenant = _tenant()
    request_id = f"e77-native-music-{uuid4()}"
    file_id, payload = _native_utterance_export("e77-conversation-music", "I enjoy listening to music.")
    native = import_native_exports(
        [(file_id, payload)], export_namespace="e77-approved-synthetic", tenant_id=tenant,
        request_id=request_id, repository=repo, import_intent="eidos-77-native-utterance",
    )
    assert native.request.status == "completed"
    evidence_id = "native-evidence:e77-conversation-music:e77-conversation-music-user:part:0"
    stored = repo.get_request_import(tenant, request_id, 0)
    assert stored is not None
    assert [row["evidence_id"] for row in stored["evidence"]] == [evidence_id]

    projection_result = project_stored_request(
        repo, tenant_id=tenant, request_id=request_id, item_order=0,
        start_date=date(2026, 1, 1), end_date=date(2026, 1, 2), timezone_name="Asia/Seoul",
    )
    projection = repo.get_pdm_projection(tenant, stored["import"]["import_id"])
    assert projection is not None
    observation = next(item for item in projection.observations if item.evidence_id == evidence_id)
    resolution = observation.hlm_resolution
    assert isinstance(resolution, HLMResolution)
    assert resolution.evidence_id == evidence_id
    assert resolution.decision == "mapped" and resolution.concept_id == MUSIC_PREFERENCE
    assert [(item.observation_id, item.slot_id) for item in projection.memberships] == [
        (f"pdm-observation:{evidence_id}", MUSIC_PREFERENCE_SLOT)
    ]
    assert projection_result.snapshot.active_cell_count == 1
    assert projection_result.snapshot.cell_states[0].slot_id == MUSIC_PREFERENCE_SLOT
    assert projection_result.snapshot.cell_states[0].observation_ids == (f"pdm-observation:{evidence_id}",)

    no_evidence_id = f"e77-no-evidence-{uuid4()}"
    no_evidence_file, no_evidence_payload = _native_utterance_export(no_evidence_id, "   ")
    import_native_exports(
        [(no_evidence_file, no_evidence_payload)], export_namespace="e77-approved-synthetic",
        tenant_id=tenant, request_id=f"{no_evidence_id}-request", repository=repo,
        import_intent="eidos-77-native-utterance",
    )
    empty = project_stored_request(
        repo, tenant_id=tenant, request_id=f"{no_evidence_id}-request", item_order=0,
        start_date=date(2026, 1, 1), end_date=date(2026, 1, 2), timezone_name="Asia/Seoul",
    )
    assert empty.observation_count == 0
    assert empty.snapshot.active_cell_count == 0 and empty.snapshot.cell_states == ()

    abstain_id = f"e77-unsupported-{uuid4()}"
    abstain_file, abstain_payload = _native_utterance_export(abstain_id, "I enjoy the moon.")
    import_native_exports(
        [(abstain_file, abstain_payload)], export_namespace="e77-approved-synthetic",
        tenant_id=tenant, request_id=f"{abstain_id}-request", repository=repo,
        import_intent="eidos-77-native-utterance",
    )
    abstained = project_stored_request(
        repo, tenant_id=tenant, request_id=f"{abstain_id}-request", item_order=0,
        start_date=date(2026, 1, 1), end_date=date(2026, 1, 2), timezone_name="Asia/Seoul",
    )
    abstained_import = repo.get_request_import(tenant, f"{abstain_id}-request", 0)
    assert abstained_import is not None
    abstained_projection = repo.get_pdm_projection(tenant, abstained_import["import"]["import_id"])
    assert abstained_projection is not None and len(abstained_projection.observations) == 1
    assert abstained_projection.observations[0].hlm_resolution.decision == "abstain"
    assert abstained.snapshot.active_cell_count == 0 and abstained.snapshot.cell_states == ()

    assert repo.delete_request_item(tenant, request_id, 0)
    assert repo.get_request_import(tenant, request_id, 0) is None
    with pytest.raises(ValueError, match="accepted request item"):
        project_stored_request(
            repo, tenant_id=tenant, request_id=request_id, item_order=0,
            start_date=date(2026, 1, 1), end_date=date(2026, 1, 2), timezone_name="Asia/Seoul",
        )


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


def _active_projection(
    repo: PostgresRepository,
    tenant: str,
    start: date,
    end: date,
    *,
    fixture_mode: str = "v0.1.0",
    timezone_name: str = "Asia/Seoul",
):
    return project_active_stored_pdm_selection(
        repo,
        tenant_id=tenant,
        start_date=start,
        end_date=end,
        timezone_name=timezone_name,
        fixture_mode=fixture_mode,
    )


def test_revision_two_partial_overlap_and_identical_full_export_are_aggregated_once(
    repo: PostgresRepository, database_url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    tenant = _tenant()
    full_payload = _fixture_payload()
    partial_payload = _overlap_fixture_payload()
    request_i1 = _completed_request(repo, tenant, full_payload)
    request_i1_copy = _completed_request(repo, tenant, full_payload, intent="import-retry")
    request_i2 = _completed_request(repo, tenant, partial_payload)
    replay = repo.process_request(tenant, request_i2, [partial_payload])
    assert replay.status == "completed" and replay.replayed is True

    for request_id in (request_i1, request_i1_copy, request_i2):
        _project(database_url, tenant, request_id)
    imported_i1 = repo.get_request_import(tenant, request_i1, 0)
    imported_copy = repo.get_request_import(tenant, request_i1_copy, 0)
    imported_i2 = repo.get_request_import(tenant, request_i2, 0)
    assert imported_i1 is not None and imported_copy is not None and imported_i2 is not None
    assert imported_i1["import"]["source_revision"] == imported_copy["import"]["source_revision"] == "1"
    assert imported_i2["import"]["source_revision"] == "2"
    assert imported_i1["import"]["import_id"] != imported_copy["import"]["import_id"]
    i1_e3 = imported_i1["evidence"][2]
    i2_e3 = imported_i2["evidence"][0]
    evidence_identity = (
        "evidence_id", "source_message_id", "source_role", "content_part_id", "start_offset",
        "end_offset", "exact_text", "text_sha256",
    )
    assert tuple(i2_e3[field] for field in evidence_identity) == tuple(
        i1_e3[field] for field in evidence_identity
    )
    assert i1_e3["import_id"] == imported_i1["import"]["import_id"]
    assert i2_e3["import_id"] == imported_i2["import"]["import_id"]
    i1_m2 = next(message for message in imported_i1["messages"] if message["source_message_id"] == "M2")
    i2_m2 = imported_i2["messages"][0]
    assert i2_m2["source_message_id"] == "M2"
    assert i2_m2["text_content"] == i1_m2["text_content"]

    # A separate intent creates a distinct full import but must not inflate the source count.
    repo.set_active_import_selection(tenant, [(request_i1, 0), (request_i1_copy, 0)])
    full_duplicate = _active_projection(
        repo, tenant, date(2026, 1, 1), date(2026, 1, 2), timezone_name="UTC"
    )
    assert (full_duplicate.observation_count, full_duplicate.membership_count,
            full_duplicate.unassigned_count) == (5, 4, 1)
    assert _active_projection(
        repo, tenant, date(2026, 1, 1), date(2026, 1, 2), timezone_name="UTC"
    ).stored_snapshot_id == full_duplicate.stored_snapshot_id

    combined_selection = repo.set_active_import_selection(tenant, [(request_i1, 0), (request_i2, 0)])
    combined = _active_projection(
        repo, tenant, date(2026, 1, 1), date(2026, 1, 2), timezone_name="UTC"
    )
    assert combined.generation == combined_selection.generation
    assert (combined.observation_count, combined.membership_count, combined.unassigned_count) == (5, 4, 1)
    assert combined.snapshot.unknown_time_observation_count == 1
    assert [row.observation_id for row in combined.snapshot.unassigned] == ["pdm-observation:E4"]
    cells = {cell.slot_id: cell for cell in combined.snapshot.cell_states}
    assert cells[MUSIC_PREFERENCE_SLOT].frequency == 2.0
    assert cells[MUSIC_PREFERENCE_SLOT].brightness == 0.6667
    assert cells[MUSIC_PREFERENCE_SLOT].observation_ids == ("pdm-observation:E1", "pdm-observation:E3")
    assert cells[CAREER_DATA_ENGINEERING_SLOT].frequency == 1.0
    assert cells[CAREER_DATA_ENGINEERING_SLOT].brightness == 0.5
    assert combined.snapshot.map_version == MAP_VERSION
    assert combined.snapshot.crosswalk_version == CROSSWALK_VERSION

    i1_projection = repo.get_pdm_projection(tenant, imported_i1["import"]["import_id"])
    i2_projection = repo.get_pdm_projection(tenant, imported_i2["import"]["import_id"])
    assert i1_projection is not None and i2_projection is not None
    assert {item.evidence_id for item in i1_projection.observations} == {"E1", "E2", "E3", "E4", "E5"}
    assert {item.evidence_id for item in i2_projection.observations} == {"E3"}
    assert i1_projection.observations[2].source_revision == "1"
    assert i2_projection.observations[0].source_revision == "2"
    assert "E3" in {row[2] for row in _pdm_storage_state(repo, tenant, imported_i1["import"]["import_id"])[0]}
    assert "E3" in {row[2] for row in _pdm_storage_state(repo, tenant, imported_i2["import"]["import_id"])[0]}

    alternate = _active_projection(
        repo, tenant, date(2026, 1, 1), date(2026, 1, 2),
        fixture_mode="v0.2.0", timezone_name="UTC",
    )
    assert (alternate.observation_count, alternate.membership_count, alternate.unassigned_count) == (5, 4, 1)
    alternate_cells = {cell.slot_id: cell for cell in alternate.snapshot.cell_states}
    assert alternate_cells[ALTERNATE_MUSIC_SLOT].frequency == 2.0
    assert alternate_cells[ALTERNATE_MUSIC_SLOT].brightness == 0.6667
    assert alternate_cells[CAREER_DATA_ENGINEERING_SLOT].brightness == 0.5
    assert alternate.snapshot.map_version == ALTERNATE_MAP_VERSION
    assert alternate.snapshot.crosswalk_version == ALTERNATE_CROSSWALK_VERSION

    # A changed persisted full-message fingerprint fails before aggregation.
    original_get_import = repo.get_request_import
    stored_i1 = original_get_import(tenant, request_i1, 0)
    stored_i2 = original_get_import(tenant, request_i2, 0)
    assert stored_i1 is not None and stored_i2 is not None
    variants = ("text", "role", "time", "part_id", "part_type", "offset", "digest", "source")
    for variant in variants:
        altered = deepcopy(stored_i2)
        if variant == "text":
            altered["messages"][0]["text_content"] += " altered remainder"
        elif variant == "role":
            altered["messages"][0]["role"] = "assistant"
        elif variant == "time":
            altered["messages"][0]["source_time_original"] = "2026-01-02T09:01:00Z"
        elif variant == "part_id":
            altered["messages"][0]["content_part_id"] = "M2-P2"
        elif variant == "part_type":
            altered["messages"][0]["part_type"] = "markdown"
        elif variant == "offset":
            altered["evidence"][0]["start_offset"] = 1
        elif variant == "digest":
            altered["evidence"][0]["text_sha256"] = "0" * 64
        else:
            altered["import"]["source_id"] = "synthetic:other-source"
        monkeypatch.setattr(
            repo, "get_request_import",
            lambda _tenant, request_id, _order, *, _original=original_get_import,
                   _altered=altered, _variant=variant:
                _altered if request_id == request_i2 else _original(_tenant, request_id, _order),
        )
        with pytest.raises(StoredProjectionUnavailable):
            _active_projection(repo, tenant, date(2026, 1, 1), date(2026, 1, 2), timezone_name="UTC")
    monkeypatch.setattr(repo, "get_request_import", original_get_import)

    # Excluding revision 1 makes its old snapshot stale and leaves only I2's E3.
    i2_only_selection = repo.set_active_import_selection(tenant, [(request_i2, 0)])
    assert repo.get_moonphase_snapshot(tenant, combined.stored_snapshot_id, request_i2, 0) is None
    assert repo.get_snapshot_cell_evidence(
        tenant, combined.stored_snapshot_id, request_i2, 0, MUSIC_PREFERENCE_SLOT
    ) is None
    i2_only = _active_projection(
        repo, tenant, date(2026, 1, 1), date(2026, 1, 2), timezone_name="UTC"
    )
    assert i2_only.generation == i2_only_selection.generation
    assert (i2_only.observation_count, i2_only.membership_count, i2_only.unassigned_count) == (1, 1, 0)
    assert i2_only.snapshot.unknown_time_observation_count == 0
    assert len(i2_only.snapshot.cell_states) == 1
    assert i2_only.snapshot.cell_states[0].slot_id == MUSIC_PREFERENCE_SLOT
    assert i2_only.snapshot.cell_states[0].frequency == 1.0
    assert i2_only.snapshot.cell_states[0].brightness == 0.5

    # Reinclude I1, then delete its request while preserving I2's source lineage.
    reinclude = repo.set_active_import_selection(tenant, [(request_i1, 0), (request_i2, 0)])
    assert reinclude.generation == i2_only_selection.generation + 1
    assert repo.get_moonphase_snapshot(tenant, i2_only.stored_snapshot_id, request_i2, 0) is None
    reincluded = _active_projection(
        repo, tenant, date(2026, 1, 1), date(2026, 1, 2), timezone_name="UTC"
    )
    assert (reincluded.observation_count, reincluded.membership_count, reincluded.unassigned_count) == (5, 4, 1)
    assert reincluded.snapshot.unknown_time_observation_count == 1
    assert repo.delete_request(tenant, request_i1)
    current = repo.get_active_import_selection(tenant)
    assert current is not None and [(row[0], row[1]) for row in current.aliases] == [(request_i2, 0)]
    assert repo.get_moonphase_snapshot(tenant, reincluded.stored_snapshot_id, request_i2, 0) is None
    assert repo.get_snapshot_cell_evidence(
        tenant, reincluded.stored_snapshot_id, request_i2, 0, MUSIC_PREFERENCE_SLOT
    ) is None
    after_i1_delete = _active_projection(
        repo, tenant, date(2026, 1, 1), date(2026, 1, 2), timezone_name="UTC"
    )
    assert (after_i1_delete.observation_count, after_i1_delete.membership_count,
            after_i1_delete.unassigned_count) == (1, 1, 0)
    assert after_i1_delete.snapshot.unknown_time_observation_count == 0
    assert after_i1_delete.snapshot.cell_states[0].frequency == 1.0
    assert after_i1_delete.snapshot.cell_states[0].brightness == 0.5

    assert repo.delete_request(tenant, request_i2)
    assert repo.delete_source(tenant, "synthetic:canonical-conversation", "2")
    assert repo.get_moonphase_snapshot(tenant, after_i1_delete.stored_snapshot_id, request_i2, 0) is None
    empty = repo.get_active_import_selection(tenant)
    assert empty is not None and empty.aliases == ()
    assert repo.get_moonphase_snapshot(tenant, combined.stored_snapshot_id, request_i1, 0) is None
    with pytest.raises(StoredProjectionUnavailable):
        _active_projection(repo, tenant, date(2026, 1, 1), date(2026, 1, 2), timezone_name="UTC")

    # Exercise the unchanged-revision conflict only after all canonical I1/I2 reads/deletes.
    changed_document = json.loads(full_payload)
    changed_document["messages"][1]["content_parts"][0]["text"] += " (changed body)"
    changed_payload = json.dumps(changed_document, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    changed_request = f"m8-changed-revision-{uuid4()}"
    prepared_conflict = repo.prepare_request(tenant, changed_request, [changed_payload])
    changed_result = repo.process_request(tenant, changed_request, [changed_payload])
    assert prepared_conflict.status == "received"
    assert changed_result.status == "quarantined"
    changed_item = repo.get_request(tenant, changed_request)["items"][0]
    assert changed_item["source_revision"] == "1" and changed_item["item_status"] == "quarantined"
    assert changed_item["quarantine_reason"] == "conflicting source identity digest"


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
    first = _active_projection(
        repo, tenant, date(2026, 1, 1), date(2026, 1, 2), timezone_name="UTC"
    )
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

    replay = _active_projection(
        repo, tenant, date(2026, 1, 1), date(2026, 1, 2), timezone_name="UTC"
    )
    assert replay.replayed is True
    assert replay.generation == first.generation
    assert replay.stored_snapshot_id == first.stored_snapshot_id
    assert replay.snapshot == first.snapshot
    assert (_pdm_storage_state(repo, tenant, import_a), _pdm_storage_state(repo, tenant, import_b)) == before

    before_remap = (_pdm_storage_state(repo, tenant, import_a), _pdm_storage_state(repo, tenant, import_b))
    v01_projections = tuple(repo.get_pdm_projection(tenant, import_id) for import_id in (import_a, import_b))
    assert all(projection is not None for projection in v01_projections)
    alternate = _active_projection(
        repo, tenant, date(2026, 1, 1), date(2026, 1, 2), fixture_mode="v0.2.0", timezone_name="UTC"
    )
    after_first_remap = (_pdm_storage_state(repo, tenant, import_a), _pdm_storage_state(repo, tenant, import_b))
    assert alternate.stored_snapshot_id != first.stored_snapshot_id
    assert alternate.generation == first.generation
    assert alternate.aliases == first.aliases
    assert repo.get_moonphase_snapshot(
        tenant, first.stored_snapshot_id, request_a, 0
    ) == first.snapshot
    assert repo.get_snapshot_cell_lineage(
        tenant, first.stored_snapshot_id, request_b, 0, MUSIC_PREFERENCE_SLOT, "E1"
    ) is not None
    assert len(repo.get_snapshot_cell_evidence(
        tenant, first.stored_snapshot_id, request_b, 0, MUSIC_PREFERENCE_SLOT
    )) == 2
    assert repo.get_moonphase_snapshot(
        tenant, alternate.stored_snapshot_id, request_b, 0
    ) == alternate.snapshot
    assert (alternate.observation_count, alternate.membership_count, alternate.unassigned_count) == (5, 4, 1)
    assert alternate.snapshot.unknown_time_observation_count == 1
    assert [item.observation_id for item in alternate.snapshot.unassigned] == ["pdm-observation:E4"]
    alternate_cells = {cell.slot_id: cell for cell in alternate.snapshot.cell_states}
    assert set(alternate_cells) == {ALTERNATE_MUSIC_SLOT, CAREER_DATA_ENGINEERING_SLOT}
    assert alternate_cells[ALTERNATE_MUSIC_SLOT].frequency == 2.0
    assert alternate_cells[ALTERNATE_MUSIC_SLOT].brightness == 0.6667
    assert alternate_cells[ALTERNATE_MUSIC_SLOT].observation_ids == (
        "pdm-observation:E1", "pdm-observation:E3"
    )
    assert alternate_cells[CAREER_DATA_ENGINEERING_SLOT].frequency == 1.0
    assert alternate_cells[CAREER_DATA_ENGINEERING_SLOT].brightness == 0.5
    assert alternate.snapshot.map_version == ALTERNATE_MAP_VERSION
    assert alternate.snapshot.crosswalk_version == ALTERNATE_CROSSWALK_VERSION
    assert alternate.snapshot.start_utc == datetime(2026, 1, 1, tzinfo=timezone.utc)
    assert alternate.snapshot.end_utc == datetime(2026, 1, 3, tzinfo=timezone.utc)
    assert alternate.snapshot.timezone_name == "UTC"
    assert repo.get_snapshot_cell_lineage(
        tenant, alternate.stored_snapshot_id, request_b, 0, ALTERNATE_MUSIC_SLOT, "E1"
    )["pdm"]["map_version"] == ALTERNATE_MAP_VERSION
    assert repo.get_snapshot_cell_lineage(
        tenant, first.stored_snapshot_id, request_b, 0, ALTERNATE_MUSIC_SLOT, "E1"
    ) is None
    assert len(repo.get_snapshot_cell_evidence(
        tenant, alternate.stored_snapshot_id, request_b, 0, ALTERNATE_MUSIC_SLOT
    )) == 2
    assert repo.get_snapshot_cell_evidence(
        tenant, first.stored_snapshot_id, request_b, 0, ALTERNATE_MUSIC_SLOT
    ) is None

    alternate_replay = _active_projection(
        repo, tenant, date(2026, 1, 1), date(2026, 1, 2), fixture_mode="v0.2.0", timezone_name="UTC"
    )
    assert alternate_replay.replayed is True
    assert alternate_replay.stored_snapshot_id == alternate.stored_snapshot_id
    assert alternate_replay.snapshot == alternate.snapshot
    after_remap = (_pdm_storage_state(repo, tenant, import_a), _pdm_storage_state(repo, tenant, import_b))
    assert after_remap == after_first_remap
    assert after_remap != before
    for old_state, new_state in zip(before_remap, after_remap, strict=True):
        assert old_state[0] == new_state[0], "remap must keep observation IDs and row identities"
        assert set(old_state[2]).issubset(set(new_state[2]))
        assert set(old_state[4]).issubset(set(new_state[4]))
    for import_id in (import_a, import_b):
        assert repo.get_pdm_projection(tenant, import_id) is not None
        assert repo.get_pdm_projection(
            tenant, import_id,
            map_version=ALTERNATE_MAP_VERSION,
            crosswalk_version=ALTERNATE_CROSSWALK_VERSION,
        ) is not None
    assert tuple(repo.get_pdm_projection(tenant, import_id) for import_id in (import_a, import_b)) == v01_projections

    excluded = repo.set_active_import_selection(tenant, [(request_b, 0)])
    assert excluded.generation == first.generation + 1
    assert repo.get_moonphase_snapshot(tenant, alternate.stored_snapshot_id, request_b, 0) is None
    assert repo.get_snapshot_cell_evidence(
        tenant, alternate.stored_snapshot_id, request_b, 0, ALTERNATE_MUSIC_SLOT
    ) is None
    assert repo.get_snapshot_cell_lineage(
        tenant, alternate.stored_snapshot_id, request_b, 0, ALTERNATE_MUSIC_SLOT, "E1"
    ) is None

    reselected = repo.set_active_import_selection(tenant, [(request_a, 0), (request_b, 0)])
    assert reselected.generation == excluded.generation + 1
    assert repo.get_snapshot_cell_lineage(
        tenant, alternate.stored_snapshot_id, request_b, 0, ALTERNATE_MUSIC_SLOT, "E1"
    ) is None
    reprojected = _active_projection(
        repo, tenant, date(2026, 1, 1), date(2026, 1, 2), fixture_mode="v0.2.0", timezone_name="UTC"
    )
    assert reprojected.generation == reselected.generation
    assert reprojected.stored_snapshot_id != alternate.stored_snapshot_id
    assert (reprojected.observation_count, reprojected.membership_count, reprojected.unassigned_count) == (5, 4, 1)
    assert reprojected.snapshot.cell_states == alternate.snapshot.cell_states
    assert repo.delete_source(tenant, "synthetic:canonical-conversation", "1")
    assert repo.get_moonphase_snapshot(tenant, reprojected.stored_snapshot_id, request_b, 0) is None
    assert repo.get_snapshot_cell_evidence(
        tenant, reprojected.stored_snapshot_id, request_b, 0, ALTERNATE_MUSIC_SLOT
    ) is None
    assert repo.get_snapshot_cell_lineage(
        tenant, reprojected.stored_snapshot_id, request_b, 0, ALTERNATE_MUSIC_SLOT, "E1"
    ) is None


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
