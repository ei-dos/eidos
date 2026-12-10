from __future__ import annotations

import json
from hashlib import sha256
import os
from pathlib import Path
import subprocess
import sys
from uuid import UUID, uuid4

import pytest
from sqlalchemy import create_engine

from eidos.storage import PostgresRepository


ROOT = Path(__file__).resolve().parents[1]
FIXTURE = ROOT / "tests/fixtures/m1_synthetic.json"
sys.path.insert(0, str(ROOT / "tests/environment"))
from db_guard import read_env_file, validate_config  # noqa: E402


@pytest.fixture(scope="session")
def database_url() -> str:
    values = read_env_file(ROOT / ".env")
    validate_config(values)
    return values["EIDOS_DATABASE_URL"]


def _run_entrypoint(database_url: str, tenant_id: str, *inputs: Path) -> dict[str, object]:
    env = os.environ.copy()
    env["EIDOS_DATABASE_URL"] = database_url
    command = [sys.executable, "-m", "eidos", "--tenant-id", tenant_id]
    for path in inputs:
        command.extend(("--input", str(path)))
    completed = subprocess.run(
        command,
        cwd=ROOT,
        env=env,
        check=False,
        capture_output=True,
        text=True,
    )
    assert completed.returncode == 0, completed.stderr
    assert completed.stderr == ""
    return json.loads(completed.stdout)


def test_python_module_pipeline_persists_fixture_and_replays_deterministically(database_url: str) -> None:
    tenant_id = f"m1-pipeline-{uuid4()}"
    first = _run_entrypoint(database_url, tenant_id, FIXTURE, FIXTURE)
    replay = _run_entrypoint(database_url, tenant_id, FIXTURE)

    first_imports = first["imports"]
    replay_imports = replay["imports"]
    assert len(first_imports) == len(replay_imports) == 1
    assert first_imports[0]["status"] == "accepted"
    assert first_imports[0]["replayed"] is False
    assert replay_imports[0]["import_id"] == first_imports[0]["import_id"]
    assert replay_imports[0]["replayed"] is True
    assert first["quarantined"] == replay["quarantined"] == []

    engine = create_engine(database_url, pool_pre_ping=True)
    try:
        repository = PostgresRepository(engine)
        stored = repository.get_import(tenant_id, UUID(first_imports[0]["import_id"]))
        assert stored is not None
        assert stored["import"]["source_id"] == "synthetic:canonical-conversation"
        assert stored["import"]["source_sha256"]
        assert len(stored["messages"]) == 5
        assert [row["message_order"] for row in stored["messages"]] == [0, 1, 2, 3, 4]
        assert [row["content_part_id"] for row in stored["messages"]] == [
            "M1-P1", "M2-P1", "M3-P1", "M4-P1", "M5-P1"
        ]
        assert len(stored["evidence"]) == 5
        assert all(row["source_role"] == "user" for row in stored["evidence"])
        fixture_data = json.loads(FIXTURE.read_text(encoding="utf-8"))
        expected_evidence = [
            (
                span["evidence_id"],
                span["source_message_id"],
                span["content_part_id"],
                span["start"],
                span["end"],
                span["text"],
                span["sha256_utf8"],
            )
            for span in fixture_data["evidence_spans"]
        ]
        stored_evidence = [
            (
                row["evidence_id"],
                row["source_message_id"],
                row["content_part_id"],
                row["start_offset"],
                row["end_offset"],
                row["exact_text"],
                row["text_sha256"],
            )
            for row in stored["evidence"]
        ]
        assert stored_evidence == expected_evidence
        known = next(row for row in stored["messages"] if row["source_message_id"] == "M1")
        unknown = next(row for row in stored["messages"] if row["source_message_id"] == "M4")
        assert known["source_time_original"] == "2026-01-01T09:00:00Z"
        assert known["source_time_utc"].isoformat() == "2026-01-01T09:00:00+00:00"
        assert unknown["source_time_state"] == "unknown"
        assert unknown["source_time_original"] is None
        assert unknown["source_time_utc"] is None
    finally:
        engine.dispose()


def test_python_module_pipeline_persists_identity_conflicts_and_replays_quarantine(
    database_url: str, tmp_path: Path
) -> None:
    tenant_id = f"m1-quarantine-{uuid4()}"
    valid_bytes = FIXTURE.read_bytes()
    invalid_doc = json.loads(valid_bytes)
    invalid_doc["contract_version"] = "unsupported"
    invalid_bytes = json.dumps(invalid_doc, ensure_ascii=False).encode("utf-8")
    valid_path, invalid_path = tmp_path / "valid.json", tmp_path / "invalid.json"
    valid_path.write_bytes(valid_bytes)
    invalid_path.write_bytes(invalid_bytes)

    first = _run_entrypoint(database_url, tenant_id, valid_path, invalid_path)
    replay = _run_entrypoint(database_url, tenant_id, valid_path, invalid_path)
    first_quarantines = first["quarantined"]
    replay_quarantines = replay["quarantined"]
    assert first["imports"] == []
    assert len(first_quarantines) == len(replay_quarantines) == 2
    assert {item["record_id"] for item in first_quarantines} == {
        item["record_id"] for item in replay_quarantines
    }
    assert all(item["status"] == "stored" and not item["replayed"] for item in first_quarantines)
    assert all(item["status"] == "replayed" and item["replayed"] for item in replay_quarantines)

    engine = create_engine(database_url, pool_pre_ping=True)
    try:
        repository = PostgresRepository(engine)
        stored = [
            repository.get_parser_quarantine(tenant_id, UUID(item["record_id"]))
            for item in first_quarantines
        ]
        assert all(item is not None for item in stored)
        assert all(item.source_id == "synthetic:canonical-conversation" for item in stored)
        assert all(item.source_revision == "1" for item in stored)
        assert {item.source_sha256_utf8 for item in stored} == {
            sha256(valid_bytes).hexdigest(), sha256(invalid_bytes).hexdigest()
        }
    finally:
        engine.dispose()


def test_python_module_pipeline_preserves_missing_identity_quarantine(database_url: str, tmp_path: Path) -> None:
    tenant_id = f"m1-unknown-quarantine-{uuid4()}"
    invalid_bytes = b"\xff"
    invalid_path = tmp_path / "invalid-utf8.json"
    invalid_path.write_bytes(invalid_bytes)

    first = _run_entrypoint(database_url, tenant_id, invalid_path)
    replay = _run_entrypoint(database_url, tenant_id, invalid_path)
    first_record = first["quarantined"][0]
    replay_record = replay["quarantined"][0]
    assert first["imports"] == []
    assert first_record["status"] == "stored" and first_record["replayed"] is False
    assert replay_record["record_id"] == first_record["record_id"]
    assert replay_record["status"] == "replayed" and replay_record["replayed"] is True

    engine = create_engine(database_url, pool_pre_ping=True)
    try:
        stored = PostgresRepository(engine).get_parser_quarantine(
            tenant_id, UUID(first_record["record_id"])
        )
        assert stored is not None
        assert stored.source_id is None and stored.source_revision is None
        assert stored.source_sha256_utf8 == sha256(invalid_bytes).hexdigest()
        assert "UTF-8 JSON" in stored.reason
    finally:
        engine.dispose()
