from __future__ import annotations

import json
from dataclasses import replace
from datetime import datetime
from pathlib import Path

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.exc import OperationalError

from eidos.batch.quality import evaluate_batch_quality
from eidos.batch.release import freeze_release, validate_release
from eidos.batch.runner import publish_batch as _publish_impl
from eidos.batch.runner import transform, validate_input
from eidos.batch.sql_lineage import (
    BatchLineageConflict,
    find_publications,
    project_publication,
)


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


def _publish(*, source_payload: bytes, **kwargs):
    logical_date = datetime.fromisoformat(kwargs["logical_date"].replace("Z", "+00:00"))
    report = evaluate_batch_quality(
        source_payload=source_payload,
        artifact_payload=kwargs["transformed"],
        manifest=kwargs["manifest"],
        freshness_reference=logical_date,
        freshness_reference_kind="logical_date",
    ).as_dict()
    return _publish_impl(**kwargs, quality_report=report)


def _lineage(root: Path, run_id="run-a", *, revision="r1", changed=False, transform_version="eidos-batch-transform-v1"):
    source = json.loads((Path(__file__).parents[1] / "fixtures" / "batch_release.json").read_text())
    if changed:
        source["records"][0]["value"] = "revised synthetic value"
    payload = root / f"{run_id}-input.json"
    manifest_path = root / f"{run_id}-manifest.json"
    payload.write_text(json.dumps(source, ensure_ascii=False, separators=(",", ":")))
    manifest = freeze_release(payload, manifest_path, release_id=f"release-{revision}",
        source_id="synthetic:approved", revision=revision, kind="synthetic_fixture",
        rights_basis="local_synthetic", rights_reference="approved synthetic fixture",
        frozen_at="2026-12-11T00:00:00Z")
    manifest, raw = validate_release(payload, manifest_path)
    document = validate_input(raw)
    if transform_version.endswith("v2"):
        document["schema_version"] = "batch-record-v2"
        document["transform_revision"] = "v2"
    transformed = transform(document)
    logical_date = "2026-12-12T00:00:00Z"
    result = _publish(source_payload=raw, transformed=transformed, output_root=root, manifest=manifest,
                      run_id=run_id, attempt=1, logical_date=logical_date,
                      code_version="code", schema_version="schema", config_sha256="b" * 64,
                      transform_version=transform_version)
    return manifest, result


def test_projection_replay_conflict_and_reverse_lookup_are_deterministic(tmp_path, engine):
    manifest, first = _lineage(tmp_path)
    project_publication(engine, output_root=tmp_path, lineage=first, manifest=manifest)
    project_publication(engine, output_root=tmp_path, lineage=first, manifest=manifest)
    _, second = _lineage(tmp_path, "run-b")
    project_publication(engine, output_root=tmp_path, lineage=second, manifest=manifest)
    found = find_publications(engine, first["artifact_sha256"])
    assert [row["run_id"] for row in found] == ["run-a", "run-b"]
    assert all(row["release_sha256"] == manifest.payload_sha256 for row in found)
    assert all(row["artifact_sha256"] == first["artifact_sha256"] for row in found)
    from hashlib import sha256
    first_sidecar = json.loads((tmp_path / "lineage" / f"{sha256(b'run-a').hexdigest()}-1.json").read_bytes())
    assert first_sidecar["quality_decision"] == "pass"
    assert first_sidecar["quality_decision_id"]
    assert first_sidecar["quality_policy_version"] == "eidos-batch-quality-v1"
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
    wrong_manifest = replace(manifest, revision="r2")
    with pytest.raises(ValueError, match="frozen release manifest"):
        project_publication(engine, output_root=tmp_path, lineage=lineage, manifest=wrong_manifest)
    artifact = tmp_path / lineage["artifact"]
    artifact.write_bytes(b"changed")
    with pytest.raises(ValueError, match="digest mismatch"):
        project_publication(engine, output_root=tmp_path, lineage=lineage, manifest=manifest)


