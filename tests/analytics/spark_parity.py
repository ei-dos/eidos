"""Bounded PySpark reference check in a pinned official local container."""

from __future__ import annotations

import json
import os
import subprocess
import tempfile
from datetime import datetime
from pathlib import Path
from time import perf_counter
from typing import Any

SPARK_IMAGE = "apache/spark@sha256:acfe7e06e95dd13aa32ee03c464766900d52fba15f58e421f8e1213ec041bb94"
SPARK_MEMORY_LIMIT = "3g"
SPARK_CPU_LIMIT = "2"
SPARK_PID_LIMIT = "256"


def run_pinned_spark_parity(
    *,
    payload_path: Path,
    rights_manifest_path: Path,
    profile_path: Path,
    evaluated_at: datetime,
) -> dict[str, Any]:
    """Recheck M4 before a second source read, then compare Spark and DuckDB."""
    from eidos.analytics.aggregation import (
        _authorize,
        _duckdb_statistics,
        _load_profile,
        _normalize_units,
        _strict_json_object,
        assert_approved_source_paths,
    )

    expected_profile_id = assert_approved_source_paths(
        payload_path, rights_manifest_path, profile_path
    )
    rights_bytes = rights_manifest_path.read_bytes()
    profile_bytes = profile_path.read_bytes()
    profile = _load_profile(profile_bytes, expected_profile_id=expected_profile_id)
    authorization = _authorize(rights_bytes, profile, evaluated_at)
    if not authorization.read_transform.allowed:
        raise RuntimeError("M4 denied PySpark source read/transform")

    payload_bytes = payload_path.read_bytes()
    binding = profile["rights_binding"]
    from hashlib import sha256

    if sha256(payload_bytes).hexdigest() != binding["source_sha256"]:
        raise RuntimeError("source fixture changed before PySpark parity")
    document = _strict_json_object(payload_bytes, "synthetic source release")
    if set(document) != {"profile_id", "records"} or document.get("profile_id") != profile["profile_id"]:
        raise RuntimeError("synthetic source release does not match the pinned profile")
    units = _normalize_units(document.get("records"), profile)
    expected, duckdb_version = _duckdb_statistics(units, profile)

    started = perf_counter()
    with tempfile.TemporaryDirectory(prefix="eidos-spark-parity-") as temporary:
        root = Path(temporary)
        units_path = root / "units.jsonl"
        expected_path = root / "expected.json"
        lines = [json.dumps({
            "analysis_unit_id": unit.unit_id,
            "disposition": unit.disposition,
            "category_status": unit.category_status,
            "dimension_id": unit.dimension_id,
        }, sort_keys=True, separators=(",", ":")) for unit in units]
        units_path.write_text("\n".join(lines) + "\n")
        expected_payload = {**expected, "category_domain": [
            item["id"] for item in profile["dimension"]["value_domain"]
        ]}
        expected_path.write_text(json.dumps(expected_payload, sort_keys=True, separators=(",", ":")))

        docker_env = {key: value for key, value in os.environ.items()
                      if key not in {"DOCKER_HOST", "DOCKER_CONTEXT"}}
        context = subprocess.run(
            ["docker", "context", "show"], check=True, capture_output=True,
            text=True, timeout=10, env=docker_env,
        ).stdout.strip()
        endpoint = subprocess.run(
            ["docker", "context", "inspect", context, "--format",
             '{{(index .Endpoints "docker").Host}}'],
            check=True, capture_output=True, text=True, timeout=10, env=docker_env,
        ).stdout.strip()
        if not endpoint.startswith("unix://"):
            raise RuntimeError("Spark parity requires a local Unix-socket Docker context")

        image = subprocess.run(
            ["docker", "--context", context, "image", "inspect", SPARK_IMAGE,
             "--format", "{{.Id}}"],
            check=True, capture_output=True, text=True, timeout=10, env=docker_env,
        ).stdout.strip()
        command = [
            "docker", "--context", context, "run", "--rm", "--network", "none",
            "--memory", SPARK_MEMORY_LIMIT, "--memory-swap", SPARK_MEMORY_LIMIT,
            "--cpus", SPARK_CPU_LIMIT, "--pids-limit", SPARK_PID_LIMIT, "--read-only",
            "--tmpfs", "/tmp:rw,nosuid,size=512m",
            "--env", "SPARK_LOCAL_IP=127.0.0.1",
            "--env", "SPARK_LOCAL_HOSTNAME=localhost",
            "--env", "HOME=/tmp",
            "--env", "JAVA_TOOL_OPTIONS=-XX:ActiveProcessorCount=2 -XX:+UseSerialGC",
            "--mount", f"type=bind,src={Path(__file__).resolve()},dst=/opt/spark/examples/eidos_spark_parity.py,readonly",
            "--mount", f"type=bind,src={units_path},dst=/tmp/eidos_units.jsonl,readonly",
            "--mount", f"type=bind,src={expected_path},dst=/tmp/eidos_expected.json,readonly",
            "--entrypoint", "/opt/spark/bin/spark-submit", SPARK_IMAGE,
            "--master", "local[2]", "--driver-memory", "768m",
            "--conf", "spark.ui.enabled=false",
            "--conf", "spark.driver.bindAddress=127.0.0.1",
            "--conf", "spark.driver.host=127.0.0.1",
            "--conf", "spark.sql.shuffle.partitions=2",
            "/opt/spark/examples/eidos_spark_parity.py",
            "--spark-worker",
        ]
        completed = subprocess.run(
            command, check=False, capture_output=True, text=True, timeout=240,
            env=docker_env,
        )
        if completed.returncode != 0:
            diagnostic = completed.stderr[-3000:].strip()
            raise RuntimeError(f"bounded PySpark process failed ({completed.returncode}): {diagnostic}")
        marker = next((line.removeprefix("EIDOS_SPARK_PARITY=") for line in completed.stdout.splitlines()
                       if line.startswith("EIDOS_SPARK_PARITY=")), None)
        if marker is None or json.loads(marker).get("status") != "pass":
            raise RuntimeError("PySpark did not report a successful parity result")
        container_measurement = json.loads(marker)

    return {
        "status": "pass",
        "spark_image": SPARK_IMAGE,
        "spark_image_id": image,
        "memory_limit": SPARK_MEMORY_LIMIT,
        "cpu_limit": SPARK_CPU_LIMIT,
        "pid_limit": SPARK_PID_LIMIT,
        "duckdb_version": duckdb_version,
        "duration_seconds": round(perf_counter() - started, 3),
        "spark_memory_peak_bytes": container_measurement.get("memory_peak_bytes"),
        "spark_cpu_usage_usec": container_measurement.get("cpu_usage_usec"),
    }


