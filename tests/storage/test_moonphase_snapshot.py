from __future__ import annotations

import hashlib
import json
import os
import sys
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path
from threading import Barrier
from uuid import uuid4

import pytest
from sqlalchemy import create_engine, text

from eidos.hlm import resolve_fixture_candidate
from eidos.hlm.embedding import MODEL_REVISION
from eidos.hlm.resolver import EvidenceContext, resolve_control_preference
from eidos.ingestion import parse_document
from eidos.moonphase import aggregate_fixture
from eidos.moonphase.aggregate import aggregate_approved
from eidos.pdm import observation_from_evidence
from eidos.pdm.approved_bridge import (
    APPROVED_MEANING_ID,
    BRIDGE_CROSSWALK_VERSION,
    BRIDGE_OBSERVATION_VERSION,
    ApprovedMeaningHit,
    VerifiedEvidenceEligibility,
    project_approved_control_preference,
)
from eidos.pdm.crosswalk import (
    ALTERNATE_CROSSWALK_VERSION,
    ALTERNATE_MAP_VERSION,
    CROSSWALK_VERSION,
    MAP_VERSION,
    OBSERVATION_RULE_VERSION,
    project_fixture_crosswalk,
)
from eidos.pdm.meaning_catalog import load_approved_catalog
from eidos.storage.repository import PostgresRepository

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests/environment"))
from db_guard import read_env_file, validate_config  # noqa: E402


@pytest.fixture(scope="session")
def engine():
    values = read_env_file(ROOT / ".env")
    validate_config(values)
    url = os.environ.get("DATABASE_URL", values["EIDOS_DATABASE_URL"])
    validate_config({**values, "EIDOS_DATABASE_URL": url})
    created = create_engine(url, pool_pre_ping=True)
    yield created
    created.dispose()


@pytest.fixture
def tenant(engine):
    value = f"snapshot-test-{uuid4()}"
    yield value
    with engine.begin() as connection:
        connection.execute(text("SELECT set_config('eidos.tenant_id',:tenant,true)"), {"tenant": value})
        for table in (
            "eidos_moonphase_snapshots", "eidos_import_request_items", "eidos_import_requests",
            "eidos_pdm_memberships", "eidos_pdm_unassigned", "eidos_pdm_import_observation_refs",
            "eidos_pdm_observations", "eidos_parser_quarantine_records", "eidos_imports",
            "eidos_source_identity_fences",
        ):
            connection.execute(text(f"DELETE FROM {table} WHERE tenant_id=:tenant"), {"tenant": value})


@pytest.fixture
def repo(engine):
    return PostgresRepository(engine)


def _payload() -> bytes:
    return (ROOT / "tests/fixtures/m1_synthetic.json").read_bytes()


def _snapshot_and_import(repo: PostgresRepository, tenant: str, request_ids: tuple[str, ...]):
    payload = _payload()
    conversation = parse_document(payload)
    messages = {message.source_message_id: message for message in conversation.messages}
    observations = tuple(
        observation for span in conversation.evidence_spans
        if (observation := observation_from_evidence(
            messages[span.source_message_id], span,
            resolver=resolve_fixture_candidate, observation_id=f"pdm-observation:{span.evidence_id}", observation_type="direct_user",
            observation_version=OBSERVATION_RULE_VERSION,
            source_id=conversation.provenance.source_id, source_revision=conversation.provenance.source_revision,
        )) is not None
    )
    projection = project_fixture_crosswalk(observations)
    import_ids = []
    for request_id in request_ids:
        repo.prepare_request(tenant, request_id, [payload])
        assert repo.process_request(tenant, request_id, [payload]).status == "completed"
        imported = repo.get_request_import(tenant, request_id, 0)
        assert imported is not None
        import_ids.append(imported["import"]["import_id"])
    assert len(set(import_ids)) == 1
    repo.persist_pdm_projection(tenant, import_ids[0], projection,
                                map_version=MAP_VERSION, crosswalk_version=CROSSWALK_VERSION)
    snapshot = aggregate_fixture(
        projection.observations, projection.memberships, projection.unassigned,
        selection_version="pdm-selection:m2-fixture:v0.1.0",
        start_utc=datetime(2026, 1, 1, tzinfo=timezone.utc),
        end_utc=datetime(2026, 1, 3, tzinfo=timezone.utc),
    )
    return snapshot, import_ids[0]


