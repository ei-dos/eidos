from __future__ import annotations

import json
from pathlib import Path

import pytest

from eidos.batch.release import ReleaseError, freeze_release
from eidos.batch.runner import BatchError, run_batch


def _release(tmp_path: Path) -> tuple[Path, Path]:
    payload = tmp_path / "input.json"
    payload.write_text(json.dumps({"batch_contract": "eidos-batch-v1", "batch_id": "synthetic:test",
        "schema_version": "batch-record-v1", "records": [
            {"record_id": "invented-1", "category": "sample", "value": "fixture"}]}))
    manifest = tmp_path / "release.json"
    freeze_release(payload, manifest, release_id="rel-1", source_id="synthetic:test",
                   revision="r1", kind="synthetic_fixture", rights_basis="local_synthetic",
                   rights_reference="PM01 E45 approval; self-authored synthetic unit fixture",
                   frozen_at="2026-12-11T00:00:00Z")
    return payload, manifest


def test_release_freezes_exact_bytes_and_is_create_only(tmp_path: Path) -> None:
    payload, manifest = _release(tmp_path)
    with pytest.raises(FileExistsError):
        freeze_release(payload, manifest, release_id="rel-1", source_id="synthetic:test",
                       revision="r1", kind="synthetic_fixture", rights_basis="local_synthetic",
                       rights_reference="PM01 E45 approval; self-authored synthetic unit fixture",
                       frozen_at="2026-12-11T00:00:00Z")
    payload.write_text(payload.read_text() + " ")
    with pytest.raises(ReleaseError, match="differs"):
        run_batch(payload_path=payload, manifest_path=manifest, output_root=tmp_path / "out",
                  run_id="intent-1", attempt=1, code_version="abc", schema_version="v1",
                  config_sha256="cfg")
    assert not (tmp_path / "out/current.json").exists()


def test_same_intent_publish_replay_reuses_artifact_and_preserves_last_success(tmp_path: Path) -> None:
    payload, manifest = _release(tmp_path)
    root = tmp_path / "out"
    first = run_batch(payload_path=payload, manifest_path=manifest, output_root=root,
                      run_id="intent-1", attempt=1, code_version="abc", schema_version="v1",
                      config_sha256="cfg")
    second = run_batch(payload_path=payload, manifest_path=manifest, output_root=root,
                       run_id="intent-1", attempt=2, code_version="abc", schema_version="v1",
                       config_sha256="cfg")
    assert first["artifact_sha256"] == second["artifact_sha256"]
    previous = (root / "current.json").read_bytes()
    def fail(_doc):
        raise RuntimeError("transform failed")
    with pytest.raises(RuntimeError):
        run_batch(payload_path=payload, manifest_path=manifest, output_root=root,
                  run_id="intent-2", attempt=1, code_version="abc", schema_version="v1",
                  config_sha256="cfg", transform_fn=fail)
    assert (root / "current.json").read_bytes() == previous


def test_conflicting_run_intent_leaves_publication_unchanged(tmp_path: Path) -> None:
    payload, manifest = _release(tmp_path)
    root = tmp_path / "out"
    first = run_batch(payload_path=payload, manifest_path=manifest, output_root=root,
                      run_id="unsafe/run:1", attempt=1, code_version="abc", schema_version="v1",
                      config_sha256="cfg")
    before = {str(p.relative_to(root)): p.read_bytes() for p in root.rglob("*") if p.is_file()}
    with pytest.raises(BatchError, match="different immutable intent"):
        run_batch(payload_path=payload, manifest_path=manifest, output_root=root,
                  run_id="unsafe/run:1", attempt=2, code_version="abc", schema_version="v1",
                  config_sha256="changed")
    after = {str(p.relative_to(root)): p.read_bytes() for p in root.rglob("*") if p.is_file()}
    assert before == after
    assert first["run_id"] == "unsafe/run:1"


def test_older_logical_date_backfill_does_not_promote_current(tmp_path: Path) -> None:
    from eidos.batch.release import validate_release
    from eidos.batch.runner import publish_batch, transform, validate_input
    payload, manifest_path = _release(tmp_path)
    manifest, raw = validate_release(payload, manifest_path)
    transformed = transform(validate_input(raw))
    root = tmp_path / "out"
    publish_batch(transformed=transformed, output_root=root, manifest=manifest, run_id="later",
                  attempt=1, logical_date="2026-12-11T00:00:00Z", code_version="abc",
                  schema_version="v1", config_sha256="cfg")
    current = (root / "current.json").read_bytes()
    publish_batch(transformed=transformed, output_root=root, manifest=manifest, run_id="historical",
                  attempt=1, logical_date="2026-12-10T00:00:00Z", code_version="abc",
                  schema_version="v1", config_sha256="cfg")
    assert (root / "current.json").read_bytes() == current
    assert len(list((root / "batches").glob("*.json"))) == 2