def _spark_worker() -> None:
    import argparse

    from pyspark.sql import SparkSession
    from pyspark.sql import functions as F

    parser = argparse.ArgumentParser()
    parser.add_argument("--spark-worker", action="store_true")
    parser.parse_args()
    expected = json.loads(Path("/tmp/eidos_expected.json").read_text())
    spark = (SparkSession.builder.master("local[2]")
             .appName("eidos-synthetic-m1-parity")
             .config("spark.ui.enabled", "false")
             .config("spark.sql.shuffle.partitions", "2")
             .getOrCreate())
    spark.sparkContext.setLogLevel("ERROR")
    units = spark.read.json("/tmp/eidos_units.jsonl")
    timed = units.filter(F.col("disposition") == "timed")
    undated = units.filter(F.col("disposition") == "undated")
    n = timed.select("analysis_unit_id").distinct().count()
    k = (timed.filter(F.col("category_status") == "known")
         .select("analysis_unit_id").distinct().count())
    undated_count = undated.select("analysis_unit_id").distinct().count()
    status_counts = {row["category_status"]: row["count"] for row in
                     timed.groupBy("category_status").agg(F.countDistinct("analysis_unit_id").alias("count")).collect()}
    category_counts = {row["dimension_id"]: row["count"] for row in
                       timed.filter(F.col("category_status") == "known")
                       .groupBy("dimension_id").agg(F.countDistinct("analysis_unit_id").alias("count")).collect()}
    actual = {
        "N": n,
        "K": k,
        "status_counts": {key: status_counts.get(key, 0) for key in
                          ("known", "unknown", "not_applicable", "missing_field", "empty_value")},
        "category_counts": {key: category_counts.get(key, 0) for key in expected["category_domain"]},
        "undated": undated_count,
    }
    spark.stop()
    if actual != {key: value for key, value in expected.items() if key != "category_domain"}:
        raise SystemExit("PySpark/ DuckDB aggregate parity failed")
    try:
        memory_peak = int(Path("/sys/fs/cgroup/memory.peak").read_text())
    except (OSError, ValueError):
        memory_peak = None
    try:
        cpu_usage = next(
            int(line.split()[1]) for line in Path("/sys/fs/cgroup/cpu.stat").read_text().splitlines()
            if line.startswith("usage_usec ")
        )
    except (OSError, ValueError, StopIteration):
        cpu_usage = None
    print("EIDOS_SPARK_PARITY=" + json.dumps({
        "status": "pass", "memory_peak_bytes": memory_peak, "cpu_usage_usec": cpu_usage,
    }, sort_keys=True, separators=(",", ":")))


if __name__ == "__main__":
    import sys

    if "--spark-worker" in sys.argv:
        _spark_worker()
