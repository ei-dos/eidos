from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path

import pytest

from eidos.batch.quality import (
    FRESHNESS_MAX_AGE,
    evaluate_batch_quality,
    resolve_freshness_reference,
)
from eidos.batch.release import ReleaseError, freeze_release
from eidos.batch.runner import BatchError, run_batch
from eidos.batch.runner import publish_batch as _publish_batch_impl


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


def _publish(*, source_payload: bytes, **kwargs):
    logical_date = datetime.fromisoformat(kwargs["logical_date"].replace("Z", "+00:00"))
    report = evaluate_batch_quality(
        source_payload=source_payload,
        artifact_payload=kwargs["transformed"],
        manifest=kwargs["manifest"],
        freshness_reference=logical_date,
        freshness_reference_kind="logical_date",
    ).as_dict()
    return _publish_batch_impl(**kwargs, quality_report=report)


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
                  run_id="intent-1", attempt=1, logical_date="2026-12-12T00:00:00Z",
                  code_version="abc", schema_version="v1",
                  config_sha256="cfg")
    assert not (tmp_path / "out/current.json").exists()


def test_same_intent_publish_replay_reuses_artifact_and_preserves_last_success(tmp_path: Path) -> None:
    payload, manifest = _release(tmp_path)
    root = tmp_path / "out"
    first = run_batch(payload_path=payload, manifest_path=manifest, output_root=root,
                      run_id="intent-1", attempt=1, logical_date="2026-12-12T00:00:00Z",
                      code_version="abc", schema_version="v1",
                      config_sha256="cfg")
    second = run_batch(payload_path=payload, manifest_path=manifest, output_root=root,
                       run_id="intent-1", attempt=2, logical_date="2026-12-12T00:00:00Z",
                       code_version="abc", schema_version="v1",
                       config_sha256="cfg")
    assert first["artifact_sha256"] == second["artifact_sha256"]
    assert first["quality_decision_id"] == second["quality_decision_id"]
    previous = (root / "current.json").read_bytes()
    def fail(_doc):
        raise RuntimeError("transform failed")
    with pytest.raises(RuntimeError):
        run_batch(payload_path=payload, manifest_path=manifest, output_root=root,
                  run_id="intent-2", attempt=1, logical_date="2026-12-12T00:00:00Z",
                  code_version="abc", schema_version="v1",
                  config_sha256="cfg", transform_fn=fail)
    assert (root / "current.json").read_bytes() == previous


def test_conflicting_run_intent_leaves_publication_unchanged(tmp_path: Path) -> None:
    payload, manifest = _release(tmp_path)
    root = tmp_path / "out"
    first = run_batch(payload_path=payload, manifest_path=manifest, output_root=root,
                      run_id="unsafe/run:1", attempt=1, logical_date="2026-12-12T00:00:00Z",
                      code_version="abc", schema_version="v1",
                      config_sha256="cfg")
    before = {str(p.relative_to(root)): p.read_bytes() for p in root.rglob("*") if p.is_file()}
    with pytest.raises(BatchError, match="different immutable intent"):
        run_batch(payload_path=payload, manifest_path=manifest, output_root=root,
                  run_id="unsafe/run:1", attempt=2, logical_date="2026-12-12T00:00:00Z",
                  code_version="abc", schema_version="v1",
                  config_sha256="changed")
    after = {str(p.relative_to(root)): p.read_bytes() for p in root.rglob("*") if p.is_file()}
    assert before == after
    assert first["run_id"] == "unsafe/run:1"


def test_older_logical_date_backfill_does_not_promote_current(tmp_path: Path) -> None:
    from eidos.batch.release import validate_release
    from eidos.batch.runner import transform, validate_input
    payload, manifest_path = _release(tmp_path)
    manifest, raw = validate_release(payload, manifest_path)
    transformed = transform(validate_input(raw))
    root = tmp_path / "out"
    _publish(source_payload=raw, transformed=transformed, output_root=root, manifest=manifest,
             run_id="later", attempt=1, logical_date="2026-12-14T00:00:00Z",
             code_version="abc", schema_version="v1", config_sha256="cfg")
    current = (root / "current.json").read_bytes()
    _publish(source_payload=raw, transformed=transformed, output_root=root, manifest=manifest,
             run_id="historical", attempt=1, logical_date="2026-12-13T00:00:00Z",
             code_version="abc", schema_version="v1", config_sha256="cfg")
    assert (root / "current.json").read_bytes() == current
    assert len(list((root / "batches").glob("*.json"))) == 2


