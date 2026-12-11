"""Airflow orchestration for frozen EIDOS synthetic releases."""

from __future__ import annotations

from datetime import datetime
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

    @task
    def publish_task(result: dict[str, str]) -> dict[str, str]:
        import hashlib
        import json
        from eidos.batch.release import validate_release
        from eidos.batch.runner import _atomic_write
        root = Path(os.environ["EIDOS_BATCH_OUTPUT"])
        frozen, _ = validate_release(Path(os.environ["EIDOS_BATCH_PAYLOAD"]),
                                     Path(os.environ["EIDOS_BATCH_MANIFEST"]))
        if frozen.release_id != result["release_id"] or frozen.payload_sha256 != result["source_sha256"]:
            raise ValueError("release changed before publish")
        content = result["transformed"].encode("utf-8")
        digest = hashlib.sha256(content).hexdigest()
        if digest != result["artifact_sha256"]:
            raise ValueError("transformed artifact digest changed")
        run_id = os.environ["EIDOS_BATCH_RUN_ID"]
        attempt = int(os.environ.get("EIDOS_BATCH_ATTEMPT", "1"))
        artifact = root / "batches" / f"{run_id}-{digest}.json"
        if not artifact.exists():
            artifact.parent.mkdir(parents=True, exist_ok=True)
            try:
                with artifact.open("xb") as stream:
                    stream.write(content)
                    stream.flush()
            except FileExistsError:
                if artifact.read_bytes() != content:
                    raise ValueError("artifact name collision")
        lineage = {"release_id": frozen.release_id, "release_sha256": frozen.payload_sha256,
                   "run_id": run_id, "attempt": attempt,
                   "code_version": os.environ["EIDOS_BATCH_CODE_VERSION"],
                   "schema_version": os.environ["EIDOS_BATCH_SCHEMA_VERSION"],
                   "config_sha256": os.environ["EIDOS_BATCH_CONFIG_SHA256"],
                   "artifact_sha256": digest, "artifact": str(artifact.relative_to(root))}
        encoded = (json.dumps(lineage, sort_keys=True, separators=(",", ":")) + "\n").encode()
        _atomic_write(root / "lineage" / f"{run_id}-{attempt}.json", encoded)
        _atomic_write(root / "current.json", encoded)
        return {"run_id": run_id, "artifact_sha256": digest}

    release = validate_release_task()
    output = transform_task(release)
    checked = quality_task(output, release)
    publish_task(checked)


eidos_synthetic_batch_v1()
