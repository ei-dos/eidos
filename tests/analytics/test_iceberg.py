from __future__ import annotations

from copy import deepcopy
from dataclasses import replace
from datetime import datetime, timezone
import json
from pathlib import Path
from threading import Event, Thread, current_thread

import pytest

pytest.importorskip("pyiceberg")
pytest.importorskip("pyarrow")

import eidos.analytics.aggregation as aggregation
import eidos.analytics.iceberg as iceberg
from eidos.analytics.aggregation import AnalyticsGateError
from eidos.analytics.iceberg import (
    ICEBERG_IDENTIFIER,
    _intent,
    _catalog,
    run_iceberg_aggregation,
)
from eidos.analytics.rights import RightsGateDecision


FIXTURES = Path(__file__).parent / "fixtures"
PAYLOAD = FIXTURES / "synthetic_observation_release.json"
RIGHTS = FIXTURES / "synthetic_observation_rights.json"
PROFILE = FIXTURES / "synthetic_observation_profile.json"
PAYLOAD_V2 = FIXTURES / "synthetic_observation_release_v2.json"
RIGHTS_V2 = FIXTURES / "synthetic_observation_rights_v2.json"
PROFILE_V2 = FIXTURES / "synthetic_observation_profile_v2.json"
EVALUATED_AT = datetime(2026, 12, 14, 6, tzinfo=timezone.utc)
CODE = "eidos62-synthetic-iceberg-v1"
CONFIG_A = "a" * 64
CONFIG_B = "b" * 64


def _paths(root: Path) -> dict[str, Path]:
    return {
        "catalog_path": root / "catalog.sqlite",
        "warehouse_path": root / "warehouse",
        "current_path": root / "current.json",
        "lineage_dir": root / "lineage",
    }


def _run(root: Path, **overrides):
    args = {
        "payload_path": PAYLOAD,
        "rights_manifest_path": RIGHTS,
        "profile_path": PROFILE,
        **_paths(root),
        "evaluated_at": EVALUATED_AT,
        "data_interval_end": datetime(2026, 12, 14, 9, tzinfo=timezone.utc),
        "code_version": CODE,
        "config_sha256": CONFIG_A,
    }
    args.update(overrides)
    return run_iceberg_aggregation(**args)


def _table(root: Path):
    paths = _paths(root)
    catalog = _catalog(paths["catalog_path"], paths["warehouse_path"])
    return catalog.load_table(ICEBERG_IDENTIFIER)


def test_local_sqlite_iceberg_replay_and_changed_config_create_expected_snapshots(tmp_path: Path) -> None:
    first = _run(tmp_path)
    first_current = first.current_path.read_bytes()
    first_lineage = first.lineage_path.read_bytes()
    assert first.snapshot_created is True
    assert len(_table(tmp_path).snapshots()) == 1

    replay = _run(tmp_path)
    assert replay.snapshot_created is False
    assert replay.snapshot_id == first.snapshot_id
    assert replay.intent_sha256 == first.intent_sha256
    assert replay.lineage_sha256 == first.lineage_sha256
    assert len(_table(tmp_path).snapshots()) == 1
    assert first.current_path.read_bytes() == first_current
    assert first.lineage_path.read_bytes() == first_lineage

    table = _table(tmp_path)
    aggregate = table.scan(snapshot_id=first.snapshot_id).to_arrow()
    assert aggregate.num_rows > 0
    assert {"analysis_unit_id", "source_id", "evidence_span"}.isdisjoint(aggregate.column_names)
    assert aggregate["intent_sha256"].to_pylist() == [first.intent_sha256] * aggregate.num_rows
    assert table.snapshots()[0].summary["eidos.intent_sha256"] == first.intent_sha256

    snapshot_count_before_new_intent = len(_table(tmp_path).snapshots())
    changed_config = _run(tmp_path, config_sha256=CONFIG_B)
    assert changed_config.snapshot_created is True
    assert changed_config.snapshot_id != first.snapshot_id
    assert changed_config.intent_sha256 != first.intent_sha256
    assert changed_config.lineage_path != first.lineage_path
    assert len(_table(tmp_path).snapshots()) == snapshot_count_before_new_intent + 1
    active_rows = _table(tmp_path).scan(snapshot_id=changed_config.snapshot_id).to_arrow()
    assert len(active_rows) == 2 * aggregate.num_rows
    assert active_rows["intent_sha256"].to_pylist().count(changed_config.intent_sha256) == aggregate.num_rows
    current_after_new_version = changed_config.current_path.read_bytes()

    # Replaying an older intent is idempotent and cannot move the active
    # pointer backward from the newer committed snapshot.
    replay_old = _run(tmp_path)
    assert replay_old.snapshot_created is False
    assert len(_table(tmp_path).snapshots()) == snapshot_count_before_new_intent + 1
    assert changed_config.current_path.read_bytes() == current_after_new_version
    assert json.loads(current_after_new_version)["snapshot_id"] == changed_config.snapshot_id


