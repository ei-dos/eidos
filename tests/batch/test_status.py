from __future__ import annotations

import pytest
import hashlib
import json
from pathlib import Path

from types import SimpleNamespace

from eidos.batch.status import BatchStatus, PublishedArtifact, read_batch_status


def _published_pointer(root: Path, *, release="release-1", run="last-success", attempt=1, content=b"artifact"):
    digest = hashlib.sha256(content).hexdigest()
    artifact = root / "batches" / f"{hashlib.sha256(run.encode()).hexdigest()}-{digest}.json"
    artifact.parent.mkdir(parents=True, exist_ok=True)
    artifact.write_bytes(content)
    lineage = {"release_id": release, "run_id": run, "attempt": attempt,
               "artifact_sha256": digest, "artifact": str(artifact.relative_to(root))}
    lineage_path = root / "lineage" / f"{hashlib.sha256(run.encode()).hexdigest()}-{attempt}.json"
    lineage_path.parent.mkdir(parents=True, exist_ok=True)
    lineage_path.write_text(json.dumps(lineage))
    pointer = root / "current.json"
    pointer.write_text(json.dumps(lineage))
    return pointer, artifact, digest


@pytest.mark.parametrize(("state", "actions"), [
    ("none", set()), ("scheduled", set()), ("queued", set()),
    ("running", set()), ("up_for_retry", set()),
    ("failed", set()), ("success", {"rerun"}),
])
def test_airflow_state_action_matrix_and_publication_is_separate(state, actions):
    last = PublishedArtifact("release-1", "prior-run", 1, "a" * 64)
    status = BatchStatus("release-1", "current-run", 2, state, last,
                         dag_run_state="success" if state == "success" else "running")
    assert status.actions == actions
    assert status.published == last
    if state in {"queued", "running", "up_for_retry"}:
        assert "terminal DAG run" in status.unavailable_action_reasons["rerun"]


def test_failed_attempt_model_keeps_publication_separate():
    success = PublishedArtifact("release-1", "run-1", 1, "a" * 64)
    failed = BatchStatus("release-1", "run-2", 0, "upstream_failed", success,
                         dag_run_state="failed", failed_task_id="validate_release_task",
                         failed_task_attempt=1)
    assert failed.published == success
    assert (failed.run_id, failed.attempt, failed.failed_task_id, failed.failed_task_attempt) == (
        "run-2", 0, "validate_release_task", 1)


def test_release_boundary_rejects_cross_release_publication():
    with pytest.raises(ValueError, match="same frozen release"):
        BatchStatus("release-2", "run-2", 1, "failed",
                    PublishedArtifact("release-1", "run-1", 1, "a" * 64))


def test_read_adapter_separates_airflow_attempt_from_current_publication(tmp_path):
    pointer, _, digest = _published_pointer(tmp_path)
    run = SimpleNamespace(dag_id="dag", run_id="run-failed", state="failed")
    tasks = [SimpleNamespace(dag_id="dag", run_id=run.run_id, task_id="publish_task", state="failed", try_number=2),
             SimpleNamespace(dag_id="other", run_id=run.run_id, task_id="publish_task", state="running", try_number=9)]
    status = read_batch_status(run, tasks, pointer, release_id="release-1")
    assert (status.run_id, status.attempt, status.task_state) == ("run-failed", 2, "failed")
    assert status.published == PublishedArtifact("release-1", "last-success", 1, digest)
    assert status.actions == {"retry", "rerun"}
    assert "retry" not in status.unavailable_action_reasons
    assert "Operator cancel is unavailable" in status.unavailable_action_reasons["cancel"]
    assert not (tmp_path / "personal-imports").exists()


