from __future__ import annotations

from pathlib import Path
import sqlite3
import json

from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text

from eidos.batch.api_status import read_operations
from eidos.batch.release import freeze_release
from eidos.batch.runner import run_batch
from eidos.batch.sql_lineage import project_publication
import importlib
import os


def test_batch_operations_is_unavailable_without_batch_sources(tmp_path: Path):
    engine = create_engine("sqlite://")
    result = read_operations(metadata_url=None, output_root=None, manifest_path=None,
                             payload_path=None, lineage_engine=engine)
    assert result["availability"] == "unavailable"
    assert result["published"] is None
    assert result["lineage_index"] == "unknown"
    engine.dispose()


def test_airflow_metadata_and_published_artifact_are_read(tmp_path: Path):
    payload = tmp_path / "input.json"
    payload.write_text(json.dumps({"batch_contract":"eidos-batch-v1","batch_id":"synthetic:test",
        "schema_version":"batch-record-v1","records":[{"record_id":"r1","category":"sample","value":"ok"}]}))
    manifest = tmp_path / "batch_release.manifest.json"
    frozen = freeze_release(payload, manifest, release_id="rel-test", source_id="synthetic:test",
        revision="r1", kind="synthetic_fixture", rights_basis="local_synthetic",
        rights_reference="approved synthetic fixture", frozen_at="2026-12-11T00:00:00Z")
    output = tmp_path / "output"
    run_batch(payload_path=payload, manifest_path=manifest, output_root=output, run_id="manual__1",
              attempt=1, logical_date="2026-12-12T00:00:00Z", code_version="test",
              schema_version="v1", config_sha256="cfg")
    db = tmp_path / "airflow.db"
    connection = sqlite3.connect(db)
    connection.executescript("""
    CREATE TABLE dag_run (id INTEGER PRIMARY KEY, dag_id TEXT, run_id TEXT, state TEXT, logical_date TEXT);
    CREATE TABLE task_instance (dag_id TEXT, run_id TEXT, task_id TEXT, state TEXT, try_number INTEGER);
    INSERT INTO dag_run VALUES (1, 'eidos_synthetic_batch_v1', 'manual__1', 'success', '2026-12-12');
    INSERT INTO task_instance VALUES ('eidos_synthetic_batch_v1', 'manual__1', 'publish_task', 'success', 1);
    """)
    connection.commit()
    connection.close()
    engine = create_engine("sqlite://")
    with engine.begin() as conn:
        conn.execute(text("CREATE TABLE eidos_batch_artifact_lineage (release_id TEXT, release_source_id TEXT, release_revision TEXT, run_id TEXT, attempt INTEGER, transform_version TEXT, schema_version TEXT, config_sha256 TEXT, code_version TEXT, release_sha256 TEXT, artifact_sha256 TEXT, artifact_path TEXT, lineage_sha256 TEXT, UNIQUE(release_id,run_id,attempt))"))
    pointer = json.loads((output / "current.json").read_text())
    lineage = json.loads((output / "lineage" / f"{__import__('hashlib').sha256(b'manual__1').hexdigest()}-1.json").read_text())
    project_publication(engine, output_root=output, lineage=lineage, manifest=frozen)
    result = read_operations(metadata_url=f"sqlite:///file:{db}?mode=ro&uri=true", output_root=output,
        manifest_path=manifest, payload_path=payload, lineage_engine=engine)
    assert result["availability"] == "available"
    assert result["published"] is True
    assert result["artifact_sha256"] == pointer["artifact_sha256"]
    assert result["lineage_index"] == "available"
    from sqlalchemy.exc import OperationalError
    with create_engine(f"sqlite:///file:{db}?mode=ro&uri=true").begin() as readonly:
        try:
            readonly.execute(text("INSERT INTO dag_run(dag_id,run_id,state,logical_date) VALUES ('x','x','x','x')"))
        except OperationalError:
            pass
        else:
            raise AssertionError("Airflow metadata database accepted a write")
    engine.dispose()


