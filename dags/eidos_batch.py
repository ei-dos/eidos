"""Airflow orchestration for frozen EIDOS synthetic releases."""

from __future__ import annotations

import base64
import os
from datetime import datetime, timedelta
from pathlib import Path
from time import perf_counter
from typing import Any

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
        from eidos.batch.metrics import emit_batch_metric
        from eidos.batch.release import validate_release
        started = perf_counter()
        try:
            payload = Path(os.environ["EIDOS_BATCH_PAYLOAD"])
            manifest = Path(os.environ["EIDOS_BATCH_MANIFEST"])
            frozen, _ = validate_release(payload, manifest)
        except Exception as exc:
            emit_batch_metric(
                status="failure", count=0,
                duration_seconds=perf_counter() - started, error=exc,
            )
            raise
        emit_batch_metric(
            status="success", count=1,
            duration_seconds=perf_counter() - started,
        )
        return {"release_id": frozen.release_id, "source_sha256": frozen.payload_sha256}

    @task
    def transform_task(release: dict[str, str]) -> str:
        from eidos.batch.metrics import emit_batch_metric
        from eidos.batch.release import validate_release
        from eidos.batch.runner import transform_source
        started = perf_counter()
        try:
            payload = Path(os.environ["EIDOS_BATCH_PAYLOAD"])
            manifest = Path(os.environ["EIDOS_BATCH_MANIFEST"])
            frozen, raw = validate_release(payload, manifest)
            if frozen.payload_sha256 != release["source_sha256"]:
                raise ValueError("release changed between DAG tasks")
            encoded = base64.b64encode(transform_source(raw)).decode("ascii")
        except Exception as exc:
            emit_batch_metric(
                status="failure", count=0,
                duration_seconds=perf_counter() - started, error=exc,
            )
            raise
        emit_batch_metric(
            status="success", count=1,
            duration_seconds=perf_counter() - started,
        )
        return encoded

    @task
    def quality_task(transformed: str, release: dict[str, str], **context: Any) -> dict[str, Any]:
        from airflow.sdk.exceptions import AirflowFailException

        from eidos.batch.metrics import emit_batch_metric
        from eidos.batch.quality import resolve_freshness_reference
        from eidos.batch.release import validate_release
        from eidos.batch.runner import BatchQualityFailure, quality_gate
        started = perf_counter()
        metric_count = 0
        try:
            source_path = Path(os.environ["EIDOS_BATCH_PAYLOAD"])
            manifest_path = Path(os.environ["EIDOS_BATCH_MANIFEST"])
            frozen, source = validate_release(source_path, manifest_path)
            if frozen.release_id != release["release_id"] or frozen.payload_sha256 != release["source_sha256"]:
                raise ValueError("release changed before quality validation")
            dag_run = context["dag_run"]
            data_interval_end = getattr(dag_run, "data_interval_end", None)
            logical_date = context.get("logical_date") or getattr(dag_run, "logical_date", None)
            reference, reference_kind = resolve_freshness_reference(
                data_interval_end=data_interval_end,
                logical_date=logical_date,
            )
            data = base64.b64decode(transformed.encode("ascii"), validate=True)
            report = quality_gate(
                source_payload=source,
                artifact_payload=data,
                manifest=frozen,
                freshness_reference=reference,
                freshness_reference_kind=reference_kind,
                output_root=Path(os.environ["EIDOS_BATCH_OUTPUT"]),
            )
            metric_count = report.get("artifact_row_count") or 0
        except BatchQualityFailure as exc:
            metric_count = exc.report.get("source_row_count") or 0
            emit_batch_metric(
                status="failure", count=metric_count,
                duration_seconds=perf_counter() - started, error=exc,
            )
            raise AirflowFailException(str(exc)) from exc
        except Exception as exc:
            emit_batch_metric(
                status="failure", count=metric_count,
                duration_seconds=perf_counter() - started, error=exc,
            )
            raise
        emit_batch_metric(
            status="success", count=metric_count,
            duration_seconds=perf_counter() - started,
        )
        return {"release_id": release["release_id"], "source_sha256": release["source_sha256"],
                "artifact_sha256": report["artifact_sha256"],
                "transformed": transformed, "quality_report": report}

    @task(retries=1, retry_delay=timedelta(seconds=20))
    def publish_task(result: dict[str, str], **context) -> dict[str, str]:
        from eidos.batch.metrics import emit_batch_metric
        from eidos.batch.release import validate_release
        from eidos.batch.runner import BatchCancelled, publish_batch
        started = perf_counter()
        quality_report = result.get("quality_report", {})
        metric_count = quality_report.get("artifact_row_count") or 0
        try:
            root = Path(os.environ["EIDOS_BATCH_OUTPUT"])
            frozen, _ = validate_release(Path(os.environ["EIDOS_BATCH_PAYLOAD"]),
                                         Path(os.environ["EIDOS_BATCH_MANIFEST"]))
            if frozen.release_id != result["release_id"] or frozen.payload_sha256 != result["source_sha256"]:
                raise ValueError("release changed before publish")
            content = base64.b64decode(result["transformed"].encode("ascii"), validate=True)
            import hashlib
            if hashlib.sha256(content).hexdigest() != result["artifact_sha256"]:
                raise ValueError("transformed artifact digest changed")
            ti = context["ti"]
            run = context["dag_run"]
            logical_date = context["logical_date"].isoformat()
            lineage = publish_batch(
                transformed=content, output_root=root, manifest=frozen,
                run_id=run.run_id, attempt=ti.try_number, logical_date=logical_date,
                quality_report=quality_report,
                code_version=os.environ["EIDOS_BATCH_CODE_VERSION"],
                schema_version=os.environ["EIDOS_BATCH_SCHEMA_VERSION"],
                config_sha256=os.environ["EIDOS_BATCH_CONFIG_SHA256"],
            )
        except BatchCancelled as exc:
            from airflow.sdk.exceptions import AirflowFailException
            emit_batch_metric(
                status="failure", count=metric_count,
                duration_seconds=perf_counter() - started, error=exc,
            )
            raise AirflowFailException(str(exc)) from exc
        except Exception as exc:
            emit_batch_metric(
                status="failure", count=metric_count,
                duration_seconds=perf_counter() - started, error=exc,
            )
            raise
        emit_batch_metric(
            status="success", count=lineage["artifact_row_count"],
            duration_seconds=perf_counter() - started,
        )
        return lineage

    @task(retries=3, retry_delay=timedelta(seconds=30))
    def index_publication_task(lineage: dict[str, str]) -> dict[str, str]:
        from sqlalchemy import create_engine

        from eidos.batch.metrics import emit_batch_metric
        from eidos.batch.release import validate_release
        from eidos.batch.sql_lineage import project_publication
        started = perf_counter()
        try:
            root = Path(os.environ["EIDOS_BATCH_OUTPUT"])
            frozen, _ = validate_release(Path(os.environ["EIDOS_BATCH_PAYLOAD"]),
                                         Path(os.environ["EIDOS_BATCH_MANIFEST"]))
            engine = create_engine(os.environ["EIDOS_BATCH_LINEAGE_DATABASE_URL"], pool_pre_ping=True)
            projected = project_publication(engine, output_root=root, lineage=lineage, manifest=frozen)
        except Exception as exc:
            emit_batch_metric(
                status="failure", count=1,
                duration_seconds=perf_counter() - started, error=exc,
            )
            raise
        else:
            emit_batch_metric(
                status="success", count=1,
                duration_seconds=perf_counter() - started,
            )
        finally:
            if "engine" in locals():
                engine.dispose()
        return {"release_id": projected["release_id"], "run_id": projected["run_id"],
                "attempt": str(projected["attempt"]), "artifact_sha256": projected["artifact_sha256"]}

    release = validate_release_task()
    output = transform_task(release)
    checked = quality_task(output, release)
    published = publish_task(checked)
    index_publication_task(published)


eidos_synthetic_batch_v1()
