"""Read-only projection of Airflow attempts and independently indexed publication."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any

from sqlalchemy import Engine, create_engine, text
from sqlalchemy.exc import SQLAlchemyError

from eidos.batch.release import validate_release
from eidos.batch.sql_lineage import find_publications
from eidos.batch.status import read_batch_status

DAG_ID = "eidos_synthetic_batch_v1"


def read_operations(*, metadata_url: str | None, output_root: Path | None,
                    manifest_path: Path | None, payload_path: Path | None,
                    lineage_engine: Engine) -> dict[str, Any]:
    if not metadata_url or output_root is None or manifest_path is None or payload_path is None:
        return {"availability": "unavailable", "reason": "Batch status source is not configured",
                "release_id": None, "run_id": None, "run_state": None, "task_state": None,
                "attempt": None, "failed_task_id": None, "failed_task_attempt": None,
                "published": None, "published_run_id": None, "published_attempt": None,
                "artifact_sha256": None, "lineage_index": "unknown",
                "lineage_index_reason": "Batch publication source is not configured", "actions": (),
                "unavailable_action_reasons": {"cancel": "Operator cancel is unavailable."}}
    manifest, _ = validate_release(payload_path, manifest_path)
    pointer = output_root / "current.json"
    metadata = create_engine(metadata_url)
    try:
        with metadata.connect() as connection:
            run = connection.execute(text(
                "SELECT run_id, state FROM dag_run WHERE dag_id=:dag ORDER BY id DESC LIMIT 1"
            ), {"dag": DAG_ID}).mappings().one_or_none()
            if run is None:
                return {"availability": "unavailable", "reason": "No Airflow run is available",
                        "release_id": manifest.release_id, "run_id": None, "run_state": None,
                        "task_state": None, "attempt": None, "failed_task_id": None,
                        "failed_task_attempt": None, "published": None, "published_run_id": None,
                        "published_attempt": None, "artifact_sha256": None, "lineage_index": "unknown",
                        "lineage_index_reason": "No current run is available", "actions": (),
                        "unavailable_action_reasons": {"cancel": "Operator cancel is unavailable."}}
            tasks = connection.execute(text(
                "SELECT dag_id, run_id, task_id, state, try_number FROM task_instance "
                "WHERE dag_id=:dag AND run_id=:run"
            ), {"dag": DAG_ID, "run": run["run_id"]}).mappings().all()
            if not tasks:
                return {"availability": "unavailable", "reason": "Airflow task state is unavailable",
                        "release_id": manifest.release_id, "run_id": run["run_id"],
                        "run_state": run["state"], "task_state": None, "attempt": None,
                        "failed_task_id": None, "failed_task_attempt": None, "published": None,
                        "published_run_id": None, "published_attempt": None,
                        "artifact_sha256": None, "lineage_index": "unknown",
                        "lineage_index_reason": "Airflow task state is unavailable", "actions": (),
                        "unavailable_action_reasons": {"cancel": "Operator cancel is unavailable."}}
        state = read_batch_status(SimpleNamespace(dag_id=DAG_ID, run_id=run["run_id"], state=run["state"]),
            [SimpleNamespace(**dict(row)) for row in tasks], pointer, release_id=manifest.release_id)
        published = state.published
        try:
            rows = find_publications(lineage_engine, published.artifact_sha256) if published else ()
            indexed = any(row["release_id"] == state.release_id and row["run_id"] == published.run_id
                          and row["attempt"] == published.attempt for row in rows)
            index_state, index_reason = ("available", None) if indexed else (("unknown", "No current publication to index") if not published else ("unavailable", "Publication is not indexed"))
        except SQLAlchemyError:
            index_state, index_reason = "unavailable", "SQL lineage index is unavailable"
        return {"availability": "available", "reason": None, "release_id": state.release_id,
                "run_id": state.run_id, "run_state": state.dag_run_state, "task_state": state.task_state,
                "attempt": state.attempt, "failed_task_id": state.failed_task_id,
                "failed_task_attempt": state.failed_task_attempt, "published": published is not None,
                "published_run_id": published.run_id if published else None,
                "published_attempt": published.attempt if published else None,
                "artifact_sha256": published.artifact_sha256 if published else None,
                "lineage_index": index_state, "lineage_index_reason": index_reason,
                "actions": tuple(sorted(state.actions)),
                "unavailable_action_reasons": state.unavailable_action_reasons}
    except SQLAlchemyError:
        return {"availability": "unavailable", "reason": "Airflow metadata is unavailable",
                "release_id": manifest.release_id, "run_id": None, "run_state": None,
                "task_state": None, "attempt": None, "failed_task_id": None,
                "failed_task_attempt": None, "published": None, "published_run_id": None,
                "published_attempt": None, "artifact_sha256": None, "lineage_index": "unknown",
                "lineage_index_reason": "Airflow metadata is unavailable", "actions": (),
                "unavailable_action_reasons": {"cancel": "Operator cancel is unavailable."}}
    finally:
        metadata.dispose()
