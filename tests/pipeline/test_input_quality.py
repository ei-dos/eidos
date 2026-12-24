from __future__ import annotations

import json
import os
import subprocess
import sys
from datetime import date
from hashlib import sha256
from pathlib import Path
from uuid import uuid4

import pytest
from sqlalchemy import create_engine, text

from eidos.hlm import CATALOG_VERSION, RESOLVER_VERSION
from eidos.moonphase.domain import SLOT_COORDINATES
from eidos.pdm.crosswalk import (
    CAREER_DATA_ENGINEERING_SLOT,
    CROSSWALK_VERSION,
    MAP_VERSION,
    MUSIC_PREFERENCE_SLOT,
    OBSERVATION_RULE_VERSION,
)
from eidos.storage import PostgresRepository

ROOT = Path(__file__).resolve().parents[2]
FIXTURE = ROOT / "tests/fixtures/m1_synthetic.json"
CANONICAL_SOURCE_SHA256 = "cf931440ba044d7246b10a726f3fbad6ec98e092528e50f1ee5f4eb372242cc2"
sys.path.insert(0, str(ROOT / "tests/environment"))
from db_guard import read_env_file, validate_config  # noqa: E402


@pytest.fixture(scope="session")
def database_url() -> str:
    values = read_env_file(ROOT / ".env")
    validate_config(values)
    url = os.environ.get("DATABASE_URL", values["EIDOS_DATABASE_URL"])
    validate_config({**values, "EIDOS_DATABASE_URL": url})
    return url


@pytest.fixture
def runtime(database_url: str):
    engine = create_engine(database_url, pool_pre_ping=True)
    repo = PostgresRepository(engine)
    tenant_id = f"e42-input-quality-{uuid4()}"
    request_ids: list[str] = []
    yield database_url, repo, engine, tenant_id, request_ids
    for request_id in reversed(request_ids):
        if repo.get_request(tenant_id, request_id) is not None:
            assert repo.delete_request(tenant_id, request_id)
    engine.dispose()


def _m2_document(source_id: str, revision: str = "1") -> dict[str, object]:
    document = json.loads(FIXTURE.read_bytes())
    document["contract_version"] = "m2"
    document["source"]["source_id"] = source_id
    document["source"]["revision"] = revision
    return document


def _payload(document: dict[str, object]) -> bytes:
    return json.dumps(document, ensure_ascii=False, separators=(",", ":")).encode("utf-8")


def _write_inputs(tmp_path: Path, request_id: str, payloads: list[bytes]) -> list[Path]:
    paths = []
    for order, payload in enumerate(payloads):
        path = tmp_path / f"{request_id}-{order}.json"
        path.write_bytes(payload)
        paths.append(path)
    return paths


def _cli(
    database_url: str,
    tenant_id: str,
    action: str,
    *,
    request_id: str | None = None,
    inputs: list[Path] | None = None,
    item_order: int | None = None,
    project_dates: bool = False,
) -> dict[str, object]:
    if action in {"run", "prepare", "process", "project"}:
        from historical_imports import seed_fixture_documents, serialize_result, serialize_request_result, serialize_stored_projection
        from historical_rows import seed_historical_snapshot
        from datetime import date
        engine = create_engine(database_url, pool_pre_ping=True)
        try:
            repository = PostgresRepository(engine)
            payloads = [path.read_bytes() for path in inputs or []]
            if action == "run":
                return serialize_result(seed_fixture_documents(payloads, tenant_id=tenant_id, repository=repository))
            if action == "project":
                return serialize_stored_projection(seed_historical_snapshot(repository,
                    tenant_id=tenant_id, request_id=request_id, item_order=item_order,
                    start_date=date(2026,1,1), end_date=date(2026,1,2), timezone_name="Asia/Seoul"))
            method = repository.prepare_request if action == "prepare" else repository.process_request
            return serialize_request_result(method(tenant_id, request_id, payloads))
        finally:
            engine.dispose()
    command = [sys.executable, "-m", "eidos", "--tenant-id", tenant_id, "--action", action]
    if request_id is not None:
        command.extend(("--request-id", request_id))
    for path in inputs or []:
        command.extend(("--input", str(path)))
    if item_order is not None:
        command.extend(("--item-order", str(item_order)))
    if project_dates:
        command.extend(("--start-date", "2026-01-01", "--end-date", "2026-01-02", "--timezone", "Asia/Seoul"))
    env = {**os.environ, "EIDOS_DATABASE_URL": database_url, "PYTHONPATH": str(ROOT / "src")}
    result = subprocess.run(command, cwd=ROOT, env=env, capture_output=True, text=True, check=False)
    assert result.returncode == 0, result.stderr
    assert result.stderr == ""
    return json.loads(result.stdout)