def test_second_approved_source_creates_distinct_snapshot_lineage_and_preserves_first_replay(
    tmp_path: Path,
) -> None:
    first = _run(tmp_path)
    first_lineage = first.lineage_path.read_bytes()
    first_pointer = first.current_path.read_bytes()

    second = _run(
        tmp_path,
        payload_path=PAYLOAD_V2,
        rights_manifest_path=RIGHTS_V2,
        profile_path=PROFILE_V2,
    )
    assert second.snapshot_created is True
    assert second.snapshot_id != first.snapshot_id
    assert second.intent_sha256 != first.intent_sha256
    assert second.lineage_path != first.lineage_path
    assert len(_table(tmp_path).snapshots()) == 2
    pointer_after_second_publish = second.current_path.read_bytes()

    lineage = json.loads(second.lineage_path.read_bytes())
    assert lineage["source_id"] == "invented:synthetic-observation-profile-v2"
    assert lineage["source_revision"] == "invented-revision-2"
    assert lineage["source_sha256"] == "a085d20c282527000dd2e5f6ce64f365a6819f0e65c987996770f00f0b432bea"
    assert lineage["rights_manifest_sha256"] == "642181c18ec6eebcf18fb5e4ea11b943cf413faf7eca40adc7979ef58524e19d"
    assert lineage["m2_profile_id"] == "synthetic-observation-profile-v2"
    assert lineage["m2_profile_version"] == "v2"
    assert lineage["m2_profile_sha256"] == "1d815221969864c5f315e8778711c7c7be7dc734072111cea3c8b9df3de9fb97"
    assert second.current_path.read_bytes() != first_pointer
    current = json.loads(second.current_path.read_bytes())
    assert current["snapshot_id"] == second.snapshot_id
    assert current["source_sha256"] == lineage["source_sha256"]

    table = _table(tmp_path)
    rows = table.scan(snapshot_id=second.snapshot_id).to_arrow()
    source_rows = [row for row in rows.to_pylist() if row["intent_sha256"] == second.intent_sha256]
    assert len(source_rows) == 12
    metrics = {(row["metric_id"], row["dimension_id"]): row["value"] for row in source_rows}
    assert metrics[("N", "all")] == 12.0
    assert metrics[("K", "all")] == 11.0
    assert metrics[("category_count", "fixture-category-a")] == 5.0
    assert metrics[("category_count", "fixture-category-b")] == 6.0

    # Replaying the first approved source remains idempotent after the second
    # source has become current; it cannot change the pointer or lineage.
    replay_first = _run(tmp_path)
    assert replay_first.snapshot_created is False
    assert replay_first.snapshot_id == first.snapshot_id
    assert len(_table(tmp_path).snapshots()) == 2
    assert replay_first.current_path.read_bytes() == pointer_after_second_publish
    assert first.lineage_path.read_bytes() == first_lineage


def test_source_and_config_changes_have_distinct_intent_fingerprints(tmp_path: Path) -> None:
    from eidos.analytics.aggregation import _prepare_aggregate

    prepared = _prepare_aggregate(
        payload_path=PAYLOAD,
        rights_manifest_path=RIGHTS,
        profile_path=PROFILE,
        evaluated_at=EVALUATED_AT,
        code_version=CODE,
        config_sha256=CONFIG_A,
    )
    aggregate_sha = "e" * 64
    base_intent, _ = _intent(prepared, code_version=CODE, config_sha256=CONFIG_A,
                             aggregate_sha256=aggregate_sha)
    config_intent, _ = _intent(prepared, code_version=CODE, config_sha256=CONFIG_B,
                               aggregate_sha256=aggregate_sha)
    changed_profile = deepcopy(prepared.profile)
    changed_profile["rights_binding"]["source_sha256"] = "f" * 64
    changed_source = replace(prepared, profile=changed_profile)
    source_intent, _ = _intent(changed_source, code_version=CODE, config_sha256=CONFIG_A,
                               aggregate_sha256=aggregate_sha)

    assert len({base_intent, config_intent, source_intent}) == 3



