from pathlib import Path


def test_batch_workflow_runs_regressions_without_publish_permissions() -> None:
    workflow = Path(__file__).resolve().parents[2] / ".github/workflows/batch-regression.yml"
    text = workflow.read_text()

    assert "push:" in text
    assert "pull_request:" in text
    assert "contents: read" in text
    assert "uv sync --locked --group dev" in text
    assert "uv run --locked --no-sync pytest -q tests/batch tests/environment/test_batch_profile.py" in text
    assert "publish" not in text.lower().split("jobs:", maxsplit=1)[1].split("steps:", maxsplit=1)[0]
    assert "deploy" not in text.lower()
    assert "secrets." not in text


def test_batch_dag_emits_allowlisted_metrics_for_quality_publish_and_index() -> None:
    dag = Path(__file__).resolve().parents[2] / "dags/eidos_batch.py"
    source = dag.read_text()

    assert "from eidos.batch.metrics import emit_batch_metric" in source
    assert source.count("emit_batch_metric(") >= 7
