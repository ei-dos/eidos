from __future__ import annotations

import importlib
import json
from datetime import datetime, timezone
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from eidos.analytics.iceberg import run_iceberg_aggregation
from eidos.api.schemas import AnalyticsMetric

FIXTURES = Path(__file__).parents[1] / "analytics" / "fixtures"


@pytest.fixture(autouse=True)
def approved_fixture_paths_for_worktree(monkeypatch):
    """Use exact approved fixture bytes from this isolated checkout."""
    import eidos.analytics.aggregation as aggregation
    import eidos.analytics.query as query
    import eidos.analytics.source_profile as source_profile

    approved = {
        aggregation.M2_PROFILE_ID: {
            "payload": FIXTURES / "synthetic_observation_release.json",
            "rights": FIXTURES / "synthetic_observation_rights.json",
            "profile": FIXTURES / "synthetic_observation_profile.json",
            "profile_sha256": aggregation.M2_PROFILE_SHA256,
            "profile_version": aggregation.M2_PROFILE_VERSION,
        },
        aggregation.M2_PROFILE_V2_ID: {
            "payload": FIXTURES / "synthetic_observation_release_v2.json",
            "rights": FIXTURES / "synthetic_observation_rights_v2.json",
            "profile": FIXTURES / "synthetic_observation_profile_v2.json",
            "profile_sha256": aggregation.M2_PROFILE_V2_SHA256,
            "profile_version": aggregation.M2_PROFILE_V2_VERSION,
        },
    }
    monkeypatch.setattr(source_profile, "_APPROVED_INPUTS", approved)
    monkeypatch.setattr(query, "_APPROVED_INPUTS", approved)


def test_aggregate_checksum_tamper_returns_503_filtered_and_unfiltered(tmp_path: Path, monkeypatch):
    from types import SimpleNamespace

    import pyarrow as pa

    import eidos.analytics.query as query

    token = "eidos-analytics-token-0123456789-abcdef0123456789"
    monkeypatch.setenv("EIDOS_DATABASE_URL",
        "postgresql://eidos_m1_app:isolated-test@127.0.0.1:55439/eidos_m1_test")
    monkeypatch.setenv("EIDOS_API_PRINCIPALS_JSON",
        json.dumps({"eidos-personal-token-0123456789-abcdef0123456789": "tenant-a"}))
    monkeypatch.setenv("EIDOS_ANALYTICS_TOKENS_JSON", json.dumps([token]))
    import eidos.api.app as app_module
    result = run_iceberg_aggregation(
        payload_path=FIXTURES/"synthetic_observation_release.json",
        rights_manifest_path=FIXTURES/"synthetic_observation_rights.json",
        profile_path=FIXTURES/"synthetic_observation_profile.json",
        catalog_path=tmp_path/"catalog.sqlite", warehouse_path=tmp_path/"warehouse",
        current_path=tmp_path/"current.json", lineage_dir=tmp_path/"lineage",
        evaluated_at=datetime(2026,12,14,8,tzinfo=timezone.utc),
        data_interval_end=datetime(2026,12,14,9,tzinfo=timezone.utc),
        code_version="e66-api-tamper", config_sha256="c"*64)
    for key, value in {
        "EIDOS_ANALYTICS_CATALOG":result.catalog_path,
        "EIDOS_ANALYTICS_WAREHOUSE":result.warehouse_path,
        "EIDOS_ANALYTICS_CURRENT":result.current_path,
        "EIDOS_ANALYTICS_LINEAGE":result.lineage_path.parent,
        "EIDOS_ANALYTICS_RIGHTS":FIXTURES/"synthetic_observation_rights.json",
        "EIDOS_ANALYTICS_PROFILE":FIXTURES/"synthetic_observation_profile.json",
    }.items():
        monkeypatch.setenv(key, str(value))
    rows_catalog = query._readonly_catalog(result.catalog_path, result.warehouse_path)
    table = rows_catalog.load_table("eidos_analytics.synthetic_observation_metrics")
    snapshot = table.snapshot_by_id(result.snapshot_id)
    rows = table.scan(snapshot_id=result.snapshot_id).to_arrow().to_pylist()
    next(row for row in rows if row["metric_id"] == "N")["value"] += 1
    arrow = pa.Table.from_pylist(rows)
    fake_table = SimpleNamespace(snapshot_by_id=lambda _sid: snapshot,
        scan=lambda **_kwargs: SimpleNamespace(to_arrow=lambda: arrow))
    monkeypatch.setattr(query, "_readonly_catalog", lambda *_args: SimpleNamespace(
        load_table=lambda _identifier: fake_table))
    app_module = importlib.reload(app_module)
    with TestClient(app_module.create_app()) as client:
        headers = {"Authorization": f"Bearer {token}"}
        assert client.get("/v1/analytics/current", headers=headers).status_code == 503
        assert client.get("/v1/analytics/current?metric_id=K", headers=headers).status_code == 503


def test_no_data_aggregate_state_is_preserved_by_api_schema():
    metric = AnalyticsMetric(metric_id="N", period_start_utc="2026-01-01T00:00:00Z",
        period_end_utc="2027-01-01T00:00:00Z", dimension_id="all", value=None,
        value_state="no_data", numerator=None, denominator=None)
    assert metric.model_dump()["value_state"] == "no_data"
    assert metric.value is None