def test_same_manifest_retry_and_historical_backfill_keep_current_ordered_by_reference(tmp_path: Path) -> None:
    newer_reference = datetime(2026, 12, 14, 9, 30, tzinfo=timezone.utc)
    older_reference = datetime(2026, 12, 14, 9, 15, tzinfo=timezone.utc)
    newer = _run(tmp_path, data_interval_end=newer_reference, run_id="m6-newer-run")
    current_after_newer = newer.current_path.read_bytes()
    snapshot_count = len(_table(tmp_path).snapshots())

    backfill = _run(tmp_path, data_interval_end=older_reference, run_id="m6-backfill-run")
    assert backfill.snapshot_created is True
    assert backfill.aggregate_sha256 == newer.aggregate_sha256
    assert len(_table(tmp_path).snapshots()) == snapshot_count + 1
    assert backfill.current_path.read_bytes() == current_after_newer
    backfill_report = json.loads(backfill.lineage_path.read_bytes())["quality_report"]
    assert backfill_report["freshness_reference"] == "2026-12-14T09:15:00Z"
    assert backfill_report["freshness_reference_kind"] == "data_interval_end"

    retry = _run(tmp_path, data_interval_end=older_reference, run_id="m6-backfill-run")
    assert retry.snapshot_created is False
    assert retry.snapshot_id == backfill.snapshot_id
    assert retry.aggregate_sha256 == backfill.aggregate_sha256
    assert len(_table(tmp_path).snapshots()) == snapshot_count + 1
    assert retry.current_path.read_bytes() == current_after_newer



def test_legacy_current_blocks_older_m6_backfill_and_replay(tmp_path: Path, monkeypatch) -> None:
    first = _run(tmp_path, data_interval_end=datetime(2026, 12, 14, 9, 30, tzinfo=timezone.utc),
                 run_id="legacy-current-seed")
    current_before = first.current_path.read_bytes()
    snapshots_before = len(_table(tmp_path).snapshots())
    real_catalog = iceberg._catalog

    class LegacySnapshot:
        def __init__(self, wrapped):
            self._wrapped = wrapped
            self.snapshot_id = wrapped.snapshot_id
            self.summary = dict(wrapped.summary.additional_properties) if wrapped.summary else {}
            self.summary.pop(iceberg._FRESHNESS_PROPERTY, None)

    class LegacyTable:
        def __init__(self, wrapped):
            self._wrapped = wrapped

        def snapshots(self):
            return [LegacySnapshot(snapshot) for snapshot in self._wrapped.snapshots()]

        def snapshot_by_id(self, snapshot_id):
            snapshot = self._wrapped.snapshot_by_id(snapshot_id)
            return LegacySnapshot(snapshot) if snapshot is not None else None

        def __getattr__(self, name):
            return getattr(self._wrapped, name)

    class LegacyCatalog:
        def __init__(self, wrapped):
            self._wrapped = wrapped

        def load_table(self, identifier):
            return LegacyTable(self._wrapped.load_table(identifier))

        def __getattr__(self, name):
            return getattr(self._wrapped, name)

    monkeypatch.setattr(iceberg, "_catalog",
                        lambda catalog_path, warehouse_path: LegacyCatalog(
                            real_catalog(catalog_path, warehouse_path)))
    older_reference = datetime(2026, 12, 14, 9, 15, tzinfo=timezone.utc)
    backfill = _run(tmp_path, data_interval_end=older_reference, run_id="legacy-older-backfill")
    assert backfill.snapshot_created is True
    assert backfill.aggregate_sha256 == first.aggregate_sha256
    assert backfill.lineage_path.exists()
    assert backfill.current_path.read_bytes() == current_before
    assert len(_table(tmp_path).snapshots()) == snapshots_before + 1

    replay = _run(tmp_path, data_interval_end=older_reference, run_id="legacy-older-backfill")
    assert replay.snapshot_created is False
    assert replay.snapshot_id == backfill.snapshot_id
    assert replay.lineage_sha256 == backfill.lineage_sha256
    assert replay.current_path.read_bytes() == current_before
    assert len(_table(tmp_path).snapshots()) == snapshots_before + 1