def _prepare_process(
    runtime,
    tmp_path: Path,
    request_id: str,
    payloads: list[bytes],
) -> tuple[dict[str, object], dict[str, object], list[Path]]:
    database_url, _, _, tenant_id, request_ids = runtime
    request_ids.append(request_id)
    paths = _write_inputs(tmp_path, request_id, payloads)
    prepared = _cli(
        database_url,
        tenant_id,
        "prepare",
        request_id=request_id,
        inputs=paths,
    )
    processed = _cli(
        database_url,
        tenant_id,
        "process",
        request_id=request_id,
        inputs=paths,
    )
    return prepared, processed, paths


def _request_versions(repo: PostgresRepository, tenant_id: str, request_id: str, item_order: int):
    with repo._engine.begin() as connection:
        connection.execute(
            text("SELECT set_config('eidos.tenant_id', :tenant, true)"), {"tenant": tenant_id}
        )
        row = connection.execute(
            text(
                "SELECT contract_version, parser_version FROM eidos_import_request_items "
                "WHERE tenant_id=:tenant AND request_id=:request AND item_order=:order"
            ),
            {"tenant": tenant_id, "request": request_id, "order": item_order},
        ).mappings().one()
    return row["contract_version"], row["parser_version"]


def test_m2_valid_replay_and_changed_body_conflict_preserve_exact_lineage(
    runtime, tmp_path: Path
) -> None:
    database_url, repo, _, tenant_id, request_ids = runtime
    source_id, revision = f"synthetic:e42-replay-{uuid4()}", "m2-r1"
    document = _m2_document(source_id, revision)
    payload = _payload(document)
    request_id = f"e42-valid-{uuid4()}"

    prepared, processed, paths = _prepare_process(runtime, tmp_path, request_id, [payload])

    assert prepared["status"] == "received" and prepared["replayed"] is False
    assert processed["status"] == "completed" and processed["replayed"] is False
    request = repo.get_request(tenant_id, request_id)
    assert request is not None
    assert request["request"]["request_id"] == request_id
    assert request["request"]["status"] == "completed"
    item = request["items"][0]
    assert item["item_order"] == 0
    assert item["item_status"] == "accepted"
    assert item["source_id"] == source_id and item["source_revision"] == revision
    assert item["source_sha256"] == sha256(payload).hexdigest()
    assert _request_versions(repo, tenant_id, request_id, 0) == ("m2", "m2.0")

    imported = repo.get_request_import(tenant_id, request_id, 0)
    assert imported is not None
    import_id = imported["import"]["import_id"]
    assert imported["import"]["source_id"] == source_id
    assert imported["import"]["source_revision"] == revision
    assert imported["import"]["source_sha256"] == sha256(payload).hexdigest()
    assert imported["import"]["contract_version"] == "m2"
    assert imported["import"]["parser_version"] == "m2.0"
    assert [(row["source_message_id"], row["message_order"], row["role"]) for row in imported["messages"]] == [
        ("M1", 0, "user"), ("M2", 1, "user"), ("M3", 2, "user"),
        ("M4", 3, "user"), ("M5", 4, "assistant"),
    ]
    expected_spans = json.loads(FIXTURE.read_bytes())["evidence_spans"]
    actual_spans = [
        (row["evidence_id"], row["source_message_id"], row["content_part_id"],
         row["start_offset"], row["end_offset"], row["exact_text"], row["text_sha256"])
        for row in imported["evidence"]
    ]
    assert actual_spans == [
        (span["evidence_id"], span["source_message_id"], span["content_part_id"],
         span["start"], span["end"], span["text"], span["sha256_utf8"])
        for span in expected_spans
    ]

    replay = _cli(database_url, tenant_id, "process", request_id=request_id, inputs=paths)
    assert replay["status"] == "completed" and replay["replayed"] is True
    replayed_item = repo.get_request(tenant_id, request_id)["items"][0]
    assert replayed_item["import_id"] == import_id
    assert replayed_item["source_sha256"] == sha256(payload).hexdigest()

    same_source_request = f"e42-same-source-replay-{uuid4()}"
    _, same_source_result, _ = _prepare_process(runtime, tmp_path, same_source_request, [payload])
    assert same_source_result["status"] == "completed"
    same_source_item = repo.get_request(tenant_id, same_source_request)["items"][0]
    assert same_source_item["import_id"] == import_id
    assert same_source_item["source_id"] == source_id
    assert same_source_item["source_revision"] == revision
    assert same_source_item["source_sha256"] == sha256(payload).hexdigest()

    changed = _m2_document(source_id, revision)
    changed["messages"][4]["content_parts"][0]["text"] = "다른 합성 응답입니다."
    changed_payload = _payload(changed)
    assert changed_payload != payload
    assert sha256(changed_payload).hexdigest() != sha256(payload).hexdigest()
    conflict_request = f"e42-changed-body-{uuid4()}"
    _, conflict_result, conflict_paths = _prepare_process(runtime, tmp_path, conflict_request, [changed_payload])
    assert conflict_result["status"] == "quarantined"
    conflict = repo.get_request(tenant_id, conflict_request)
    assert conflict is not None and conflict["request"]["status"] == "quarantined"
    conflict_item = conflict["items"][0]
    assert conflict_item["item_status"] == "quarantined"
    assert conflict_item["source_id"] == source_id and conflict_item["source_revision"] == revision
    assert conflict_item["source_sha256"] == sha256(changed_payload).hexdigest()
    assert _request_versions(repo, tenant_id, conflict_request, 0) == ("m2", "m2.0")
    assert "changed bytes" in conflict_item["quarantine_reason"]
    conflict_import = repo.get_import(tenant_id, conflict_item["import_id"])
    assert conflict_import is not None
    assert conflict_import["import"]["status"] == "quarantined"
    assert conflict_import["import"]["source_sha256"] == sha256(changed_payload).hexdigest()
    conflict_replay = _cli(
        database_url, tenant_id, "process", request_id=conflict_request,
        inputs=conflict_paths,
    )
    assert conflict_replay["status"] == "quarantined" and conflict_replay["replayed"] is True
    replayed_conflict = repo.get_request(tenant_id, conflict_request)["items"][0]
    assert replayed_conflict["import_id"] == conflict_import["import"]["import_id"]
    assert replayed_conflict["source_sha256"] == sha256(changed_payload).hexdigest()


