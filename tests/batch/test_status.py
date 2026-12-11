from __future__ import annotations

import pytest

from types import SimpleNamespace

from eidos.batch.status import BatchStatus, PublishedArtifact, read_batch_status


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


def test_failed_attempt_and_retry_keep_last_success_for_same_release():
    success = BatchStatus("release-1", "run-1", 1, "success", None).with_success(artifact_sha256="a" * 64)
    failed = success.with_attempt(run_id="run-2", attempt=1, task_state="failed")
    retry = failed.with_attempt(run_id="run-2", attempt=2, task_state="up_for_retry")
    assert failed.published == retry.published == success.published
    assert (retry.run_id, retry.attempt, retry.published.run_id) == ("run-2", 2, "run-1")
    completed = retry.with_success(artifact_sha256="b" * 64)
    assert completed.published == PublishedArtifact("release-1", "run-2", 2, "b" * 64)


def test_release_boundary_rejects_cross_release_publication():
    with pytest.raises(ValueError, match="same frozen release"):
        BatchStatus("release-2", "run-2", 1, "failed",
                    PublishedArtifact("release-1", "run-1", 1, "a" * 64))


def test_read_adapter_separates_airflow_attempt_from_current_publication(tmp_path):
    pointer = tmp_path / "current.json"
    pointer.write_text('{"release_id":"release-1","run_id":"last-success","attempt":1,'
                       '"artifact_sha256":"' + "a" * 64 + '"}')
    run = SimpleNamespace(run_id="run-failed", state="failed")
    tasks = [SimpleNamespace(run_id=run.run_id, task_id="publish_task", state="failed", try_number=2)]
    status = read_batch_status(run, tasks, pointer, release_id="release-1")
    assert (status.run_id, status.attempt, status.task_state) == ("run-failed", 2, "failed")
    assert status.published == PublishedArtifact("release-1", "last-success", 1, "a" * 64)
    assert status.actions == {"retry", "rerun"}
    assert "retry" not in status.unavailable_action_reasons
    assert "M3" in status.unavailable_action_reasons["cancel"]
    assert status.actions == {"retry", "rerun"}
    assert not (tmp_path / "personal-imports").exists()


def test_failed_upstream_task_keeps_unattempted_publish_try_zero_and_last_success(tmp_path):
    pointer = tmp_path / "current.json"
    pointer.write_text('{"release_id":"release-1","run_id":"last-success","attempt":1,'
                       '"artifact_sha256":"' + "a" * 64 + '"}')
    run = SimpleNamespace(run_id="run-failed", state="failed")
    tasks = [
        SimpleNamespace(run_id=run.run_id, task_id="validate_release_task", state="failed", try_number=1),
        SimpleNamespace(run_id=run.run_id, task_id="publish_task", state="upstream_failed", try_number=0),
    ]
    status = read_batch_status(run, tasks, pointer, release_id="release-1")
    assert status.dag_run_state == "failed"
    assert status.failed_task_id == "validate_release_task"
    assert status.failed_task_attempt == 1
    assert status.task_state == "upstream_failed" and status.attempt == 0
    assert status.published == PublishedArtifact("release-1", "last-success", 1, "a" * 64)
    assert status.actions == {"retry", "rerun"}
    assert "M3" in status.unavailable_action_reasons["cancel"]


@pytest.mark.parametrize("contents", ["{bad", '{"release_id":"release-1"}'])
def test_read_adapter_fails_closed_for_corrupt_or_incomplete_pointer(tmp_path, contents):
    pointer = tmp_path / "current.json"
    pointer.write_text(contents)
    run = SimpleNamespace(run_id="run-1", state="running")
    with pytest.raises((ValueError, KeyError)):
        read_batch_status(run, [SimpleNamespace(run_id=run.run_id, task_id="publish_task", state="queued", try_number=1)],
                          pointer, release_id="release-1")
