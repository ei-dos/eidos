from __future__ import annotations

import json
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path

import duckdb
import pytest

import eidos.analytics.aggregation as aggregation
from eidos.analytics import source_profile
from eidos.analytics.aggregation import (
    AnalyticsGateError,
    AnalyticsInputError,
    _aggregate_rows,
    _load_profile,
    _normalize_units,
    _statistics,
    _Unit,
    run_aggregation,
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
CODE = "synthetic-test-code-v1"
CONFIG = "c" * 64


def _run(output: Path, **overrides):
    args = {
        "payload_path": PAYLOAD,
        "rights_manifest_path": RIGHTS,
        "profile_path": PROFILE,
        "artifact_path": output,
        "evaluated_at": EVALUATED_AT,
        "data_interval_end": datetime(2026, 12, 14, 9, tzinfo=timezone.utc),
        "code_version": CODE,
        "config_sha256": CONFIG,
    }
    args.update(overrides)
    return run_aggregation(**args)


def test_frozen_m4_m2_metadata_passes_and_duckdb_writes_aggregate_only_parquet(tmp_path: Path) -> None:
    result = _run(tmp_path / "aggregate.parquet")

    assert result.duckdb_version == "2.0.0"
    with duckdb.connect(":memory:") as connection:
        rows = connection.execute(
            "SELECT metric_id, dimension_id, value, value_state, numerator, denominator "
            "FROM read_parquet(?) ORDER BY metric_id, dimension_id",
            [str(result.artifact_path)],
        ).fetchall()
        columns = [row[0] for row in connection.execute(
            "DESCRIBE SELECT * FROM read_parquet(?)", [str(result.artifact_path)]
        ).fetchall()]

    by_key = {(metric, dimension): (value, state, numerator, denominator)
              for metric, dimension, value, state, numerator, denominator in rows}
    assert by_key[("N", "all")][:2] == (30.0, "observed")
    assert by_key[("K", "all")][:2] == (22.0, "observed")
    assert by_key[("known_coverage_percent", "all")][:2] == (73.33, "observed")
    assert by_key[("category_count", "fixture-category-a")][:2] == (12.0, "observed")
    assert by_key[("category_count", "fixture-category-b")][:2] == (10.0, "observed")
    assert by_key[("category_share_percent", "fixture-category-a")][:2] == (54.55, "observed")
    assert by_key[("category_share_percent", "fixture-category-b")][:2] == (45.45, "observed")
    for state, count in (("unknown", 3), ("not_applicable", 2),
                         ("missing_field", 1), ("empty_value", 2)):
        assert by_key[("category_status_count", state)] == (None, "suppressed", None, None)
    assert by_key[("undated_units", "undated")] == (None, "suppressed", None, None)
    assert {"analysis_unit_id", "source_id", "source_sha256", "evidence_span"}.isdisjoint(columns)

    lineage = json.loads(result.lineage_path.read_bytes())
    assert set(lineage) == {
        "lineage_version", "source_id", "source_revision", "source_sha256",
        "rights_manifest_version", "rights_manifest_sha256", "terms_id", "terms_version",
        "m2_contract_version", "m2_profile_id", "m2_profile_version", "m2_profile_sha256",
        "code_version", "config_sha256", "duckdb_version", "artifact_sha256",
        "quality_report",
    }
    assert lineage["source_id"] == "invented:synthetic-observation-profile-v1"
    assert lineage["artifact_sha256"] == result.artifact_sha256
    assert lineage["quality_report"] == {
        "quality_contract_version": aggregation.QUALITY_CONTRACT_VERSION,
        "passed": True,
        "source_row_count": 33,
        "counted_unit_count": 31,
        "aggregate_row_count": 13,
        "N": 30,
        "K": 22,
        "denominator_contract": "N=eligible_units;K=known_category_units",
        "freshness_reference": "2026-12-14T09:00:00Z",
        "freshness_reference_kind": "data_interval_end",
        "frozen_at": "2026-12-14T08:46:14Z",
        "source_sha256": "201dc3d5eda8692f3f002dea5b462220e0b8512e46fc9d5613629704e0413352",
        "rights_manifest_sha256": "f367546e6a12596d74e772c71a5b2bca29b4887e04c1ea4f82e1731b6612f137",
        "m2_profile_sha256": aggregation.M2_PROFILE_SHA256,
        "freshness_sidecar_sha256": aggregation.M6_FRESHNESS_SIDECAR_SHA256,
        "max_age_seconds": 31_536_000,
    }
    assert result.lineage_sha256


def test_same_input_and_versions_reproduce_parquet_and_restricted_lineage(tmp_path: Path) -> None:
    first = _run(tmp_path / "first.parquet")
    second = _run(tmp_path / "second.parquet")

    assert first.artifact_sha256 == second.artifact_sha256
    assert first.lineage_sha256 == second.lineage_sha256
    assert first.profile_sha256 == second.profile_sha256



def test_quality_failure_is_quarantined_before_iceberg_publish_and_same_run_retry_succeeds(
    tmp_path: Path, monkeypatch
) -> None:
    from eidos.analytics.iceberg import (
        ICEBERG_IDENTIFIER,
        _catalog,
        run_iceberg_aggregation,
    )

    args = {
        "payload_path": PAYLOAD,
        "rights_manifest_path": RIGHTS,
        "profile_path": PROFILE,
        "catalog_path": tmp_path / "catalog.sqlite",
        "warehouse_path": tmp_path / "warehouse",
        "current_path": tmp_path / "current.json",
        "lineage_dir": tmp_path / "lineage",
        "evaluated_at": EVALUATED_AT,
        "data_interval_end": datetime(2026, 12, 14, 9, tzinfo=timezone.utc),
        "code_version": CODE,
        "config_sha256": CONFIG,
    }
    first = run_iceberg_aggregation(**args, run_id="m6-baseline")
    pointer_before = first.current_path.read_bytes()
    snapshots_before = len(_catalog(args["catalog_path"], args["warehouse_path"])
                           .load_table(ICEBERG_IDENTIFIER).snapshots())
    lineage_before = sorted(path.name for path in (tmp_path / "lineage").glob("*.json"))

    original_normalize = aggregation._normalize_units
    monkeypatch.setattr(
        aggregation, "_normalize_units",
        lambda records, profile: (_ for _ in ()).throw(AnalyticsInputError("synthetic schema fault")),
    )
    retry_args = {**args, "config_sha256": "d" * 64}
    with pytest.raises(aggregation.AnalyticsQualityFailure, match="source_schema_or_relationship_invalid"):
        run_iceberg_aggregation(**retry_args, run_id="m6-retry-run")

    quarantine = list((tmp_path / "quarantine").glob("*.json"))
    assert len(quarantine) == 1
    report = json.loads(quarantine[0].read_bytes())
    assert report["run_id"] == "m6-retry-run"
    assert report["reason_code"] == "source_schema_or_relationship_invalid"
    assert first.current_path.read_bytes() == pointer_before
    assert len(_catalog(args["catalog_path"], args["warehouse_path"])
               .load_table(ICEBERG_IDENTIFIER).snapshots()) == snapshots_before
    assert sorted(path.name for path in (tmp_path / "lineage").glob("*.json")) == lineage_before

    monkeypatch.setattr(aggregation, "_normalize_units", original_normalize)
    recovered = run_iceberg_aggregation(**retry_args, run_id="m6-retry-run")
    assert recovered.snapshot_created is True
    assert recovered.aggregate_sha256 == first.aggregate_sha256
    assert len(_catalog(args["catalog_path"], args["warehouse_path"])
               .load_table(ICEBERG_IDENTIFIER).snapshots()) == snapshots_before + 1
    assert len(list((tmp_path / "lineage").glob("*.json"))) == len(lineage_before) + 1



def test_freshness_sidecar_binds_both_unchanged_source_triplets() -> None:
    from hashlib import sha256

    from eidos.analytics.aggregation import _load_freshness_record
    from eidos.analytics.rights import SourceIdentity

    for payload, rights, profile, source_id, revision, source_sha in (
        (PAYLOAD, RIGHTS, PROFILE, "invented:synthetic-observation-profile-v1", "invented-revision-1",
         "201dc3d5eda8692f3f002dea5b462220e0b8512e46fc9d5613629704e0413352"),
        (PAYLOAD_V2, RIGHTS_V2, PROFILE_V2, "invented:synthetic-observation-profile-v2", "invented-revision-2",
         "a085d20c282527000dd2e5f6ce64f365a6819f0e65c987996770f00f0b432bea"),
    ):
        source = SourceIdentity(source_id, revision, source_sha)
        record = _load_freshness_record(
            source=source, rights_bytes=rights.read_bytes(), profile_bytes=profile.read_bytes()
        )
        assert record["source_sha256"] == sha256(payload.read_bytes()).hexdigest()
        assert record["rights_manifest_sha256"] == sha256(rights.read_bytes()).hexdigest()
        assert record["m2_profile_sha256"] == sha256(profile.read_bytes()).hexdigest()
        assert record["frozen_at_utc"] == datetime(2026, 12, 14, 8, 46, 14, tzinfo=timezone.utc)


def test_future_frozen_and_stale_runs_are_distinctly_quarantined(tmp_path: Path) -> None:
    future = datetime(2026, 12, 14, 8, 45, tzinfo=timezone.utc)
    stale = datetime(2027, 12, 14, 8, 46, 15, tzinfo=timezone.utc)
    for run_id, reference, expected in (
        ("future-freeze-run", future, "release_frozen_after_run_reference"),
        ("stale-release-run", stale, "release_stale_at_run_reference"),
    ):
        output = tmp_path / run_id / "aggregate.parquet"
        with pytest.raises(aggregation.AnalyticsQualityFailure, match=expected):
            _run(output, data_interval_end=reference, run_id=run_id)
        report_files = list((output.parent / "quarantine").glob("*.json"))
        assert len(report_files) == 1
        report = json.loads(report_files[0].read_bytes())
        assert report["reason_code"] == expected
        assert not output.exists()
        assert not output.with_suffix(".lineage.json").exists()


def test_data_interval_end_precedes_logical_date_and_requires_immutable_reference() -> None:
    from eidos.analytics.aggregation import _resolve_freshness_reference

    selected, kind = _resolve_freshness_reference(
        data_interval_end=datetime(2026, 12, 14, 9, tzinfo=timezone.utc),
        logical_date=datetime(2026, 12, 14, 8, tzinfo=timezone.utc),
    )
    assert selected == datetime(2026, 12, 14, 9, tzinfo=timezone.utc)
    assert kind == "data_interval_end"
    selected, kind = _resolve_freshness_reference(
        data_interval_end=None,
        logical_date=datetime(2026, 12, 14, 9, tzinfo=timezone.utc),
    )
    assert selected == datetime(2026, 12, 14, 9, tzinfo=timezone.utc)
    assert kind == "logical_date"
    with pytest.raises(aggregation.AnalyticsQualityFailure, match="freshness_reference_missing"):
        _resolve_freshness_reference(data_interval_end=None, logical_date=None)



def test_corrupt_freshness_sidecar_fails_before_payload_open_or_output(tmp_path: Path, monkeypatch) -> None:
    sidecar = aggregation._M6_FRESHNESS_SIDECAR
    original_read = Path.read_bytes
    payload_opened = False

    def guarded_read(path: Path) -> bytes:
        nonlocal payload_opened
        if path == sidecar:
            return original_read(path) + b" "
        if path.resolve() == PAYLOAD.resolve():
            payload_opened = True
        return original_read(path)

    monkeypatch.setattr(Path, "read_bytes", guarded_read)
    output = tmp_path / "aggregate.parquet"
    with pytest.raises(AnalyticsGateError, match="sidecar checksum"):
        _run(output)
    assert not payload_opened
    assert not output.exists()
    assert not output.with_suffix(".lineage.json").exists()


def test_missing_airflow_reference_is_quarantined_without_payload_open(tmp_path: Path, monkeypatch) -> None:
    original_read = Path.read_bytes
    payload_opened = False

    def guarded_read(path: Path) -> bytes:
        nonlocal payload_opened
        if path.resolve() == PAYLOAD.resolve():
            payload_opened = True
        return original_read(path)

    monkeypatch.setattr(Path, "read_bytes", guarded_read)
    output = tmp_path / "aggregate.parquet"
    with pytest.raises(aggregation.AnalyticsQualityFailure, match="freshness_reference_missing"):
        _run(output, data_interval_end=None, logical_date=None, run_id="missing-ref-run")
    report = next((output.parent / "quarantine").glob("*.json"))
    assert json.loads(report.read_bytes())["reason_code"] == "freshness_reference_missing"
    assert not payload_opened
    assert not output.exists()
    assert not output.with_suffix(".lineage.json").exists()



@pytest.mark.parametrize(("message", "reason"), [
    ("synthetic unit fields do not match the M2 profile", "source_schema_invalid"),
    ("analysis unit ID is not an invented fixture ID", "analysis_unit_key_invalid"),
    ("eligibility must be an explicit boolean", "eligibility_type_invalid"),
    ("duplicate analysis unit has conflicting values", "duplicate_analysis_unit_conflict"),
])
def test_source_validation_errors_map_to_distinct_quarantine_codes(message: str, reason: str) -> None:
    assert aggregation._input_quality_reason(AnalyticsInputError(message)) == reason


def test_m4_read_denial_happens_before_source_payload_open(tmp_path: Path, monkeypatch) -> None:
    original_gate = source_profile.evaluate_rights
    source_opened = False
    original_read_bytes = Path.read_bytes

    def deny_read(*args, **kwargs):
        result = original_gate(*args, **kwargs)
        return RightsGateDecision(
            read_transform=replace(result.read_transform, allowed=False,
                                   reason_codes=("rights_expired",)),
            local_publication=result.local_publication,
        )

    def guarded_read_bytes(path: Path) -> bytes:
        nonlocal source_opened
        if path.resolve() == PAYLOAD.resolve():
            source_opened = True
        return original_read_bytes(path)

    monkeypatch.setattr(source_profile, "evaluate_rights", deny_read)
    monkeypatch.setattr(Path, "read_bytes", guarded_read_bytes)
    with pytest.raises(AnalyticsGateError, match="denied source read/transform"):
        _run(tmp_path / "denied.parquet")

    assert source_opened is False
    assert not (tmp_path / "denied.parquet").exists()


def test_m2_manifest_binding_mismatch_fails_before_source_payload_open(tmp_path: Path, monkeypatch) -> None:
    rights = json.loads(RIGHTS.read_bytes())
    rights["attribution"] = "changed metadata"
    altered_rights_bytes = json.dumps(rights).encode()
    source_opened = False
    original_read_bytes = Path.read_bytes

    def guarded_read_bytes(path: Path) -> bytes:
        nonlocal source_opened
        if path.resolve() == PAYLOAD.resolve():
            source_opened = True
        if path.resolve() == RIGHTS.resolve():
            return altered_rights_bytes
        return original_read_bytes(path)

    monkeypatch.setattr(Path, "read_bytes", guarded_read_bytes)
    with pytest.raises(AnalyticsGateError, match="M4 manifest changed"):
        _run(tmp_path / "mismatch.parquet")

    assert source_opened is False
    assert not (tmp_path / "mismatch.parquet").exists()


def test_runner_rejects_any_nonfixture_path_before_open(tmp_path: Path, monkeypatch) -> None:
    opened: list[Path] = []
    original_read_bytes = Path.read_bytes

    def guarded_read_bytes(path: Path) -> bytes:
        opened.append(path.resolve())
        return original_read_bytes(path)

    monkeypatch.setattr(Path, "read_bytes", guarded_read_bytes)
    with pytest.raises(AnalyticsGateError, match="not an approved fixture triplet"):
        _run(tmp_path / "outside.parquet", payload_path=tmp_path / "other.json")

    assert opened == []


def test_runner_rejects_cross_bound_approved_paths_before_open(tmp_path: Path, monkeypatch) -> None:
    opened: list[Path] = []
    original_read_bytes = Path.read_bytes

    def guarded_read_bytes(path: Path) -> bytes:
        opened.append(path.resolve())
        return original_read_bytes(path)

    monkeypatch.setattr(Path, "read_bytes", guarded_read_bytes)
    with pytest.raises(AnalyticsGateError, match="not an approved fixture triplet"):
        _run(tmp_path / "cross-bound.parquet", payload_path=PAYLOAD_V2)

    assert opened == []


@pytest.mark.parametrize("fixture_field", ("payload", "rights", "profile"))
@pytest.mark.parametrize("path_kind", ("symlink", "directory"))
def test_runner_rejects_symlink_or_nonregular_fixture_before_open(
    tmp_path: Path, monkeypatch, fixture_field: str, path_kind: str
) -> None:
    safe_paths = {
        "payload": tmp_path / "safe-payload.json",
        "rights": tmp_path / "safe-rights.json",
        "profile": tmp_path / "safe-profile.json",
    }
    for safe_path in safe_paths.values():
        safe_path.write_bytes(b"synthetic path-check placeholder")
    if path_kind == "symlink":
        target = tmp_path / "link-target"
        target.write_bytes(b"synthetic test target")
        candidate = tmp_path / f"{fixture_field}-link"
        candidate.symlink_to(target)
    else:
        candidate = tmp_path / f"{fixture_field}-directory"
        candidate.mkdir()

    approved_inputs = {key: dict(value) for key, value in aggregation._APPROVED_INPUTS.items()}
    approved_inputs["synthetic-observation-profile-v1"].update(safe_paths)
    approved_inputs["synthetic-observation-profile-v1"][fixture_field] = candidate
    monkeypatch.setattr(source_profile, "_APPROVED_INPUTS", approved_inputs)
    monkeypatch.setattr(source_profile, "_PROJECT_ROOT", tmp_path)
    opened: list[Path] = []
    original_read_bytes = Path.read_bytes

    def guarded_read_bytes(path: Path) -> bytes:
        opened.append(path)
        return original_read_bytes(path)

    monkeypatch.setattr(Path, "read_bytes", guarded_read_bytes)
    paths = {
        "payload_path": safe_paths["payload"],
        "rights_manifest_path": safe_paths["rights"],
        "profile_path": safe_paths["profile"],
    }
    path_argument = {"payload": "payload_path", "rights": "rights_manifest_path", "profile": "profile_path"}
    paths[path_argument[fixture_field]] = candidate
    with pytest.raises(AnalyticsGateError, match="symlink|regular file"):
        _run(tmp_path / "invalid-path.parquet", **paths)

    assert opened == []


def test_second_approved_profile_runs_through_real_m2_aggregate(tmp_path: Path) -> None:
    result = _run(
        tmp_path / "aggregate-v2.parquet",
        payload_path=PAYLOAD_V2,
        rights_manifest_path=RIGHTS_V2,
        profile_path=PROFILE_V2,
    )
    lineage = json.loads(result.lineage_path.read_bytes())

    assert result.profile_sha256 == aggregation.M2_PROFILE_V2_SHA256
    assert lineage["source_id"] == "invented:synthetic-observation-profile-v2"
    assert lineage["source_revision"] == "invented-revision-2"
    assert lineage["source_sha256"] == "a085d20c282527000dd2e5f6ce64f365a6819f0e65c987996770f00f0b432bea"
    assert lineage["m2_profile_id"] == "synthetic-observation-profile-v2"
    assert lineage["m2_profile_version"] == "v2"
    assert lineage["rights_manifest_sha256"] == "642181c18ec6eebcf18fb5e4ea11b943cf413faf7eca40adc7979ef58524e19d"


def test_publication_denial_is_rechecked_and_writes_nothing(tmp_path: Path, monkeypatch) -> None:
    original_gate = source_profile.evaluate_rights
    calls = 0

    def allow_read_deny_publication(*args, **kwargs):
        nonlocal calls
        calls += 1
        result = original_gate(*args, **kwargs)
        if calls == 1:
            return result
        return RightsGateDecision(
            read_transform=result.read_transform,
            local_publication=replace(result.local_publication, allowed=False,
                                      reason_codes=("local_publication_not_granted",)),
        )

    monkeypatch.setattr(source_profile, "evaluate_rights", allow_read_deny_publication)
    output = tmp_path / "denied" / "aggregate.parquet"
    with pytest.raises(AnalyticsGateError, match="denied local aggregate publication"):
        _run(output)

    assert calls == 2
    assert not output.exists()
    assert not output.with_suffix(".lineage.json").exists()
    assert list(output.parent.iterdir()) == []


def test_rights_manifest_is_reread_before_publication(tmp_path: Path, monkeypatch) -> None:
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
    output = tmp_path / "revoked" / "aggregate.parquet"
    with pytest.raises(AnalyticsGateError, match="manifest changed before local publication"):
        _run(output)

    assert not output.exists()
    assert not output.with_suffix(".lineage.json").exists()


def test_m2_complementary_suppression_hides_only_reconstructable_small_cells() -> None:
    profile = _load_profile(PROFILE.read_bytes())
    units = [
        *[_Unit(f"invented-unit-{i:03d}", "known", "fixture-category-a", "timed")
          for i in range(1, 3)],
        *[_Unit(f"invented-unit-{i:03d}", "known", "fixture-category-b", "timed")
          for i in range(3, 11)],
    ]
    rows = _aggregate_rows(_statistics(units, profile), profile)
    by_key = {(row["metric_id"], row["dimension_id"]): row for row in rows}

    assert by_key[("category_count", "fixture-category-a")]["value_state"] == "suppressed"
    assert by_key[("category_count", "fixture-category-b")]["value_state"] == "suppressed"
    assert by_key[("K", "all")]["value_state"] == "suppressed"
    assert by_key[("category_share_percent", "fixture-category-a")]["value_state"] == "suppressed"
    assert by_key[("category_share_percent", "fixture-category-b")]["value_state"] == "suppressed"


def test_m2_complete_domain_allows_observed_zero_at_k_threshold() -> None:
    profile = _load_profile(PROFILE.read_bytes())
    units = [
        _Unit(f"invented-unit-{i:03d}", "known", "fixture-category-a", "timed")
        for i in range(1, 6)
    ]
    rows = _aggregate_rows(_statistics(units, profile), profile)
    by_key = {(row["metric_id"], row["dimension_id"]): row for row in rows}

    assert by_key[("N", "all")]["value"] == 5
    assert by_key[("K", "all")]["value"] == 5
    assert by_key[("category_count", "fixture-category-b")]["value"] == 0
    assert by_key[("category_count", "fixture-category-b")]["value_state"] == "observed_zero"
    assert by_key[("category_share_percent", "fixture-category-b")]["value"] == 0
    assert by_key[("category_share_percent", "fixture-category-b")]["value_state"] == "observed_zero"


def test_m2_no_data_is_null_and_small_timed_group_is_suppressed() -> None:
    profile = _load_profile(PROFILE.read_bytes())
    no_data = _aggregate_rows(_statistics([], profile), profile)
    assert {(row["metric_id"], row["value"], row["value_state"]) for row in no_data} == {
        ("N", None, "no_data"),
        ("K", None, "no_data"),
        ("known_coverage_percent", None, "no_data"),
    }

    small_units = [
        _Unit(f"invented-unit-{i:03d}", "known", "fixture-category-a", "timed")
        for i in range(1, 5)
    ]
    small = _aggregate_rows(_statistics(small_units, profile), profile)
    assert all(row["value"] is None and row["value_state"] == "suppressed" for row in small)


def test_identical_duplicate_units_count_once() -> None:
    profile = _load_profile(PROFILE.read_bytes())
    record = {
        "analysis_unit_id": "invented-unit-001",
        "eligible": True,
        "event_time_utc": "2026-01-15T12:00:00Z",
        "fixture_category": "A",
    }
    units = _normalize_units([record, dict(record)], profile)

    assert len(units) == 1
    assert _statistics(units, profile)["N"] == 1


@pytest.mark.parametrize("records", [
    [
        {"analysis_unit_id": "invented-unit-001", "eligible": True,
         "event_time_utc": "2026-01-15T12:00:00Z", "fixture_category": "A"},
        {"analysis_unit_id": "invented-unit-001", "eligible": True,
         "event_time_utc": "2026-01-16T12:00:00Z", "fixture_category": "A"},
    ],
])
def test_conflicting_duplicate_analysis_units_fail_closed(records: list[dict[str, object]]) -> None:
    profile = _load_profile(PROFILE.read_bytes())
    with pytest.raises(AnalyticsInputError, match="conflicting values"):
        _normalize_units(records, profile)
