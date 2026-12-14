from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timezone
import json
from pathlib import Path

import duckdb
import pytest

import eidos.analytics.aggregation as aggregation
from eidos.analytics.aggregation import (
    AnalyticsGateError,
    AnalyticsInputError,
    _Unit,
    _aggregate_rows,
    _load_profile,
    _normalize_units,
    _statistics,
    run_aggregation,
)
from eidos.analytics.rights import RightsGateDecision


FIXTURES = Path(__file__).parent / "fixtures"
PAYLOAD = FIXTURES / "synthetic_observation_release.json"
RIGHTS = FIXTURES / "synthetic_observation_rights.json"
PROFILE = FIXTURES / "synthetic_observation_profile.json"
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
    }
    assert lineage["source_id"] == "invented:synthetic-observation-profile-v1"
    assert lineage["artifact_sha256"] == result.artifact_sha256
    assert result.lineage_sha256


def test_same_input_and_versions_reproduce_parquet_and_restricted_lineage(tmp_path: Path) -> None:
    first = _run(tmp_path / "first.parquet")
    second = _run(tmp_path / "second.parquet")

    assert first.artifact_sha256 == second.artifact_sha256
    assert first.lineage_sha256 == second.lineage_sha256
    assert first.profile_sha256 == second.profile_sha256


def test_m4_read_denial_happens_before_source_payload_open(tmp_path: Path, monkeypatch) -> None:
    original_gate = aggregation.evaluate_rights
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

    monkeypatch.setattr(aggregation, "evaluate_rights", deny_read)
    monkeypatch.setattr(Path, "read_bytes", guarded_read_bytes)
    with pytest.raises(AnalyticsGateError, match="denied source read/transform"):
        _run(tmp_path / "denied.parquet")

    assert source_opened is False
    assert not (tmp_path / "denied.parquet").exists()


def test_m2_manifest_binding_mismatch_fails_before_source_payload_open(tmp_path: Path, monkeypatch) -> None:
    altered_rights = tmp_path / "altered-rights.json"
    rights = json.loads(RIGHTS.read_bytes())
    rights["attribution"] = "changed metadata"
    altered_rights.write_text(json.dumps(rights))
    source_opened = False
    original_read_bytes = Path.read_bytes

    def guarded_read_bytes(path: Path) -> bytes:
        nonlocal source_opened
        if path.resolve() == PAYLOAD.resolve():
            source_opened = True
        return original_read_bytes(path)

    monkeypatch.setattr(Path, "read_bytes", guarded_read_bytes)
    with pytest.raises(AnalyticsGateError, match="M4 manifest changed"):
        _run(tmp_path / "mismatch.parquet", rights_manifest_path=altered_rights)

    assert source_opened is False
    assert not (tmp_path / "mismatch.parquet").exists()


def test_runner_rejects_any_nonfixture_path_before_open(tmp_path: Path, monkeypatch) -> None:
    opened: list[Path] = []
    original_read_bytes = Path.read_bytes

    def guarded_read_bytes(path: Path) -> bytes:
        opened.append(path.resolve())
        return original_read_bytes(path)

    monkeypatch.setattr(Path, "read_bytes", guarded_read_bytes)
    with pytest.raises(AnalyticsGateError, match="only the approved invented-ID"):
        _run(tmp_path / "outside.parquet", payload_path=tmp_path / "other.json")

    assert opened == []


def test_publication_denial_is_rechecked_and_writes_nothing(tmp_path: Path, monkeypatch) -> None:
    original_gate = aggregation.evaluate_rights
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

    monkeypatch.setattr(aggregation, "evaluate_rights", allow_read_deny_publication)
    output = tmp_path / "denied" / "aggregate.parquet"
    with pytest.raises(AnalyticsGateError, match="denied local aggregate publication"):
        _run(output)

    assert calls == 2
    assert not output.exists()
    assert not output.with_suffix(".lineage.json").exists()
    assert list(output.parent.iterdir()) == []


def test_rights_manifest_is_reread_before_publication(tmp_path: Path, monkeypatch) -> None:
    mutable_rights = tmp_path / "rights.json"
    mutable_rights.write_bytes(RIGHTS.read_bytes())
    original_statistics = aggregation._duckdb_statistics

    def revoke_after_calculation(units, profile):
        result = original_statistics(units, profile)
        document = json.loads(mutable_rights.read_bytes())
        document["local_publication_allowed"] = False
        mutable_rights.write_text(json.dumps(document, sort_keys=True))
        return result

    monkeypatch.setattr(aggregation, "_duckdb_statistics", revoke_after_calculation)
    output = tmp_path / "revoked" / "aggregate.parquet"
    with pytest.raises(AnalyticsGateError, match="manifest changed before local publication"):
        _run(output, rights_manifest_path=mutable_rights)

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