def test_fault_before_iceberg_commit_preserves_current_and_creates_no_partial_snapshot(
    tmp_path: Path, monkeypatch
) -> None:
    from pyiceberg.table import Table

    first = _run(tmp_path)
    current_before = first.current_path.read_bytes()
    snapshots_before = [snapshot.snapshot_id for snapshot in _table(tmp_path).snapshots()]
    files_before = {path.relative_to(tmp_path / "warehouse") for path in
                    (tmp_path / "warehouse").rglob("*") if path.is_file()}

    def fail_before_commit(self, *args, **kwargs):
        raise OSError("injected pre-commit failure")

    monkeypatch.setattr(Table, "append", fail_before_commit)
    with pytest.raises(OSError, match="injected pre-commit failure"):
        _run(tmp_path, config_sha256=CONFIG_B)

    assert first.current_path.read_bytes() == current_before
    assert [snapshot.snapshot_id for snapshot in _table(tmp_path).snapshots()] == snapshots_before
    assert {path.relative_to(tmp_path / "warehouse") for path in
            (tmp_path / "warehouse").rglob("*") if path.is_file()} == files_before
    assert len(list((tmp_path / "lineage").glob("*.json"))) == 1


def test_fault_after_append_keeps_old_current_and_retry_promotes_existing_snapshot(
    tmp_path: Path, monkeypatch
) -> None:
    first = _run(tmp_path)
    current_before = first.current_path.read_bytes()
    table_before = _table(tmp_path)
    prior_rows = table_before.scan(snapshot_id=first.snapshot_id).to_arrow()
    snapshot_count_before = len(table_before.snapshots())

    original_replace = iceberg._replace_current
    injected = False

    def fail_once_before_pointer(path: Path, content: bytes) -> None:
        nonlocal injected
        if not injected:
            injected = True
            raise OSError("injected failure after append before current pointer")
        original_replace(path, content)

    monkeypatch.setattr(iceberg, "_replace_current", fail_once_before_pointer)
    with pytest.raises(OSError, match="after append before current pointer"):
        _run(tmp_path, config_sha256=CONFIG_B)

    assert injected is True
    assert first.current_path.read_bytes() == current_before
    table_after_failure = _table(tmp_path)
    assert len(table_after_failure.snapshots()) == snapshot_count_before + 1
    old_pointer = json.loads(first.current_path.read_bytes())
    assert old_pointer["snapshot_id"] == first.snapshot_id
    assert table_after_failure.scan(snapshot_id=old_pointer["snapshot_id"]).to_arrow().equals(prior_rows)
    assert len(list((tmp_path / "lineage").glob("*.json"))) == 2
    assert not (tmp_path / "quarantine").exists()

    recovered = _run(tmp_path, config_sha256=CONFIG_B)
    assert recovered.snapshot_created is False
    assert recovered.snapshot_id != first.snapshot_id
    assert len(_table(tmp_path).snapshots()) == snapshot_count_before + 1
    assert len(list((tmp_path / "lineage").glob("*.json"))) == 2
    current = json.loads(recovered.current_path.read_bytes())
    assert current["snapshot_id"] == recovered.snapshot_id
    recovered_rows = _table(tmp_path).scan(snapshot_id=recovered.snapshot_id).to_arrow()
    assert recovered_rows["intent_sha256"].to_pylist().count(recovered.intent_sha256) == prior_rows.num_rows


def test_concurrent_same_intent_replay_is_serialized_by_catalog_flock(
    tmp_path: Path, monkeypatch
) -> None:
    first_inside_intent_check = Event()
    release_first_intent_check = Event()
    second_flock_attempt = Event()
    second_inside_intent_check = Event()
    original_flock = iceberg.fcntl.flock
    original_find = iceberg._find_intent_snapshot
    outcomes = []
    errors = []

    def observe_flock(fd, operation):
        if current_thread().name == "iceberg-replay-2" and operation == iceberg.fcntl.LOCK_EX:
            second_flock_attempt.set()
        return original_flock(fd, operation)

    def pause_first_find(table, intent_sha256, expected):
        if current_thread().name == "iceberg-replay-1" and not first_inside_intent_check.is_set():
            first_inside_intent_check.set()
            assert release_first_intent_check.wait(timeout=5)
        elif current_thread().name == "iceberg-replay-2":
            second_inside_intent_check.set()
        return original_find(table, intent_sha256, expected)

    monkeypatch.setattr(iceberg.fcntl, "flock", observe_flock)
    monkeypatch.setattr(iceberg, "_find_intent_snapshot", pause_first_find)

    def invoke():
        try:
            outcomes.append(_run(tmp_path))
        except BaseException as exc:  # propagate worker errors after join
            errors.append(exc)

    first_thread = Thread(target=invoke, name="iceberg-replay-1")
    second_thread = Thread(target=invoke, name="iceberg-replay-2")
    first_thread.start()
    assert first_inside_intent_check.wait(timeout=5)
    second_thread.start()
    second_entered_intent_check = None
    try:
        assert second_flock_attempt.wait(timeout=5)
        second_entered_intent_check = second_inside_intent_check.wait(timeout=0.1)
    finally:
        release_first_intent_check.set()
        first_thread.join(timeout=10)
        second_thread.join(timeout=10)

    assert second_entered_intent_check is False
    assert not first_thread.is_alive()
    assert not second_thread.is_alive()
    assert errors == []
    assert len(outcomes) == 2
    assert len({result.snapshot_id for result in outcomes}) == 1
    assert sorted(result.snapshot_created for result in outcomes) == [False, True]
    assert len(_table(tmp_path).snapshots()) == 1
    current = json.loads((tmp_path / "current.json").read_bytes())
    assert current["snapshot_id"] == outcomes[0].snapshot_id