def test_cooperative_cancel_before_publish_preserves_last_success(tmp_path: Path) -> None:
    from eidos.batch.release import validate_release
    from eidos.batch.runner import (
        BatchCancelled,
        request_cancellation,
        transform,
        validate_input,
    )
    payload, manifest_path = _release(tmp_path)
    manifest, raw = validate_release(payload, manifest_path)
    transformed = transform(validate_input(raw))
    root = tmp_path / "out"
    prior = _publish(source_payload=raw, transformed=transformed, output_root=root, manifest=manifest,
                     run_id="prior", attempt=1, logical_date="2026-12-11T00:00:00Z",
                     code_version="abc", schema_version="v1", config_sha256="cfg")
    pointer_before = (root / "current.json").read_bytes()
    cancelled = request_cancellation(output_root=root, run_id="cancel-me")
    assert cancelled == {"accepted": True, "reason": "cancelled_before_publish"}
    with pytest.raises(BatchCancelled, match="cancelled"):
        _publish(source_payload=raw, transformed=transformed, output_root=root, manifest=manifest,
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
    from eidos.batch.runner import transform, validate_input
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
            return _publish(source_payload=raw, transformed=content, output_root=root, manifest=manifest,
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

    import eidos.batch.runner as runner
    from eidos.batch.release import validate_release
    from eidos.batch.runner import transform, validate_input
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
        return _publish(source_payload=raw, transformed=content, output_root=root, manifest=manifest,
                        run_id=run_id, attempt=1, logical_date=date,
                        code_version="abc", schema_version="v1", config_sha256="cfg")
    with ThreadPoolExecutor(max_workers=2, thread_name_prefix="unused") as pool:
        old = pool.submit(lambda: publish("old", "2026-12-12T00:00:00Z"))
        assert old_at_pointer.wait(timeout=5)
        new = pool.submit(lambda: publish("new", "2026-12-13T00:00:00Z"))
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
    from eidos.batch.runner import (
        BatchCancelled,
        request_cancellation,
        transform,
        validate_input,
    )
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
            return _publish(source_payload=raw, transformed=content, output_root=root, manifest=manifest,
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
    from eidos.batch.runner import transform, validate_input
    payload, manifest_path = _release(tmp_path)
    manifest, raw = validate_release(payload, manifest_path)
    content = transform(validate_input(raw))
    root = tmp_path / "out"
    prior = _publish(source_payload=raw, transformed=content, output_root=root, manifest=manifest,
                     run_id="prior", attempt=1, logical_date="2026-12-11T00:00:00Z",
                     code_version="abc", schema_version="v1", config_sha256="cfg")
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
        _publish(source_payload=raw, transformed=content, output_root=root, manifest=manifest,
                 run_id="partial-run", attempt=1, logical_date="2026-12-12T00:00:00Z",
                 code_version="abc", schema_version="v1", config_sha256="cfg")
    monkeypatch.setattr(runner.os, "write", original_write)
    assert (root / "current.json").read_bytes() == previous_pointer
    assert len(list((root / "batches").glob("*.json"))) == 1
    assert len(list((root / "lineage").glob("*.json"))) == 1
    hidden_after = {path.relative_to(root) for path in root.rglob(".*") if path.is_file()}
    assert hidden_after == hidden_before

    recovered = _publish(source_payload=raw, transformed=content, output_root=root, manifest=manifest,
                         run_id="partial-run", attempt=2, logical_date="2026-12-12T00:00:00Z",
                         code_version="abc", schema_version="v1", config_sha256="cfg")
    assert recovered["artifact_sha256"] == prior["artifact_sha256"]
    assert json.loads((root / "current.json").read_bytes())["run_id"] == "partial-run"


def test_partial_intent_stage_leaves_no_final_and_retry_recovers(tmp_path: Path, monkeypatch) -> None:
    import eidos.batch.runner as runner
    from eidos.batch.release import validate_release
    from eidos.batch.runner import transform, validate_input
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
        _publish(source_payload=raw, transformed=content, output_root=root, manifest=manifest,
                 run_id="partial-intent", attempt=1, logical_date="2026-12-12T00:00:00Z",
                 code_version="abc", schema_version="v1", config_sha256="cfg")
    monkeypatch.setattr(runner.os, "write", original_write)
    assert not list((root / "intents").glob("*.json"))
    assert not list((root / "batches").glob("*.json"))
    assert not list((root / "lineage").glob("*.json"))
    assert {path for path in root.rglob(".*") if path.is_file()} == set()
    result = _publish(source_payload=raw, transformed=content, output_root=root, manifest=manifest,
                      run_id="partial-intent", attempt=2, logical_date="2026-12-12T00:00:00Z",
                      code_version="abc", schema_version="v1", config_sha256="cfg")
    assert (root / result["artifact"]).is_file()
    assert json.loads((root / "current.json").read_bytes())["run_id"] == "partial-intent"


def test_m6_quality_failure_is_quarantined_deterministically_before_publish(tmp_path: Path) -> None:
    from eidos.batch.release import validate_release
    from eidos.batch.runner import BatchQualityFailure, quality_gate

    payload_path, manifest_path = _release(tmp_path)
    manifest, source = validate_release(payload_path, manifest_path)
    output_root = tmp_path / "output"
    published = run_batch(
        payload_path=payload_path,
        manifest_path=manifest_path,
        output_root=output_root,
        run_id="m6-last-success",
        attempt=1,
        logical_date="2026-12-12T00:00:00Z",
        code_version="candidate",
        schema_version="batch-record-v1",
        config_sha256="c" * 64,
    )
    prior_pointer = (output_root / "current.json").read_bytes()
    prior_artifacts = sorted((output_root / "batches").glob("*.json"))
    prior_lineage = sorted((output_root / "lineage").glob("*.json"))
    bad_document = json.loads(source)
    bad_document["records"][0]["category"] = None
    bad_artifact = (json.dumps(bad_document, sort_keys=True, separators=(",", ":")) + "\n").encode()
    reference = datetime.fromisoformat("2026-12-12T00:00:00+00:00")

    reports = []
    for _ in range(2):
        with pytest.raises(BatchQualityFailure) as failure:
            quality_gate(
                source_payload=source,
                artifact_payload=bad_artifact,
                manifest=manifest,
                freshness_reference=reference,
                freshness_reference_kind="logical_date",
                output_root=output_root,
            )
        reports.append(failure.value.report)

    assert reports[0] == reports[1]
    assert reports[0]["quality_decision"] == "fail"
    assert reports[0]["quality_decision_id"]
    assert "artifact_schema_invalid" in reports[0]["reason_codes"]
    assert (output_root / "current.json").read_bytes() == prior_pointer
    assert sorted((output_root / "batches").glob("*.json")) == prior_artifacts
    assert sorted((output_root / "lineage").glob("*.json")) == prior_lineage
    quarantined = list((output_root / "quarantine").glob("*.json"))
    assert len(quarantined) == 1
    assert quarantined[0].stem == reports[0]["quality_decision_id"]
    assert b"invented-1" not in quarantined[0].read_bytes()
    assert published["quality_decision_id"] != reports[0]["quality_decision_id"]


def test_run_batch_quarantines_malformed_frozen_source_deterministically(tmp_path: Path) -> None:
    from eidos.batch.runner import BatchQualityFailure

    payload = tmp_path / "malformed-source.json"
    payload.write_bytes(b'{"batch_contract":')
    manifest = tmp_path / "malformed-source.manifest.json"
    freeze_release(
        payload, manifest, release_id="synthetic-malformed-source",
        source_id="synthetic:m6-quality-test", revision="r1",
        kind="synthetic_fixture", rights_basis="local_synthetic",
        rights_reference="PM01 E54 approval; self-authored malformed synthetic test bytes",
        frozen_at="2026-12-11T00:00:00Z",
    )
    output = tmp_path / "output"
    failures = []
    for attempt in (1, 2):
        with pytest.raises(BatchQualityFailure, match="batch quality failed") as failure:
            run_batch(
                payload_path=payload, manifest_path=manifest, output_root=output,
                run_id="malformed-source-run", attempt=attempt,
                logical_date="2026-12-12T00:00:00Z", code_version="candidate",
                schema_version="batch-record-v1", config_sha256="c" * 64,
            )
        failures.append(failure.value.report)

    assert failures[0] == failures[1]
    assert "source_schema_invalid" in failures[0]["reason_codes"]
    assert "artifact_schema_invalid" in failures[0]["reason_codes"]
    quarantine = list((output / "quarantine").glob("*.json"))
    assert len(quarantine) == 1
    assert quarantine[0].stem == failures[0]["quality_decision_id"]
    assert not (output / "current.json").exists()
    assert not list((output / "batches").glob("*.json"))
    assert not list((output / "lineage").glob("*.json"))
    assert not list((output / "intents").glob("*.json"))


def test_m6_freshness_uses_interval_end_or_manual_date_with_fixed_policy(tmp_path: Path) -> None:
    from eidos.batch.release import validate_release

    payload_path, manifest_path = _release(tmp_path)
    manifest, source = validate_release(payload_path, manifest_path)
    logical = datetime.fromisoformat("2026-12-12T00:00:00+00:00")
    interval_end = datetime.fromisoformat("2026-12-13T00:00:00+00:00")

    preferred, kind = resolve_freshness_reference(data_interval_end=interval_end, logical_date=logical)
    fallback, fallback_kind = resolve_freshness_reference(data_interval_end=None, logical_date=logical)
    assert (preferred, kind) == (interval_end, "data_interval_end")
    assert (fallback, fallback_kind) == (logical, "logical_date")
    assert FRESHNESS_MAX_AGE.total_seconds() == 7 * 24 * 60 * 60

    def decide(reference: str):
        return evaluate_batch_quality(
            source_payload=source,
            artifact_payload=source,
            manifest=manifest,
            freshness_reference=datetime.fromisoformat(reference.replace("Z", "+00:00")),
            freshness_reference_kind="logical_date",
        )

    boundary = decide("2026-12-18T00:00:00Z")
    stale_a = decide("2026-12-19T00:00:00Z")
    stale_b = decide("2026-12-19T00:00:00Z")
    future = decide("2026-12-10T23:59:59Z")
    assert boundary.quality_decision == "pass"
    assert stale_a.quality_decision == "fail"
    assert stale_a.quality_decision_id == stale_b.quality_decision_id
    assert "stale_release" in stale_a.reason_codes
    assert "future_frozen_release" in future.reason_codes


def test_m6_quality_checks_frozen_row_count_and_record_identity(tmp_path: Path) -> None:
    payload = (Path(__file__).parents[1] / "fixtures" / "batch_release.json").read_bytes()
    manifest_path = Path(__file__).parents[1] / "fixtures" / "batch_release.manifest.json"
    from eidos.batch.release import ReleaseManifest
    manifest = ReleaseManifest(**json.loads(manifest_path.read_bytes()))
    source = payload
    source_doc = json.loads(source)
    assert len(source_doc["records"]) == 2
    short_artifact = dict(source_doc, records=source_doc["records"][:1])
    short_bytes = (json.dumps(short_artifact, sort_keys=True, separators=(",", ":")) + "\n").encode()
    changed_identity = dict(source_doc)
    changed_identity["records"] = [dict(record) for record in source_doc["records"]]
    changed_identity["records"][0]["record_id"] = "invented-other"
    changed_bytes = (json.dumps(changed_identity, sort_keys=True, separators=(",", ":")) + "\n").encode()
    changed_batch = dict(source_doc, batch_id="synthetic:other-batch")
    changed_batch_bytes = (json.dumps(changed_batch, sort_keys=True, separators=(",", ":")) + "\n").encode()
    reference = datetime.fromisoformat("2026-12-12T00:00:00+00:00")

    row_count_report = evaluate_batch_quality(
        source_payload=source, artifact_payload=short_bytes, manifest=manifest,
        freshness_reference=reference, freshness_reference_kind="logical_date")
    identity_report = evaluate_batch_quality(
        source_payload=source, artifact_payload=changed_bytes, manifest=manifest,
        freshness_reference=reference, freshness_reference_kind="logical_date")
    batch_report = evaluate_batch_quality(
        source_payload=source, artifact_payload=changed_batch_bytes, manifest=manifest,
        freshness_reference=reference, freshness_reference_kind="logical_date")
    assert "row_count_mismatch" in row_count_report.reason_codes
    assert "record_identity_mismatch" in identity_report.reason_codes
    assert "batch_identity_mismatch" in batch_report.reason_codes