def _approved_snapshot_and_import(repo: PostgresRepository, tenant: str, request_id: str):
    text_value = "저는 음량을 조절할 수 있어서 이 환경이 좋아요."
    source_id = f"synthetic:e92-approved-snapshot:{uuid4()}"
    source_message_id = "approved-message-1"
    content_part_id = "approved-part-1"
    evidence_id = "approved-evidence-1"
    payload_data = json.loads(_payload())
    payload_data["conversation_id"] = "approved-conversation-1"
    payload_data["source"].update({"source_id": source_id, "revision": "r1",
                                   "locator": "tests/storage/synthetic-approved-snapshot.json"})
    payload_data["messages"] = [{
        "source_message_id": source_message_id, "order": 0, "role": "user",
        "locator": "approved-conversation-1/approved-message-1",
        "source_time": "2026-01-01T12:00:00Z", "source_time_zone": "UTC",
        "content_parts": [{"content_part_id": content_part_id, "type": "text", "text": text_value}],
    }]
    payload_data["evidence_spans"] = [{
        "evidence_id": evidence_id, "source_message_id": source_message_id,
        "content_part_id": content_part_id, "start": 0, "end": len(text_value),
        "text": text_value, "sha256_utf8": hashlib.sha256(text_value.encode()).hexdigest(),
    }]
    payload = json.dumps(payload_data, ensure_ascii=False).encode()
    conversation = parse_document(payload)
    repo.prepare_request(tenant, request_id, [payload])
    assert repo.process_request(tenant, request_id, [payload]).status == "completed"
    imported = repo.get_request_import(tenant, request_id, 0)
    assert imported is not None
    import_id = imported["import"]["import_id"]
    message = conversation.messages[0]
    span = conversation.evidence_spans[0]
    resolution = resolve_control_preference(
        evidence_id, text_value, EvidenceContext(speaker="user", observation_type="direct_user"),
    )
    observation = observation_from_evidence(
        message, span, observation_id="approved-observation-1", observation_type="direct_user",
        observation_version=BRIDGE_OBSERVATION_VERSION, source_id=source_id, source_revision="r1",
        resolver=None, precomputed_resolution=resolution,
    )
    approved = load_approved_catalog(ROOT / "docs/ontology/base-meanings")
    meaning = next(item for item in approved.meanings if item.production_id == APPROVED_MEANING_ID)
    hit = ApprovedMeaningHit(
        observation.observation_id, observation.evidence_id, meaning.production_id,
        meaning.definition_sha256, approved.map_version, MODEL_REVISION, 0.87, "candidate",
    )
    eligibility = VerifiedEvidenceEligibility(
        observation.observation_id, observation.evidence_id, observation.source_id,
        observation.source_revision, observation.source_message_id, observation.content_part_id,
        observation.evidence_start, observation.evidence_end, observation.evidence_sha256_utf8,
        rights_current=True, selection_current=True,
    )
    projection = project_approved_control_preference(
        (observation,), approved, candidates={observation.observation_id: hit},
        eligibility={observation.observation_id: eligibility},
    )
    assert len(projection.memberships) == 1
    repo.persist_pdm_projection(
        tenant, import_id, projection, map_version=approved.map_version,
        crosswalk_version=BRIDGE_CROSSWALK_VERSION,
    )
    selection = repo.set_active_import_selection(tenant, [(request_id, 0)])
    snapshot = aggregate_approved(
        projection.observations, projection.memberships, projection.unassigned,
        selection_version=f"synthetic-approved-selection:{selection.generation}",
        start_utc=datetime(2026, 1, 1, tzinfo=timezone.utc),
        end_utc=datetime(2026, 1, 2, tzinfo=timezone.utc), timezone_name="UTC",
    )
    return snapshot, evidence_id