@pytest.mark.parametrize(
    ("payload", "rights", "profile"),
    ((PAYLOAD, RIGHTS, PROFILE), (PAYLOAD_V2, RIGHTS_V2, PROFILE_V2)),
)
def test_m4_read_denial_prevents_source_open(
    tmp_path: Path, monkeypatch, payload: Path, rights: Path, profile: Path
) -> None:
    original_authorize = aggregation._authorize
    payload_opened = False
    original_read_bytes = Path.read_bytes

    def deny_read(*args, **kwargs):
        result = original_authorize(*args, **kwargs)
        return RightsGateDecision(
            read_transform=replace(result.read_transform, allowed=False,
                                   reason_codes=("read_transform_not_granted",)),
            local_publication=result.local_publication,
        )

    def track_payload(path: Path) -> bytes:
        nonlocal payload_opened
        if path.resolve() == payload.resolve():
            payload_opened = True
        return original_read_bytes(path)

    monkeypatch.setattr(aggregation, "_authorize", deny_read)
    monkeypatch.setattr(Path, "read_bytes", track_payload)
    with pytest.raises(AnalyticsGateError, match="M4 denied source read/transform"):
        _run(tmp_path, payload_path=payload, rights_manifest_path=rights, profile_path=profile)
    assert payload_opened is False
    assert not (tmp_path / "current.json").exists()
    assert not (tmp_path / "catalog.sqlite").exists()


def test_manifest_change_after_calculation_blocks_iceberg_publication(tmp_path: Path, monkeypatch) -> None:
    original_rights_bytes = RIGHTS.read_bytes()
    revoked_manifest = json.loads(original_rights_bytes)
    revoked_manifest["local_publication_allowed"] = False
    revoked_rights_bytes = json.dumps(revoked_manifest, sort_keys=True).encode()
    publication_revoked = False
    original_statistics = aggregation._duckdb_statistics
    original_read_bytes = Path.read_bytes

    def current_rights(path: Path) -> bytes:
        if path.resolve() == RIGHTS.resolve() and publication_revoked:
            return revoked_rights_bytes
        return original_read_bytes(path)

    def revoke_after_calculation(units, profile):
        nonlocal publication_revoked
        result = original_statistics(units, profile)
        publication_revoked = True
        return result

    monkeypatch.setattr(Path, "read_bytes", current_rights)
    monkeypatch.setattr(aggregation, "_duckdb_statistics", revoke_after_calculation)
    with pytest.raises(AnalyticsGateError, match="M4 manifest changed before local publication"):
        _run(tmp_path)

    assert not (tmp_path / "current.json").exists()
    assert not list((tmp_path / "lineage").glob("*.json"))
    table = _table(tmp_path)
    assert table.snapshots() == []
    assert not list((tmp_path / "warehouse").rglob("*.parquet"))


def test_m4_publication_denial_prevents_iceberg_snapshot(tmp_path: Path, monkeypatch) -> None:
    original_authorize = aggregation._authorize
    calls = 0

    def allow_read_deny_publication(*args, **kwargs):
        nonlocal calls
        calls += 1
        result = original_authorize(*args, **kwargs)
        if calls == 1:
            return result
        return RightsGateDecision(
            read_transform=result.read_transform,
            local_publication=replace(result.local_publication, allowed=False,
                                      reason_codes=("local_publication_not_granted",)),
        )

    monkeypatch.setattr(aggregation, "_authorize", allow_read_deny_publication)
    with pytest.raises(AnalyticsGateError, match="M4 denied local aggregate publication"):
        _run(tmp_path)

    assert calls == 2
    assert not (tmp_path / "current.json").exists()
    assert not list((tmp_path / "lineage").glob("*.json"))
    assert _table(tmp_path).snapshots() == []
