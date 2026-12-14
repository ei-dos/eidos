import ast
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
    assert source.count("emit_batch_metric(") >= 11


def test_validation_and_transform_tasks_emit_success_and_zero_count_failure_metrics() -> None:
    dag = Path(__file__).resolve().parents[2] / "dags/eidos_batch.py"
    tree = ast.parse(dag.read_text())
    task_functions = {
        node.name: node for node in ast.walk(tree)
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
    }

    for task_name in ("validate_release_task", "transform_task"):
        function = task_functions[task_name]
        metrics = [
            node for node in ast.walk(function)
            if isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id == "emit_batch_metric"
        ]
        assert len(metrics) == 2
        by_status = {
            next(keyword.value.value for keyword in call.keywords
                 if keyword.arg == "status"): call
            for call in metrics
        }
        assert set(by_status) == {"success", "failure"}
        success = by_status["success"]
        assert next(keyword.value.value for keyword in success.keywords
                    if keyword.arg == "count") == 1
        assert {keyword.arg for keyword in success.keywords} == {
            "status", "count", "duration_seconds",
        }
        failure = by_status["failure"]
        assert next(keyword.value.value for keyword in failure.keywords
                    if keyword.arg == "count") == 0
        assert {keyword.arg for keyword in failure.keywords} == {
            "status", "count", "duration_seconds", "error",
        }