def test_failed_upstream_task_keeps_unattempted_publish_try_zero_and_last_success(tmp_path):
    pointer, _, digest = _published_pointer(tmp_path)
    run = SimpleNamespace(dag_id="dag", run_id="run-failed", state="failed")
    tasks = [
        SimpleNamespace(dag_id="dag", run_id=run.run_id, task_id="validate_release_task", state="failed", try_number=1),
        SimpleNamespace(dag_id="dag", run_id=run.run_id, task_id="publish_task", state="upstream_failed", try_number=0),
    ]
    status = read_batch_status(run, tasks, pointer, release_id="release-1")
    assert status.dag_run_state == "failed"
    assert status.failed_task_id == "validate_release_task"
    assert status.failed_task_attempt == 1
    assert status.task_state == "upstream_failed" and status.attempt == 0
    assert status.published == PublishedArtifact("release-1", "last-success", 1, digest)
    assert status.actions == {"retry", "rerun"}
    assert "Operator cancel is unavailable" in status.unavailable_action_reasons["cancel"]


@pytest.mark.parametrize("contents", ["{bad", '{"release_id":"release-1"}'])
def test_read_adapter_fails_closed_for_corrupt_or_incomplete_pointer(tmp_path, contents):
    pointer = tmp_path / "current.json"
    pointer.write_text(contents)
    run = SimpleNamespace(dag_id="dag", run_id="run-1", state="running")
    with pytest.raises((ValueError, KeyError)):
        read_batch_status(run, [SimpleNamespace(dag_id="dag", run_id=run.run_id, task_id="publish_task", state="queued", try_number=1)],
                          pointer, release_id="release-1")


def test_read_adapter_rejects_missing_or_tampered_artifact(tmp_path):
    pointer, artifact, _ = _published_pointer(tmp_path)
    artifact.unlink()
    run = SimpleNamespace(dag_id="dag", run_id="run-1", state="success")
    tasks = [SimpleNamespace(dag_id="dag", run_id=run.run_id, task_id="publish_task", state="success", try_number=1)]
    with pytest.raises(ValueError, match="missing or has a digest mismatch"):
        read_batch_status(run, tasks, pointer, release_id="release-1")
    pointer, artifact, _ = _published_pointer(tmp_path / "tampered")
    artifact.write_bytes(b"changed")
    with pytest.raises(ValueError, match="missing or has a digest mismatch"):
        read_batch_status(run, tasks, pointer, release_id="release-1")


def test_read_adapter_rejects_artifact_escape_and_missing_lineage(tmp_path):
    pointer, _, _ = _published_pointer(tmp_path)
    data = json.loads(pointer.read_text())
    data["artifact"] = "../outside.json"
    pointer.write_text(json.dumps(data))
    run = SimpleNamespace(dag_id="dag", run_id="run-1", state="success")
    tasks = [SimpleNamespace(dag_id="dag", run_id=run.run_id, task_id="publish_task", state="success", try_number=1)]
    with pytest.raises(ValueError, match="escapes batches"):
        read_batch_status(run, tasks, pointer, release_id="release-1")
    pointer, _, _ = _published_pointer(tmp_path / "lineage-missing")
    next((tmp_path / "lineage-missing" / "lineage").glob("*.json")).unlink()
    with pytest.raises(FileNotFoundError):
        read_batch_status(run, tasks, pointer, release_id="release-1")


def test_cancelled_failed_run_suppresses_retry_and_corrupt_marker_fails_closed(tmp_path):
    from hashlib import sha256

    pointer, _, _ = _published_pointer(tmp_path)
    run = SimpleNamespace(dag_id="dag", run_id="cancelled-run", state="failed")
    tasks = [SimpleNamespace(dag_id="dag", run_id=run.run_id, task_id="publish_task",
                             state="failed", try_number=1)]
    safe = sha256(run.run_id.encode()).hexdigest()
    cancellation = tmp_path / "cancellations" / f"{safe}.json"
    cancellation.parent.mkdir()
    cancellation.write_text(json.dumps({"accepted": True, "run_id": run.run_id}))
    status = read_batch_status(run, tasks, pointer, release_id="release-1")
    assert status.cancellation_requested is True
    assert "retry" not in status.actions
    assert "rerun" in status.actions
    assert "cancellation" in status.unavailable_action_reasons["retry"]
    cancellation.write_text(json.dumps({"accepted": True, "run_id": "another-run"}))
    with pytest.raises(ValueError, match="cancellation marker is corrupt"):
        read_batch_status(run, tasks, pointer, release_id="release-1")