def test_roundtrip_replay_selected_aliases_and_tenant_isolation(repo, tenant) -> None:
    a, b = f"snapshot-a-{uuid4()}", f"snapshot-b-{uuid4()}"
    snapshot, _ = _snapshot_and_import(repo, tenant, (a, b))
    first = repo.persist_moonphase_snapshot(tenant, snapshot, [(a, 0)])
    repeat = repo.persist_moonphase_snapshot(tenant, snapshot, [(a, 0)])
    second = repo.persist_moonphase_snapshot(tenant, snapshot, [(b, 0)])
    overlap = repo.persist_moonphase_snapshot(tenant, snapshot, [(a, 0), (b, 0)])
    assert first.replayed is False and repeat.replayed is True
    assert first.stored_snapshot_id == repeat.stored_snapshot_id
    assert len({first.stored_snapshot_id, second.stored_snapshot_id, overlap.stored_snapshot_id}) == 3
    assert repo.get_moonphase_snapshot(tenant, first.stored_snapshot_id, a, 0) == snapshot
    assert repo.get_moonphase_snapshot(tenant, second.stored_snapshot_id, b, 0) == snapshot
    assert repo.get_moonphase_snapshot(tenant, overlap.stored_snapshot_id, b, 0) == snapshot
    assert repo.get_moonphase_snapshot(tenant, first.stored_snapshot_id, b, 0) is None
    assert repo.get_moonphase_snapshot(f"other-{uuid4()}", first.stored_snapshot_id, a, 0) is None

    changed_cell = replace(snapshot.cell_states[0], brightness=0.4)
    changed = replace(snapshot, cell_states=(changed_cell, *snapshot.cell_states[1:]))
    changed_result = repo.persist_moonphase_snapshot(tenant, changed, [(a, 0)])
    assert changed_result.stored_snapshot_id != first.stored_snapshot_id
    assert repo.get_moonphase_snapshot(tenant, changed_result.stored_snapshot_id, a, 0) == changed
    assert repo.get_moonphase_snapshot(tenant, first.stored_snapshot_id, a, 0) == snapshot

    assert repo.delete_request(tenant, a)
    assert repo.get_moonphase_snapshot(tenant, first.stored_snapshot_id, a, 0) is None
    assert repo.get_moonphase_snapshot(tenant, overlap.stored_snapshot_id, b, 0) is None
    assert repo.get_moonphase_snapshot(tenant, second.stored_snapshot_id, b, 0) == snapshot


def test_approved_geometry_snapshot_roundtrip_evidence_lineage_and_fences(repo, tenant):
    request_id = f"approved-snapshot-{uuid4()}"
    snapshot, evidence_id = _approved_snapshot_and_import(repo, tenant, request_id)
    assert snapshot.map_version != MAP_VERSION
    cell, = snapshot.cell_states
    assert cell.evidence_ids == (evidence_id,)

    first = repo.persist_moonphase_snapshot(tenant, snapshot, [(request_id, 0)])
    replay = repo.persist_moonphase_snapshot(tenant, snapshot, [(request_id, 0)])
    assert first.replayed is False and replay.replayed is True
    assert first.stored_snapshot_id == replay.stored_snapshot_id
    restored = repo.get_moonphase_snapshot(tenant, first.stored_snapshot_id, request_id, 0)
    assert restored == snapshot
    evidence = repo.get_snapshot_cell_evidence(
        tenant, first.stored_snapshot_id, request_id, 0, cell.slot_id,
    )
    assert evidence is not None and [item["evidence_id"] for item in evidence] == [evidence_id]
    lineage = repo.get_snapshot_cell_lineage(
        tenant, first.stored_snapshot_id, request_id, 0, cell.slot_id, evidence_id,
    )
    assert lineage is not None and lineage["snapshot"]["map_version"] == snapshot.map_version
    assert lineage["evidence"] == {
        "evidence_id": evidence_id,
        "content_part_id": "approved-part-1",
        "start_offset": 0,
        "end_offset": len("저는 음량을 조절할 수 있어서 이 환경이 좋아요."),
        "text_sha256": hashlib.sha256("저는 음량을 조절할 수 있어서 이 환경이 좋아요.".encode()).hexdigest(),
    }
    assert repo.get_moonphase_snapshot(
        f"other-tenant-{uuid4()}", first.stored_snapshot_id, request_id, 0,
    ) is None
    assert repo.delete_request(tenant, request_id)
    assert repo.get_moonphase_snapshot(tenant, first.stored_snapshot_id, request_id, 0) is None


