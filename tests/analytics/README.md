# Synthetic analytics verification

This is an isolated test profile for the approved synthetic analytics path. It
does not add DuckDB, PySpark, or Docker to EIDOS runtime dependencies. Use
Python 3.14, matching the repository's `requires-python` range.

## DuckDB and focused tests

From the repository root, create a clean environment and install the exact
analytics test dependencies:

```sh
python3.14 -m venv /tmp/eidos-analytics-venv
/tmp/eidos-analytics-venv/bin/python -m pip install -r tests/analytics/requirements.txt
PYTHONPATH=src /tmp/eidos-analytics-venv/bin/python -m pytest -q tests/analytics
```

DuckDB is pinned to `2.0.0`; the aggregation code fails closed for a different
version because Parquet output and SQL parity are part of the regression
contract.

## Bounded local Spark parity

The optional parity run requires a local Docker Engine accessible through a
Unix-socket context. It uses the official Apache Spark image pinned by digest:

```text
apache/spark@sha256:acfe7e06e95dd13aa32ee03c464766900d52fba15f58e421f8e1213ec041bb94
```

From the repository root, run:

```sh
PYTHONPATH=src:tests /tmp/eidos-analytics-venv/bin/python -c 'from datetime import datetime, timezone; from pathlib import Path; from analytics.spark_parity import run_pinned_spark_parity; root=Path("tests/analytics/fixtures"); print(run_pinned_spark_parity(payload_path=root/"synthetic_observation_release.json", rights_manifest_path=root/"synthetic_observation_rights.json", profile_path=root/"synthetic_observation_profile.json", evaluated_at=datetime(2026,12,14,6,tzinfo=timezone.utc)))'
```

The helper invokes `docker --context "$(docker context show)" run --rm` against
the current local Unix-socket Docker context, with `--network none`,
`--memory 3g --memory-swap 3g --cpus 2 --pids-limit 256 --read-only`, and
`--tmpfs /tmp:rw,nosuid,size=512m`. It binds only the helper and temporary
normalized synthetic input and expected aggregate files, all read-only. Spark
runs `spark-submit --master local[2] --driver-memory 768m` with two shuffle
partitions; no cloud,
external network, paid service, or product runtime is used. Docker removes the
container on exit, and the helper removes its temporary host directory. The
Spark image may remain cached locally; remove only this exact image if cleanup
is desired and no other task is using it:

```sh
docker image rm apache/spark@sha256:acfe7e06e95dd13aa32ee03c464766900d52fba15f58e421f8e1213ec041bb94
```

## Local PyIceberg and SQLite snapshot profile

The Iceberg runtime is a separate disposable profile; none of these packages
are EIDOS product dependencies. It uses the exact E61 invented-ID release, M4
manifest and M2 profile. Tests create a SQLite catalog and filesystem warehouse
inside pytest's temporary directory and remove them at test teardown.

```sh
python3.14 -m venv /tmp/eidos-analytics-iceberg-venv
/tmp/eidos-analytics-iceberg-venv/bin/python -m pip install -r tests/analytics/iceberg-requirements.txt
/tmp/eidos-analytics-iceberg-venv/bin/python -m pip check
PYTHONPATH=src /tmp/eidos-analytics-iceberg-venv/bin/python -m pytest -q tests/analytics
```

`iceberg-requirements.txt` pins PyIceberg 0.12.0 with only its `pyarrow` and
`sql-sqlite` extras, DuckDB 2.0.0, pytest, and resolved dependencies. The tests
exercise real SQLite catalog commits, snapshots, current-pointer recovery,
same-intent replay, changed source/config fingerprints, and pre-commit fault
handling. Every new intent adds one append-only snapshot with an opaque
`intent_sha256` column; `current.json` selects the active aggregate version by
that value. Replay must add no snapshots, and older replay cannot move the
pointer backward. No broker or external service is started.