def test_cooperative_cancel_before_publish_preserves_last_success(tmp_path: Path) -> None:
    from eidos.batch.release import validate_release
    from eidos.batch.runner import BatchCancelled, publish_batch, request_cancellation, transform, validate_input
    payload, manifest_path = _release(tmp_path)
    manifest, raw = validate_release(payload, manifest_path)
    transformed = transform(validate_input(raw))
    root = tmp_path / "out"
    prior = publish_batch(transformed=transformed, output_root=root, manifest=manifest,
                          run_id="prior", attempt=1, logical_date="2026-12-11T00:00:00Z",
                          code_version="abc", schema_version="v1", config_sha256="cfg")
    pointer_before = (root / "current.json").read_bytes()
    cancelled = request_cancellation(output_root=root, run_id="cancel-me")
    assert cancelled == {"accepted": True, "reason": "cancelled_before_publish"}
    with pytest.raises(BatchCancelled, match="cancelled"):
        publish_batch(transformed=transformed, output_root=root, manifest=manifest,
                      run_id="cancel-me", attempt=1, logical_date="2026-12-12T00:00:00Z",
                      code_version="abc", schema_version="v1", config_sha256="cfg")
    assert (root / "current.json").read_bytes() == pointer_before
    assert not list((root / "lineage").glob("*cancel-me*"))
    assert len(list((root / "batches").glob("*.json"))) == 1
    assert request_cancellation(output_root=root, run_id=prior["run_id"]) == {
        "accepted": False, "reason": "already_published"}


def test_concurrent_conflicting_publish_has_one_immutable_intent(tmp_path: Path, monkeypatch) -> None:
    from concurrent.futures import ThreadPoolExecutor
    from contextlib import contextmanager
    from threading import Event, current_thread
    import eidos.batch.runner as runner
    from eidos.batch.release import validate_release
    from eidos.batch.runner import publish_batch, transform, validate_input
    payload, manifest_path = _release(tmp_path)
    manifest, raw = validate_release(payload, manifest_path)
    content = transform(validate_input(raw))
    root = tmp_path / "out"
    first_in_lock = Event()
    second_waiting = Event()
    release_first = Event()
    original_lock = runner._publication_lock

    @contextmanager
    def controlled_lock(output_root, key):
        if key == runner._safe_run_id("shared-run") and current_thread().name.endswith("_1"):
            second_waiting.set()
        with original_lock(output_root, key):
            if key == runner._safe_run_id("shared-run") and current_thread().name.endswith("_0"):
                first_in_lock.set()
                assert release_first.wait(timeout=5)
            yield

    monkeypatch.setattr(runner, "_publication_lock", controlled_lock)
    def publish(config):
        try:
            return publish_batch(transformed=content, output_root=root, manifest=manifest,
                                 run_id="shared-run", attempt=1, logical_date="2026-12-11T00:00:00Z",
                                 code_version="abc", schema_version="v1", config_sha256=config)
        except BatchError:
            return "conflict"
    with ThreadPoolExecutor(max_workers=2, thread_name_prefix="intent") as pool:
        first = pool.submit(publish, "cfg-a")
        assert first_in_lock.wait(timeout=5)
        second = pool.submit(publish, "cfg-b")
        assert second_waiting.wait(timeout=5)
        release_first.set()
        results = [first.result(timeout=5), second.result(timeout=5)]
    assert sum(result == "conflict" for result in results) == 1
    assert len(list((root / "intents").glob("*.json"))) == 1
    assert len(list((root / "batches").glob("*.json"))) == 1
    assert len(list((root / "lineage").glob("*.json"))) == 1


