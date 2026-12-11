"""Airflow orchestration for frozen EIDOS synthetic releases."""

from __future__ import annotations

from datetime import datetime, timedelta
import os
from pathlib import Path

from airflow.decorators import dag, task


@dag(
    dag_id="eidos_synthetic_batch_v1",
    start_date=datetime(2026, 1, 1),
    schedule=None,
    catchup=False,
    max_active_runs=1,
    tags=["eidos", "synthetic", "fail-closed"],
)
def eidos_synthetic_batch_v1():
    @task
    def validate_release_task() -> dict[str, str]:
        from eidos.batch.release import validate_release
        payload = Path(os.environ["EIDOS_BATCH_PAYLOAD"])
        manifest = Path(os.environ["EIDOS_BATCH_MANIFEST"])
        frozen, _ = validate_release(payload, manifest)
        return {"release_id": frozen.release_id, "source_sha256": frozen.payload_sha256}

    @task
    def transform_task(release: dict[str, str]) -> str:
        from eidos.batch.release import validate_release
        from eidos.batch.runner import transform, validate_input
        payload = Path(os.environ["EIDOS_BATCH_PAYLOAD"])
        manifest = Path(os.environ["EIDOS_BATCH_MANIFEST"])
        frozen, raw = validate_release(payload, manifest)
        if frozen.payload_sha256 != release["source_sha256"]:
            raise ValueError("release changed between DAG tasks")
        return transform(validate_input(raw)).decode("utf-8")

    @task
    def quality_task(transformed: str, release: dict[str, str]) -> dict[str, str]:
        from eidos.batch.runner import quality
        data = transformed.encode("utf-8")
        quality(data)
        return {"release_id": release["release_id"], "source_sha256": release["source_sha256"],
                "artifact_sha256": __import__("hashlib").sha256(data).hexdigest(),
                "transformed": transformed}

    @task(retries=1, retry_delay=timedelta(seconds=20))
    def publish_task(result: dict[str, str], **context) -> dict[str, str]:
        from eidos.batch.release import validate_release
        from eidos.batch.runner import BatchCancelled, publish_batch
        root = Path(os.environ["EIDOS_BATCH_OUTPUT"])
        frozen, _ = validate_release(Path(os.environ["EIDOS_BATCH_PAYLOAD"]),
                                     Path(os.environ["EIDOS_BATCH_MANIFEST"]))
        if frozen.release_id != result["release_id"] or frozen.payload_sha256 != result["source_sha256"]:
            raise ValueError("release changed before publish")
        content = result["transformed"].encode("utf-8")
        import hashlib
        if hashlib.sha256(content).hexdigest() != result["artifact_sha256"]:
            raise ValueError("transformed artifact digest changed")
        ti = context["ti"]
        run = context["dag_run"]
        logical_date = context["logical_date"].isoformat()
        try:
            lineage = publish_batch(
                transformed=content, output_root=root, manifest=frozen,
                run_id=run.run_id, attempt=ti.try_number, logical_date=logical_date,
                code_version=os.environ["EIDOS_BATCH_CODE_VERSION"],
                schema_version=os.environ["EIDOS_BATCH_SCHEMA_VERSION"],
                config_sha256=os.environ["EIDOS_BATCH_CONFIG_SHA256"],
            )
        except BatchCancelled as exc:
            from airflow.sdk.exceptions import AirflowFailException
            raise AirflowFailException(str(exc)) from exc
        return lineage

    @task(retries=3, retry_delay=timedelta(seconds=30))
    def index_publication_task(lineage: dict[str, str]) -> dict[str, str]:
        from sqlalchemy import create_engine
        from eidos.batch.release import validate_release
        from eidos.batch.sql_lineage import project_publication
        root = Path(os.environ["EIDOS_BATCH_OUTPUT"])
        frozen, _ = validate_release(Path(os.environ["EIDOS_BATCH_PAYLOAD"]),
                                     Path(os.environ["EIDOS_BATCH_MANIFEST"]))
        engine = create_engine(os.environ["EIDOS_BATCH_LINEAGE_DATABASE_URL"], pool_pre_ping=True)
        try:
            projected = project_publication(engine, output_root=root, lineage=lineage, manifest=frozen)
        finally:
            engine.dispose()
        return {"release_id": projected["release_id"], "run_id": projected["run_id"],
                "attempt": str(projected["attempt"]), "artifact_sha256": projected["artifact_sha256"]}

    release = validate_release_task()
    output = transform_task(release)
    checked = quality_task(output, release)
    published = publish_task(checked)
    index_publication_task(published)


eidos_synthetic_batch_v1()