def test_m2_malformed_and_mixed_requests_quarantine_with_paths_and_block_selection(
    runtime, tmp_path: Path
) -> None:
    database_url, repo, _, tenant_id, _ = runtime
    malformed_documents = []

    missing = _m2_document(f"synthetic:e42-missing-{uuid4()}", "missing-1")
    missing["messages"][3].pop("source_time")
    malformed_documents.append((missing, "messages.3.source_time"))

    wrong_type = _m2_document(f"synthetic:e42-type-{uuid4()}", "type-1")
    wrong_type["messages"][0]["order"] = True
    malformed_documents.append((wrong_type, "messages.0.order"))

    bad_zone_value = f"E42_PRIVATE_ZONE_{uuid4()}"
    bad_zone = _m2_document(f"synthetic:e42-zone-{uuid4()}", "zone-1")
    bad_zone["messages"][0]["source_time"] = "2026-06-01T12:00:00"
    bad_zone["messages"][0]["source_time_zone"] = bad_zone_value
    malformed_documents.append((bad_zone, "messages.0.source_time_zone"))

    ambiguous = _m2_document(f"synthetic:e42-dst-{uuid4()}", "dst-1")
    ambiguous["messages"][0]["source_time"] = "2026-11-01T01:30:00"
    ambiguous["messages"][0]["source_time_zone"] = "America/New_York"
    malformed_documents.append((ambiguous, "messages.0.source_time"))

    invalid_payloads = [_payload(document) for document, _ in malformed_documents]
    invalid_request = f"e42-all-invalid-{uuid4()}"
    _, invalid_result, invalid_paths = _prepare_process(runtime, tmp_path, invalid_request, invalid_payloads)
    assert invalid_result["status"] == "quarantined" and invalid_result["replayed"] is False
    invalid_summary = repo.get_request(tenant_id, invalid_request)
    assert invalid_summary is not None
    assert invalid_summary["request"]["status"] == "quarantined"
    assert len(invalid_summary["items"]) == len(malformed_documents)
    for item, (document, expected_path), payload in zip(
        invalid_summary["items"], malformed_documents, invalid_payloads, strict=True
    ):
        assert item["item_status"] == "quarantined"
        assert item["source_id"] == document["source"]["source_id"]
        assert item["source_revision"] == document["source"]["revision"]
        assert item["source_sha256"] == sha256(payload).hexdigest()
        assert expected_path in item["quarantine_reason"]
        quarantine = repo.get_parser_quarantine(tenant_id, item["quarantine_record_id"])
        assert quarantine is not None
        assert quarantine.source_id == item["source_id"]
        assert quarantine.source_revision == item["source_revision"]
        assert quarantine.source_sha256_utf8 == sha256(payload).hexdigest()
        assert expected_path in quarantine.reason
        assert bad_zone_value not in quarantine.reason
        item_status = repo.get_request_item_status(tenant_id, invalid_request, item["item_order"])
        assert item_status is not None and item_status.item_outcome == "quarantined"

    immediate = _cli(database_url, tenant_id, "run", inputs=invalid_paths)
    assert len(immediate["quarantined"]) == len(malformed_documents)
    for result, (_, expected_path) in zip(
        immediate["quarantined"], malformed_documents, strict=True
    ):
        assert result["validation_decision"] == "quarantined"
        assert result["contract_version"] == "m2"
        assert result["parser_version"] == "m2.0"
        assert expected_path in result["validation_reason"]
    assert bad_zone_value not in json.dumps(immediate["quarantined"])

    invalid_replay = _cli(
        database_url, tenant_id, "process", request_id=invalid_request, inputs=invalid_paths
    )
    assert invalid_replay["status"] == "quarantined" and invalid_replay["replayed"] is True
    replayed_invalid = repo.get_request(tenant_id, invalid_request)
    assert replayed_invalid is not None
    assert [item["quarantine_record_id"] for item in replayed_invalid["items"]] == [
        item["quarantine_record_id"] for item in invalid_summary["items"]
    ]

    valid = _m2_document(f"synthetic:e42-mixed-valid-{uuid4()}", "valid-1")
    mixed_request = f"e42-mixed-{uuid4()}"
    mixed_payloads = [_payload(valid), invalid_payloads[0]]
    _, mixed_result, _ = _prepare_process(runtime, tmp_path, mixed_request, mixed_payloads)
    assert mixed_result["status"] == "completed_with_errors"
    mixed = repo.get_request(tenant_id, mixed_request)
    assert mixed is not None and mixed["request"]["status"] == "completed_with_errors"
    assert [item["item_status"] for item in mixed["items"]] == ["accepted", "quarantined"]
    assert [item["source_id"] for item in mixed["items"]] == [
        valid["source"]["source_id"], missing["source"]["source_id"]
    ]
    assert [item["source_revision"] for item in mixed["items"]] == ["valid-1", "missing-1"]
    assert _request_versions(repo, tenant_id, mixed_request, 0) == ("m2", "m2.0")
    assert "messages.3.source_time" in mixed["items"][1]["quarantine_reason"]
    assert repo.get_request_item_status(tenant_id, mixed_request, 0).item_outcome == "accepted"
    invalid_selection_error = None
    try:
        repo.set_active_import_selection(tenant_id, [(mixed_request, 1)])
    except ValueError as error:
        invalid_selection_error = error
    assert invalid_selection_error is not None
    assert "accepted items" in str(invalid_selection_error)


