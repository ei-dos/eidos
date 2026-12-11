from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine, text

from eidos.batch.runner import publish_batch
from eidos.batch.sql_lineage import BatchLineageConflict, find_publications, project_publication


@pytest.fixture
def engine():
    created = create_engine("sqlite://")
    with created.begin() as conn:
        conn.execute(text("""CREATE TABLE eidos_batch_artifact_lineage (
            release_id TEXT, release_source_id TEXT, release_revision TEXT, run_id TEXT, attempt INTEGER,
            transform_version TEXT, schema_version TEXT, config_sha256 TEXT, code_version TEXT,
            release_sha256 TEXT, artifact_sha256 TEXT, artifact_path TEXT, lineage_sha256 TEXT,
            PRIMARY KEY(release_id,run_id,attempt))"""))
    yield created
    created.dispose()


def _lineage(root: Path, run_id="run-a", transformed=b'{"records":[]}'):
    transformed = (Path(__file__).parents[1] / "fixtures" / "batch_release.json").read_bytes()
    manifest = SimpleNamespace(release_id="release-a", source_id="synthetic:approved",
                               revision="r1", payload_sha256="a" * 64)
    result = publish_batch(transformed=transformed, output_root=root, manifest=manifest,
                           run_id=run_id, attempt=1, logical_date="2026-01-01T00:00:00Z",
                           code_version="code", schema_version="schema", config_sha256="b" * 64)
    return manifest, result


def test_projection_replay_conflict_and_reverse_lookup_are_deterministic(tmp_path, engine):
    manifest, first = _lineage(tmp_path)
    project_publication(engine, output_root=tmp_path, lineage=first, manifest=manifest)
    project_publication(engine, output_root=tmp_path, lineage=first, manifest=manifest)
    _, second = _lineage(tmp_path, "run-b")
    project_publication(engine, output_root=tmp_path, lineage=second, manifest=manifest)
    found = find_publications(engine, first["artifact_sha256"])
    assert [row["run_id"] for row in found] == ["run-a", "run-b"]
    with engine.begin() as conn:
        conn.execute(text("UPDATE eidos_batch_artifact_lineage SET transform_version='changed-transform' "
                          "WHERE release_id=:release AND run_id=:run AND attempt=:attempt"),
                     {"release": first["release_id"], "run": first["run_id"], "attempt": first["attempt"]})
    with pytest.raises(BatchLineageConflict):
        project_publication(engine, output_root=tmp_path, lineage=first, manifest=manifest)
    forged = dict(first, transform_version="forged")
    with pytest.raises(ValueError, match="sidecar"):
        project_publication(engine, output_root=tmp_path, lineage=forged, manifest=manifest)


def test_projection_rejects_unvalidated_manifest_or_tampered_artifact(tmp_path, engine):
    manifest, lineage = _lineage(tmp_path)
    wrong_manifest = SimpleNamespace(**{**manifest.__dict__, "revision": "r2"})
    with pytest.raises(ValueError, match="frozen release manifest"):
        project_publication(engine, output_root=tmp_path, lineage=lineage, manifest=wrong_manifest)
    artifact = tmp_path / lineage["artifact"]
    artifact.write_bytes(b"changed")
    with pytest.raises(ValueError, match="digest mismatch"):
        project_publication(engine, output_root=tmp_path, lineage=lineage, manifest=manifest)


def test_same_run_intent_binds_transform_and_source_revision_before_publication(tmp_path):
    manifest, first = _lineage(tmp_path, run_id="fixed-run")
    before = {str(p.relative_to(tmp_path)): p.read_bytes() for p in tmp_path.rglob("*") if p.is_file()}
    from eidos.batch.runner import BatchError
    with pytest.raises(BatchError, match="different immutable intent"):
        publish_batch(transformed=(tmp_path / first["artifact"]).read_bytes(), output_root=tmp_path,
                      manifest=SimpleNamespace(**{**manifest.__dict__, "revision": "r2"}),
                      run_id="fixed-run", attempt=1, logical_date="2026-01-01T00:00:00Z",
                      code_version="code", schema_version="schema", config_sha256="b" * 64)
    after = {str(p.relative_to(tmp_path)): p.read_bytes() for p in tmp_path.rglob("*") if p.is_file()}
    assert after == before
    with pytest.raises(BatchError, match="different immutable intent"):
        publish_batch(transformed=(tmp_path / first["artifact"]).read_bytes(), output_root=tmp_path,
                      manifest=manifest, run_id="fixed-run", attempt=1,
                      logical_date="2026-01-01T00:00:00Z", code_version="code",
                      schema_version="schema", config_sha256="b" * 64,
                      transform_version="different-v2")
    after_transform = {str(p.relative_to(tmp_path)): p.read_bytes() for p in tmp_path.rglob("*") if p.is_file()}
    assert after_transform == before
    _, distinct = _lineage(tmp_path, run_id="distinct-run")
    assert distinct["run_id"] != first["run_id"]


def test_sql_outage_keeps_publication_truthful_and_replay_indexes_sidecar(tmp_path, engine):
    manifest, lineage = _lineage(tmp_path, run_id="sql-outage")
    current_before = (tmp_path / "current.json").read_bytes()
    unavailable = create_engine("postgresql+psycopg://invalid:invalid@127.0.0.1:1/invalid",
                                connect_args={"connect_timeout": 1})
    try:
        with pytest.raises(Exception):
            project_publication(unavailable, output_root=tmp_path, lineage=lineage, manifest=manifest)
    finally:
        unavailable.dispose()
    assert (tmp_path / "current.json").read_bytes() == current_before
    projected = project_publication(engine, output_root=tmp_path, lineage=lineage, manifest=manifest)
    assert projected["run_id"] == "sql-outage"
    assert find_publications(engine, lineage["artifact_sha256"])[0]["run_id"] == "sql-outage"