def test_same_run_intent_binds_transform_and_source_revision_before_publication(tmp_path, engine):
    manifest, first = _lineage(tmp_path, run_id="fixed-run")
    before = {str(p.relative_to(tmp_path)): p.read_bytes() for p in tmp_path.rglob("*") if p.is_file()}
    from eidos.batch.runner import BatchError
    with pytest.raises(BatchError, match="different immutable intent"):
        _publish(source_payload=(tmp_path / "fixed-run-input.json").read_bytes(),
                 transformed=(tmp_path / first["artifact"]).read_bytes(), output_root=tmp_path,
                 manifest=replace(manifest, revision="r2"), run_id="fixed-run", attempt=1,
                 logical_date="2026-12-12T00:00:00Z", code_version="code",
                 schema_version="schema", config_sha256="b" * 64)
    after = {str(p.relative_to(tmp_path)): p.read_bytes() for p in tmp_path.rglob("*") if p.is_file()}
    assert after == before
    with pytest.raises(BatchError, match="different immutable intent"):
        _publish(source_payload=(tmp_path / "fixed-run-input.json").read_bytes(),
                 transformed=(tmp_path / first["artifact"]).read_bytes(), output_root=tmp_path,
                 manifest=manifest, run_id="fixed-run", attempt=1,
                 logical_date="2026-12-12T00:00:00Z", code_version="code",
                 schema_version="schema", config_sha256="b" * 64,
                 transform_version="different-v2")
    after_transform = {str(p.relative_to(tmp_path)): p.read_bytes() for p in tmp_path.rglob("*") if p.is_file()}
    assert after_transform == before
    revised_manifest, revised = _lineage(tmp_path, run_id="revised-run", revision="r2", changed=True)
    transform_manifest, transform_v2 = _lineage(tmp_path, run_id="transform-v2", transform_version="eidos-batch-transform-v2")
    assert revised_manifest.revision != manifest.revision
    assert revised["artifact_sha256"] != first["artifact_sha256"]
    assert transform_v2["transform_version"] != first["transform_version"]
    assert transform_v2["artifact_sha256"] != first["artifact_sha256"]
    assert transform_v2["source_schema_version"] == "batch-record-v1"
    assert transform_v2["artifact_schema_version"] == "batch-record-v2"
    project_publication(engine, output_root=tmp_path, lineage=revised, manifest=revised_manifest)
    project_publication(engine, output_root=tmp_path, lineage=transform_v2, manifest=transform_manifest)
    revised_rows = find_publications(engine, revised["artifact_sha256"])
    transform_rows = find_publications(engine, transform_v2["artifact_sha256"])
    assert [(row["release_id"], row["run_id"]) for row in revised_rows] == [("release-r2", "revised-run")]
    assert [(row["transform_version"], row["run_id"]) for row in transform_rows] == [
        ("eidos-batch-transform-v2", "transform-v2")]


def test_sql_outage_keeps_publication_truthful_and_replay_indexes_sidecar(tmp_path, engine):
    manifest, lineage = _lineage(tmp_path, run_id="sql-outage")
    current_before = (tmp_path / "current.json").read_bytes()
    assert not (tmp_path / "quarantine").exists()
    unavailable = create_engine("postgresql+psycopg://invalid:invalid@127.0.0.1:1/invalid",
                                connect_args={"connect_timeout": 1})
    try:
        with pytest.raises(OperationalError):
            project_publication(unavailable, output_root=tmp_path, lineage=lineage, manifest=manifest)
    finally:
        unavailable.dispose()
    assert (tmp_path / "current.json").read_bytes() == current_before
    with engine.connect() as conn:
        assert conn.execute(text("SELECT count(*) FROM eidos_batch_artifact_lineage WHERE run_id='sql-outage'")).scalar_one() == 0
    projected = project_publication(engine, output_root=tmp_path, lineage=lineage, manifest=manifest)
    assert projected["run_id"] == "sql-outage"
    assert find_publications(engine, lineage["artifact_sha256"])[0]["run_id"] == "sql-outage"
    assert (tmp_path / "current.json").read_bytes() == current_before
    assert not (tmp_path / "quarantine").exists()