def test_authenticated_operations_api_and_index_outage(tmp_path: Path, monkeypatch, request):
    # Existing personal database remains the app's required repository; batch remains optional.
    from tests.environment.db_guard import read_env_file
    from pathlib import Path
    values = read_env_file(Path(__file__).resolve().parents[2] / ".env")
    monkeypatch.setenv("EIDOS_DATABASE_URL", values["EIDOS_DATABASE_URL"])
    token = "test-token-0123456789-0123456789-012345"
    monkeypatch.setenv("EIDOS_API_PRINCIPALS_JSON", json.dumps({token: "tenant-test"}))
    from uuid import uuid4
    unique = uuid4().hex
    run_id = f"manual__api__{unique}"
    release_id = f"rel-api-{unique}"
    payload = tmp_path / "input.json"
    payload.write_text(json.dumps({"batch_contract":"eidos-batch-v1","batch_id":"synthetic:test",
        "schema_version":"batch-record-v1","records":[{"record_id":"r1","category":"sample","value":"ok"}]}))
    manifest = tmp_path / "batch_release.manifest.json"
    frozen = freeze_release(payload, manifest, release_id=release_id, source_id="synthetic:test",
        revision="r1", kind="synthetic_fixture", rights_basis="local_synthetic",
        rights_reference="approved synthetic fixture", frozen_at="2026-12-11T00:00:00Z")
    output = tmp_path / "output"
    run_batch(payload_path=payload, manifest_path=manifest, output_root=output, run_id=run_id, attempt=1,
              logical_date="2026-12-12T00:00:00Z", code_version="test", schema_version="v1",
              config_sha256="a" * 64)
    db = tmp_path / "airflow-api.db"
    connection = sqlite3.connect(db)
    connection.executescript("CREATE TABLE dag_run(id INTEGER PRIMARY KEY,dag_id TEXT,run_id TEXT,state TEXT,logical_date TEXT); CREATE TABLE task_instance(dag_id TEXT,run_id TEXT,task_id TEXT,state TEXT,try_number INTEGER);")
    connection.execute("INSERT INTO dag_run VALUES (1, ?, ?, ?, ?)",
                       ("eidos_synthetic_batch_v1", run_id, "success", "2026-12-12"))
    connection.execute("INSERT INTO dag_run VALUES (2, ?, ?, ?, ?)",
                       ("eidos_synthetic_batch_v1", "backfill__older", "running", "2026-12-11"))
    connection.execute("INSERT INTO task_instance VALUES (?, ?, ?, ?, ?)",
                       ("eidos_synthetic_batch_v1", run_id, "publish_task", "success", 1))
    connection.execute("INSERT INTO task_instance VALUES (?, ?, ?, ?, ?)",
                       ("eidos_synthetic_batch_v1", "backfill__older", "publish_task", "running", 2))
    connection.commit(); connection.close()
    lineage_engine = create_engine(values["EIDOS_DATABASE_URL"])
    def clean_synthetic_lineage():
        cleanup_engine = create_engine(values["EIDOS_DATABASE_URL"])
        try:
            with cleanup_engine.begin() as cleanup:
                cleanup.execute(text("DELETE FROM eidos_batch_artifact_lineage WHERE release_id=:release AND run_id=:run"),
                                {"release": release_id, "run": run_id})
        finally:
            cleanup_engine.dispose()
    request.addfinalizer(clean_synthetic_lineage)
    pointer = json.loads((output / "current.json").read_text())
    sidecar = output / "lineage" / f"{__import__('hashlib').sha256(run_id.encode()).hexdigest()}-1.json"
    project_publication(lineage_engine, output_root=output, lineage=json.loads(sidecar.read_text()), manifest=frozen)
    lineage_engine.dispose()
    monkeypatch.setenv("EIDOS_BATCH_AIRFLOW_METADATA_URL", f"sqlite:///file:{db}?mode=ro&uri=true")
    monkeypatch.setenv("EIDOS_BATCH_OUTPUT_ROOT", str(output))
    monkeypatch.setenv("EIDOS_BATCH_MANIFEST", str(manifest))
    monkeypatch.setenv("EIDOS_BATCH_PAYLOAD", str(payload))
    app_module = importlib.reload(importlib.import_module("eidos.api.app"))
    with TestClient(app_module.create_app()) as client:
        assert client.get("/v1/batch/operations").status_code == 401
        response = client.get("/v1/batch/operations", headers={"Authorization":f"Bearer {token}"})
        assert response.status_code == 200
        assert response.json()["availability"] == "available"
        assert response.json()["published"] is True
        assert response.json()["run_id"] == "backfill__older"
        assert response.json()["published_run_id"] == run_id
        assert response.json()["artifact_sha256"] == pointer["artifact_sha256"]
        assert response.json()["lineage_index"] == "available"
    monkeypatch.setenv("EIDOS_DATABASE_URL", "postgresql+psycopg://invalid:invalid@127.0.0.1:1/invalid")
    app_module = importlib.reload(importlib.import_module("eidos.api.app"))
    with TestClient(app_module.create_app()) as client:
        outage = client.get("/v1/batch/operations", headers={"Authorization":f"Bearer {token}"})
        assert outage.status_code == 200
        assert outage.json()["published"] is True
        assert outage.json()["artifact_sha256"] == pointer["artifact_sha256"]
        assert outage.json()["lineage_index"] == "unavailable"
        assert outage.json()["lineage_index_reason"]