def test_invalid_evidence_is_quarantined_and_never_enters_selection_pdm_or_cells(
    runtime, tmp_path: Path
) -> None:
    database_url, repo, _, tenant_id, _ = runtime
    document = _m2_document(f"synthetic:e42-evidence-{uuid4()}", "evidence-1")
    document["evidence_spans"].append({
        "evidence_id": "E42-invalid", "source_message_id": "M1", "content_part_id": "M1-P1",
        "start": 0, "end": 8, "text": "음악을 좋아해.", "sha256_utf8": "0" * 64,
    })
    payload = _payload(document)
    request_id = f"e42-evidence-valid-{uuid4()}"
    _, result, _ = _prepare_process(runtime, tmp_path, request_id, [payload])
    assert result["status"] == "completed"
    summary = repo.get_request(tenant_id, request_id)
    assert summary is not None and summary["items"][0]["item_status"] == "accepted"
    import_id = summary["items"][0]["import_id"]
    stored = repo.get_request_import(tenant_id, request_id, 0)
    assert stored is not None
    assert stored["import"]["source_sha256"] == sha256(payload).hexdigest()
    assert stored["import"]["source_sha256"] != CANONICAL_SOURCE_SHA256
    assert stored["import"]["contract_version"] == "m2"
    assert stored["import"]["parser_version"] == "m2.0"
    assert {row["evidence_id"] for row in stored["evidence"]} == {"E1", "E2", "E3", "E4", "E5"}
    invalid_quarantine = next(row for row in stored["quarantine"] if row["evidence_id"] == "E42-invalid")
    assert "digest" in invalid_quarantine["reason"]
    evidence_read = repo.get_request_evidence(tenant_id, request_id, 0)
    assert evidence_read is not None
    assert {row["evidence_id"] for row in evidence_read} == {"E1", "E2", "E3", "E4", "E5"}
    assert all(row["source_role"] == "user" for row in evidence_read)

    selection = repo.set_active_import_selection(tenant_id, [(request_id, 0)])
    assert selection.aliases == ((request_id, 0, import_id),)
    status = repo.get_request_item_status(tenant_id, request_id, 0)
    assert status is not None and status.selected is True
    # The current native path must reject the historical/unapproved source
    # before consulting the embedder, even if the storage selection is valid.
    from datetime import datetime, timezone
    from e92_source import authored_control_export
    from eidos.application import project_selected_native
    _, manifest = authored_control_export()
    class FailIfEmbedded:
        def embed(self, _text):
            raise AssertionError("unapproved source reached inference")
    with pytest.raises(LookupError):
        project_selected_native(repo, tenant_id=tenant_id, conversation_choice=1,
            selection_generation=selection.generation,
            start_utc=datetime(2026,1,1,tzinfo=timezone.utc),
            end_utc=datetime(2026,1,3,tzinfo=timezone.utc),timezone_name="Asia/Seoul",
            embedding=FailIfEmbedded(),meaning_vector_engine=repo._engine,rights_manifest_bytes=manifest)

    projected = _cli(
        database_url, tenant_id, "project", request_id=request_id, item_order=0, project_dates=True
    )
    assert projected["import_id"] == str(import_id)
    assert projected["observation_count"] == 5
    assert projected["membership_count"] == 0
    assert projected["snapshot"]["active_cell_count"] == 0
    assert projected["snapshot"]["cell_states"] == []
    pdm = repo.get_pdm_projection(tenant_id, import_id)
    assert pdm is not None
    assert {item.evidence_id for item in pdm.observations} == {"E1", "E2", "E3", "E4", "E5"}
    assert all(item.source_id == document["source"]["source_id"] for item in pdm.observations)
    assert all(item.source_revision == "evidence-1" for item in pdm.observations)
    assert all(item.observation_version == OBSERVATION_RULE_VERSION for item in pdm.observations)
    assert {item.observation_id for item in pdm.unassigned} == {
        "pdm-observation:E1", "pdm-observation:E2", "pdm-observation:E3",
        "pdm-observation:E4", "pdm-observation:E5",
    }
    assert all(item.reason == "unsupported" for item in pdm.unassigned)
    assert all(item.evidence_id != "E42-invalid" for item in pdm.observations)
    assert "E42-invalid" not in {
        observation_id
        for cell in projected["snapshot"]["cell_states"]
        for observation_id in cell["observation_ids"]
    }

    no_evidence = _m2_document(f"synthetic:e42-no-eligible-evidence-{uuid4()}", "no-evidence-1")
    for span in no_evidence["evidence_spans"]:
        span["sha256_utf8"] = "0" * 64
    no_evidence_payload = _payload(no_evidence)
    no_evidence_request = f"e42-no-eligible-evidence-{uuid4()}"
    _, no_evidence_result, _ = _prepare_process(runtime, tmp_path, no_evidence_request, [no_evidence_payload])
    assert no_evidence_result["status"] == "completed"
    no_evidence_summary = repo.get_request(tenant_id, no_evidence_request)
    assert no_evidence_summary is not None
    assert no_evidence_summary["items"][0]["item_status"] == "accepted"
    no_evidence_import = no_evidence_summary["items"][0]["import_id"]
    assert repo.get_request_evidence(tenant_id, no_evidence_request, 0) == []
    with pytest.raises(ValueError, match="validated direct-user evidence"):
        repo.set_active_import_selection(tenant_id, [(no_evidence_request, 0)])
    no_evidence_pdm = repo.get_pdm_projection(tenant_id, no_evidence_import)
    assert no_evidence_pdm is not None
    assert no_evidence_pdm.observations == ()
    assert no_evidence_pdm.memberships == ()
    assert no_evidence_pdm.unassigned == ()


