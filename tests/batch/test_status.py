from __future__ import annotations

import pytest

from eidos.batch.status import BatchStatus, PublishedArtifact


@pytest.mark.parametrize(("state", "actions"), [
    ("none", {"rerun"}), ("scheduled", {"cancel"}), ("queued", {"cancel"}),
    ("running", {"cancel"}), ("up_for_retry", {"retry", "cancel"}),
    ("failed", {"retry", "rerun"}), ("success", {"rerun"}),
])
def test_airflow_state_action_matrix_and_publication_is_separate(state, actions):
    last = PublishedArtifact("release-1", "prior-run", 1, "a" * 64)
    status = BatchStatus("release-1", "current-run", 2, state, last)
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