def test_concurrent_backfill_cannot_replace_newer_current(tmp_path: Path, monkeypatch) -> None:
    from concurrent.futures import ThreadPoolExecutor
    from contextlib import contextmanager
    from threading import Event, current_thread
    from eidos.batch.release import validate_release
    import eidos.batch.runner as runner
    from eidos.batch.runner import publish_batch, transform, validate_input
    payload, manifest_path = _release(tmp_path)
    manifest, raw = validate_release(payload, manifest_path)
    content = transform(validate_input(raw))
    root = tmp_path / "out"
    old_at_pointer = Event()
    new_waiting_for_pointer = Event()
    release_old = Event()
    original_atomic_write = runner._atomic_write
    original_lock = runner._publication_lock

    def controlled_atomic_write(path, data):
        if path.name == "current.json" and current_thread().name.endswith("_0"):
            old_at_pointer.set()
            assert release_old.wait(timeout=5)
        return original_atomic_write(path, data)

    @contextmanager
    def observed_lock(output_root, key):
        if key == "current-pointer" and current_thread().name.endswith("_1"):
            new_waiting_for_pointer.set()
        with original_lock(output_root, key):
            yield

    monkeypatch.setattr(runner, "_atomic_write", controlled_atomic_write)
    monkeypatch.setattr(runner, "_publication_lock", observed_lock)

    def publish(run_id, date):
        return publish_batch(transformed=content, output_root=root, manifest=manifest,
                             run_id=run_id, attempt=1, logical_date=date,
                             code_version="abc", schema_version="v1", config_sha256="cfg")
    with ThreadPoolExecutor(max_workers=2, thread_name_prefix="unused") as pool:
        old = pool.submit(lambda: publish("old", "2026-12-10T00:00:00Z"))
        assert old_at_pointer.wait(timeout=5)
        new = pool.submit(lambda: publish("new", "2026-12-11T00:00:00Z"))
        assert new_waiting_for_pointer.wait(timeout=5)
        release_old.set()
        old.result(timeout=5)
        new.result(timeout=5)
    current = json.loads((root / "current.json").read_bytes())
    assert current["run_id"] == "new"


def test_cancel_and_publish_lock_order_is_fail_closed(tmp_path: Path, monkeypatch) -> None:
    from concurrent.futures import ThreadPoolExecutor
    from contextlib import contextmanager
    from threading import Event, current_thread
    import eidos.batch.runner as runner
    from eidos.batch.release import validate_release
    from eidos.batch.runner import BatchCancelled, publish_batch, request_cancellation, transform, validate_input
    payload, manifest_path = _release(tmp_path)
    manifest, raw = validate_release(payload, manifest_path)
    content = transform(validate_input(raw))
    original_lock = runner._publication_lock

    def exercise(root: Path, run_id: str, winner: str) -> None:
        winner_inside = Event()
        loser_waiting = Event()
        release_winner = Event()
        safe_id = runner._safe_run_id(run_id)

        @contextmanager
        def controlled_lock(output_root, key):
            name = current_thread().name
            if key == safe_id and name.endswith("_1"):
                loser_waiting.set()
            with original_lock(output_root, key):
                if key == safe_id and name.endswith("_0"):
                    winner_inside.set()
                    assert release_winner.wait(timeout=5)
                yield

        monkeypatch.setattr(runner, "_publication_lock", controlled_lock)

        def publish():
            return publish_batch(transformed=content, output_root=root, manifest=manifest,
                                 run_id=run_id, attempt=1, logical_date="2026-12-11T00:00:00Z",
                                 code_version="abc", schema_version="v1", config_sha256="cfg")

        def cancel():
            return request_cancellation(output_root=root, run_id=run_id)

        first_action, second_action = (cancel, publish) if winner == "cancel" else (publish, cancel)
        with ThreadPoolExecutor(max_workers=2, thread_name_prefix="race") as pool:
            first = pool.submit(first_action)
            assert winner_inside.wait(timeout=5)
            second = pool.submit(second_action)
            assert loser_waiting.wait(timeout=5)
            release_winner.set()
            if winner == "cancel":
                first.result(timeout=5)
                with pytest.raises(BatchCancelled):
                    second.result(timeout=5)
                assert not (root / "current.json").exists()
                assert not list((root / "batches").glob("*.json"))
                assert not list((root / "lineage").glob("*.json"))
            else:
                first.result(timeout=5)
                assert second.result(timeout=5) == {"accepted": False, "reason": "already_published"}
                assert json.loads((root / "current.json").read_bytes())["run_id"] == run_id
                assert len(list((root / "batches").glob("*.json"))) == 1
                assert len(list((root / "lineage").glob("*.json"))) == 1

    exercise(tmp_path / "cancel-first", "cancel-first", "cancel")
    exercise(tmp_path / "publish-first", "publish-first", "publish")