def test_analytics_current_permission_and_personal_path_isolation(tmp_path: Path, monkeypatch):
    token = "eidos-analytics-token-0123456789-abcdef0123456789"
    denied = "eidos-personal-token-0123456789-abcdef0123456789"
    monkeypatch.setenv("EIDOS_API_PRINCIPALS_JSON", json.dumps({denied:"tenant-a"}))
    monkeypatch.setenv("EIDOS_ANALYTICS_TOKENS_JSON", json.dumps([token]))
    _result = run_iceberg_aggregation(
        payload_path=FIXTURES/"synthetic_observation_release.json",
        rights_manifest_path=FIXTURES/"synthetic_observation_rights.json",
        profile_path=FIXTURES/"synthetic_observation_profile.json",
        catalog_path=tmp_path/"catalog.sqlite", warehouse_path=tmp_path/"warehouse",
        current_path=tmp_path/"current.json", lineage_dir=tmp_path/"lineage",
        evaluated_at=datetime(2026,12,14,8,tzinfo=timezone.utc),
        data_interval_end=datetime(2026,12,14,9,tzinfo=timezone.utc),
        code_version="e63-api", config_sha256="a"*64)
    for key, value in {
        "EIDOS_ANALYTICS_CATALOG":tmp_path/"catalog.sqlite",
        "EIDOS_ANALYTICS_WAREHOUSE":tmp_path/"warehouse",
        "EIDOS_ANALYTICS_CURRENT":tmp_path/"current.json",
        "EIDOS_ANALYTICS_LINEAGE":tmp_path/"lineage",
        "EIDOS_ANALYTICS_RIGHTS":FIXTURES/"synthetic_observation_rights.json",
        "EIDOS_ANALYTICS_PROFILE":FIXTURES/"synthetic_observation_profile.json",
    }.items(): monkeypatch.setenv(key,str(value))
    db_values = __import__("tests.environment.db_guard", fromlist=["read_env_file"]).read_env_file(
        Path(__file__).parents[2]/".env")
    monkeypatch.setenv("EIDOS_DATABASE_URL",db_values["EIDOS_DATABASE_URL"])
    app_module=importlib.reload(importlib.import_module("eidos.api.app"))
    with TestClient(app_module.create_app()) as client:
        assert client.get("/v1/analytics/current").status_code == 401
        assert client.get("/v1/analytics/current",headers={"Authorization":f"Bearer {denied}"}).status_code == 403
        response=client.get("/v1/analytics/current",headers={"Authorization":f"Bearer {token}"})
        assert response.status_code == 200
        body=response.json()
        assert body["status"] == "available"
        assert body["profile"] == "synthetic-observation-profile-v1"
        assert len(body["m4_manifest_sha256"]) == 64
        assert len(body["aggregate_sha256"]) == 64
        assert body["filters"] == {"metric_id": None, "dimension_id": None}
        assert any(row["value_state"] == "suppressed" for row in body["metrics"])
        assert not any(key in json.dumps(body) for key in (
            "analysis_unit_id","evidence_span","exact_text","intent_sha256","snapshot_id",
            "source_sha256","source_id"))
        filtered=client.get("/v1/analytics/current?metric_id=category_count&dimension_id=fixture-category-a",
                            headers={"Authorization":f"Bearer {token}"})
        assert filtered.status_code == 200
        filtered_body=filtered.json()
        assert filtered_body["filters"] == {"metric_id":"category_count",
                                             "dimension_id":"fixture-category-a"}
        assert filtered_body["m4_manifest_sha256"] == body["m4_manifest_sha256"]
        assert filtered_body["aggregate_sha256"] == body["aggregate_sha256"]
        assert filtered_body["metrics"] and all(
            row["metric_id"] == "category_count" and row["dimension_id"] == "fixture-category-a"
            for row in filtered_body["metrics"])
        assert client.get("/v1/analytics/current?metric_id=unknown",
                          headers={"Authorization":f"Bearer {token}"}).status_code == 422
        personal = client.get("/v1/requests/not-found/items/0/status",
                              headers={"Authorization":f"Bearer {denied}"})
        assert personal.status_code == 404
        analytics_on_personal = client.get("/v1/requests/not-found/items/0/status",
                                           headers={"Authorization":f"Bearer {token}"})
        assert analytics_on_personal.status_code == 401
    monkeypatch.delenv("EIDOS_ANALYTICS_TOKENS_JSON")
    app_module=importlib.reload(importlib.import_module("eidos.api.app"))
    with TestClient(app_module.create_app()) as client:
        unavailable=client.get("/v1/analytics/current",headers={"Authorization":f"Bearer {denied}"})
        assert unavailable.status_code == 503
    monkeypatch.setenv("EIDOS_ANALYTICS_TOKENS_JSON", json.dumps([denied]))
    with pytest.raises(RuntimeError, match="token list"):
        importlib.reload(importlib.import_module("eidos.api.app")).create_app()
    monkeypatch.setenv("EIDOS_ANALYTICS_TOKENS_JSON", json.dumps(["nonascii-é-" + "x"*32]))
    with pytest.raises(RuntimeError, match="token list"):
        importlib.reload(importlib.import_module("eidos.api.app")).create_app()