def test_v02_snapshot_is_versioned_and_does_not_replace_v01_snapshot(repo, tenant) -> None:
    request_id = f"snapshot-version-{uuid4()}"
    v01_snapshot, import_id = _snapshot_and_import(repo, tenant, (request_id,))
    v01 = repo.persist_moonphase_snapshot(tenant, v01_snapshot, [(request_id, 0)])
    stored_v01 = repo.get_pdm_projection(tenant, import_id)
    assert stored_v01 is not None

    v02_projection = project_fixture_crosswalk(stored_v01.observations, fixture_mode="v0.2.0")
    repo.persist_pdm_projection(
        tenant,
        import_id,
        v02_projection,
        map_version=ALTERNATE_MAP_VERSION,
        crosswalk_version=ALTERNATE_CROSSWALK_VERSION,
    )
    v02_snapshot = aggregate_fixture(
        v02_projection.observations,
        v02_projection.memberships,
        v02_projection.unassigned,
        selection_version="pdm-selection:m2-fixture:v0.1.0",
        start_utc=datetime(2026, 1, 1, tzinfo=timezone.utc),
        end_utc=datetime(2026, 1, 3, tzinfo=timezone.utc),
        fixture_mode="v0.2.0",
    )
    v02 = repo.persist_moonphase_snapshot(tenant, v02_snapshot, [(request_id, 0)])
    assert v02.stored_snapshot_id != v01.stored_snapshot_id
    assert repo.get_moonphase_snapshot(tenant, v01.stored_snapshot_id, request_id, 0) == v01_snapshot
    assert repo.get_moonphase_snapshot(tenant, v02.stored_snapshot_id, request_id, 0) == v02_snapshot
    replay = repo.persist_moonphase_snapshot(tenant, v02_snapshot, [(request_id, 0)])
    assert replay.stored_snapshot_id == v02.stored_snapshot_id
    assert replay.replayed is True


def test_source_delete_invalidates_every_selected_alias(repo, engine, tenant) -> None:
    a, b = f"source-a-{uuid4()}", f"source-b-{uuid4()}"
    snapshot, _ = _snapshot_and_import(repo, tenant, (a, b))
    stored_a = repo.persist_moonphase_snapshot(tenant, snapshot, [(a, 0)]).stored_snapshot_id
    stored_b = repo.persist_moonphase_snapshot(tenant, snapshot, [(b, 0)]).stored_snapshot_id
    assert repo.delete_source(tenant, "synthetic:canonical-conversation", "1")
    assert repo.get_moonphase_snapshot(tenant, stored_a, a, 0) is None
    assert repo.get_moonphase_snapshot(tenant, stored_b, b, 0) is None
    with engine.begin() as connection:
        connection.execute(text("SELECT set_config('eidos.tenant_id',:tenant,true)"), {"tenant": tenant})
        assert connection.execute(text(
            "SELECT count(*) FROM eidos_moonphase_snapshots WHERE tenant_id=:tenant"
        ), {"tenant": tenant}).scalar_one() == 0


def test_read_delete_race_never_exposes_stale_result(repo, tenant) -> None:
    request_id = f"race-{uuid4()}"
    snapshot, _ = _snapshot_and_import(repo, tenant, (request_id,))
    stored_id = repo.persist_moonphase_snapshot(tenant, snapshot, [(request_id, 0)]).stored_snapshot_id
    barrier = Barrier(2)

    def read():
        barrier.wait()
        return repo.get_moonphase_snapshot(tenant, stored_id, request_id, 0)

    def delete():
        barrier.wait()
        return repo.delete_request(tenant, request_id)

    with ThreadPoolExecutor(max_workers=2) as pool:
        read_future = pool.submit(read)
        delete_future = pool.submit(delete)
        assert read_future.result(timeout=10) in {None, snapshot}
        assert delete_future.result(timeout=10) is True
    assert repo.get_moonphase_snapshot(tenant, stored_id, request_id, 0) is None


def test_fresh_migration_checksum(engine) -> None:
    migration = ROOT / "migrations/versions/0007_import_job_outbox.py"
    manifest = json.loads((ROOT / "migrations/checksums.json").read_text(encoding="utf-8"))
    with engine.connect() as connection:
        assert connection.execute(text("SELECT version_num FROM alembic_version")).scalar_one() == "0013_meaning_vectors"
        assert connection.execute(text(
            "SELECT sha256 FROM eidos_migration_checksums WHERE revision='0007_import_job_outbox'"
        )).scalar_one() == manifest[migration.name] == hashlib.sha256(migration.read_bytes()).hexdigest()