def test_cancellation_marker_is_validated_and_idempotent(tmp_path: Path) -> None:
    from hashlib import sha256
    from eidos.batch.runner import request_cancellation

    root = tmp_path / "out"
    with pytest.raises(BatchError, match="non-empty"):
        request_cancellation(output_root=root, run_id=" ")
    first = request_cancellation(output_root=root, run_id="cancel-id")
    marker = root / "cancellations" / f"{sha256(b'cancel-id').hexdigest()}.json"
    before = marker.read_bytes()
    second = request_cancellation(output_root=root, run_id="cancel-id")
    assert first == second == {"accepted": True, "reason": "cancelled_before_publish"}
    assert marker.read_bytes() == before
    marker.write_text('{"accepted":true,"run_id":"other"}\n')
    corrupted = marker.read_bytes()
    with pytest.raises(BatchError, match="marker is corrupt or conflicts"):
        request_cancellation(output_root=root, run_id="cancel-id")
    assert marker.read_bytes() == corrupted


def test_partial_artifact_stage_leaves_no_final_and_retry_recovers(tmp_path: Path, monkeypatch) -> None:
    import eidos.batch.runner as runner
    from eidos.batch.release import validate_release
    from eidos.batch.runner import publish_batch, transform, validate_input
    payload, manifest_path = _release(tmp_path)
    manifest, raw = validate_release(payload, manifest_path)
    content = transform(validate_input(raw))
    root = tmp_path / "out"
    prior = publish_batch(transformed=content, output_root=root, manifest=manifest, run_id="prior",
                          attempt=1, logical_date="2026-12-11T00:00:00Z", code_version="abc",
                          schema_version="v1", config_sha256="cfg")
    previous_pointer = (root / "current.json").read_bytes()
    hidden_before = {path.relative_to(root) for path in root.rglob(".*") if path.is_file()}
    original_write = runner.os.write
    immutable_write_count = 0

    def fail_second_stage(fd, data):
        nonlocal immutable_write_count
        immutable_write_count += 1
        if immutable_write_count == 2:
            original_write(fd, data[: max(1, len(data) // 2)])
            raise OSError("injected interruption during artifact staging")
        return original_write(fd, data)

    monkeypatch.setattr(runner.os, "write", fail_second_stage)
    with pytest.raises(OSError, match="injected interruption"):
        publish_batch(transformed=content, output_root=root, manifest=manifest,
                      run_id="partial-run", attempt=1, logical_date="2026-12-12T00:00:00Z",
                      code_version="abc", schema_version="v1", config_sha256="cfg")
    monkeypatch.setattr(runner.os, "write", original_write)
    assert (root / "current.json").read_bytes() == previous_pointer
    assert len(list((root / "batches").glob("*.json"))) == 1
    assert len(list((root / "lineage").glob("*.json"))) == 1
    hidden_after = {path.relative_to(root) for path in root.rglob(".*") if path.is_file()}
    assert hidden_after == hidden_before

    recovered = publish_batch(transformed=content, output_root=root, manifest=manifest,
                              run_id="partial-run", attempt=2, logical_date="2026-12-12T00:00:00Z",
                              code_version="abc", schema_version="v1", config_sha256="cfg")
    assert recovered["artifact_sha256"] == prior["artifact_sha256"]
    assert json.loads((root / "current.json").read_bytes())["run_id"] == "partial-run"


def test_partial_intent_stage_leaves_no_final_and_retry_recovers(tmp_path: Path, monkeypatch) -> None:
    import eidos.batch.runner as runner
    from eidos.batch.release import validate_release
    from eidos.batch.runner import publish_batch, transform, validate_input
    payload, manifest_path = _release(tmp_path)
    manifest, raw = validate_release(payload, manifest_path)
    content = transform(validate_input(raw))
    root = tmp_path / "out"
    original_write = runner.os.write
    def interrupt(fd, data):
        original_write(fd, data[: max(1, len(data) // 2)])
        raise OSError("injected interruption during intent staging")
    monkeypatch.setattr(runner.os, "write", interrupt)
    with pytest.raises(OSError, match="intent staging"):
        publish_batch(transformed=content, output_root=root, manifest=manifest,
                      run_id="partial-intent", attempt=1, logical_date="2026-12-12T00:00:00Z",
                      code_version="abc", schema_version="v1", config_sha256="cfg")
    monkeypatch.setattr(runner.os, "write", original_write)
    assert not list((root / "intents").glob("*.json"))
    assert not list((root / "batches").glob("*.json"))
    assert not list((root / "lineage").glob("*.json"))
    assert {path for path in root.rglob(".*") if path.is_file()} == set()
    result = publish_batch(transformed=content, output_root=root, manifest=manifest,
                           run_id="partial-intent", attempt=2, logical_date="2026-12-12T00:00:00Z",
                           code_version="abc", schema_version="v1", config_sha256="cfg")
    assert (root / result["artifact"]).is_file()
    assert json.loads((root / "current.json").read_bytes())["run_id"] == "partial-intent"