def test_canonical_m1_bytes_keep_existing_pdm_moonphase_lineage_and_ab_cells(
    runtime, tmp_path: Path
) -> None:
    database_url, repo, _, tenant_id, _ = runtime
    payload = FIXTURE.read_bytes()
    assert sha256(payload).hexdigest() == CANONICAL_SOURCE_SHA256
    request_id = f"e42-canonical-m1-{uuid4()}"
    _, result, _ = _prepare_process(runtime, tmp_path, request_id, [payload])
    assert result["status"] == "completed"
    request = repo.get_request(tenant_id, request_id)
    assert request is not None and request["request"]["status"] == "completed"
    item = request["items"][0]
    assert item["source_id"] == "synthetic:canonical-conversation"
    assert item["source_revision"] == "1"
    assert item["source_sha256"] == CANONICAL_SOURCE_SHA256
    assert _request_versions(repo, tenant_id, request_id, 0) == ("m1", "m1.1")
    imported = repo.get_request_import(tenant_id, request_id, 0)
    assert imported is not None
    import_id = imported["import"]["import_id"]
    projected = _cli(
        database_url, tenant_id, "project", request_id=request_id, item_order=0, project_dates=True
    )
    snapshot = projected["snapshot"]
    assert projected["import_id"] == str(import_id)
    assert projected["observation_count"] == 5
    assert projected["membership_count"] == 4
    assert projected["unassigned_count"] == 1
    assert snapshot["active_cell_count"] == 2
    assert snapshot["unknown_time_observation_count"] == 1
    assert snapshot["unassigned_count"] == 1
    assert snapshot["selection_version"] == "pdm-selection:m2-fixture:v0.1.0"
    assert snapshot["map_version"] == MAP_VERSION
    assert snapshot["crosswalk_version"] == CROSSWALK_VERSION
    assert snapshot["formula_version"] == "moonphase-formula:m2-fixture:v0.1.0"
    assert snapshot["geometry_version"] == "moonphase-geometry:m2-fixture:v0.1.0"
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
    pdm = repo.get_pdm_projection(tenant_id, import_id)
    assert pdm is not None
    fixture = json.loads(payload)
    expected = {
        span["evidence_id"]: (
            span["source_message_id"], span["content_part_id"], span["start"], span["end"],
            span["sha256_utf8"],
        )
        for span in fixture["evidence_spans"]
    }
    observations = {observation.evidence_id: observation for observation in pdm.observations}
    assert set(observations) == set(expected) == {"E1", "E2", "E3", "E4", "E5"}
    for evidence_id, observation in observations.items():
        source_message_id, content_part_id, start, end, digest = expected[evidence_id]
        assert observation.source_id == "synthetic:canonical-conversation"
        assert observation.source_revision == "1"
        assert observation.source_message_id == source_message_id
        assert observation.content_part_id == content_part_id
        assert observation.evidence_start == start and observation.evidence_end == end
        assert observation.evidence_sha256_utf8 == digest
        assert observation.observation_version == OBSERVATION_RULE_VERSION
        assert observation.hlm_resolution.catalog_version == CATALOG_VERSION
        assert observation.hlm_resolution.resolver_version == RESOLVER_VERSION
