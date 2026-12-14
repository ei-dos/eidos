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
are EIDOS product dependencies. It uses the frozen E61 source triplet and the
second PM-approved invented-ID release, each paired with its own exact M4
manifest and versioned M2 profile. Runtime accepts only those two checked-in
path triplets. The second triplet is pinned by release SHA256
`a085d20c282527000dd2e5f6ce64f365a6819f0e65c987996770f00f0b432bea`, rights
SHA256 `642181c18ec6eebcf18fb5e4ea11b943cf413faf7eca40adc7979ef58524e19d`, and
profile SHA256 `1d815221969864c5f315e8778711c7c7be7dc734072111cea3c8b9df3de9fb97`.
Tests create a SQLite catalog and filesystem warehouse inside pytest's
temporary directory and remove them at test teardown.

```sh
python3.14 -m venv /tmp/eidos-analytics-iceberg-venv
/tmp/eidos-analytics-iceberg-venv/bin/python -m pip install -r tests/analytics/iceberg-requirements.txt
/tmp/eidos-analytics-iceberg-venv/bin/python -m pip check
PYTHONPATH=src /tmp/eidos-analytics-iceberg-venv/bin/python -m pytest -q tests/analytics
```

`iceberg-requirements.txt` pins PyIceberg 0.12.0 with only its `pyarrow` and
`sql-sqlite` extras, DuckDB 2.0.0, pytest, and resolved dependencies. The tests
exercise real SQLite catalog commits, snapshots, current-pointer recovery,
same-intent replay, cross-source/config lineage, concurrent replay, and faults
both before commit and after snapshot append. Every new intent adds one append-only snapshot with an opaque
`intent_sha256` column; `current.json` selects the active aggregate version by
that value. Replay must add no snapshots, and older replay cannot move the
pointer backward. No broker or external service is started.

## M6 quality gate and immutable freshness

The M6 runner validates the source/profile shape, required keys and types,
duplicate-unit relationship policy, Python versus DuckDB N/K statistics, the
M2 denominator and suppression rows, aggregate schema/key uniqueness, and exact
regeneration before it creates an Iceberg snapshot or aggregate artifact.
Prepublication quality failures produce one sanitized immutable record under
`<output-root>/quarantine/<sha256(run_id)>.json`; they do not change the active
pointer, snapshot history, artifact lineage, or SQL projection. Failures after
an Iceberg append or during a derived-index projection are not classified as
quality failures and remain separately retryable.

The original release, M4 rights, and M2 profile bytes remain unchanged. The
separate versioned freshness sidecar is
`tests/analytics/fixtures/synthetic_observation_m6_freshness_v1.json`, SHA256
`05b63b70aa8b874ede3bd8ee9e4be5a9a3a3b637ecc0431d36ad93673ca1b8c5`. Its two
records each bind the exact payload SHA, M4 manifest SHA, M2 profile SHA, source
identity, and the one-time controlled freeze timestamp `2026-12-14T08:46:14Z`.
The timestamp was captured at the controlled freeze event and is not inferred
from file metadata or rewritten on retry. The pinned maximum age is 31,536,000
seconds (365 days). A run reference before `frozen_at` fails with
`release_frozen_after_run_reference`; an age greater than the limit fails with
`release_stale_at_run_reference`; equality at either boundary is allowed.

The publisher requires an immutable Airflow reference. Pass the actual
`data_interval_end` when present. For a `schedule=None` DagRun, pass its
`logical_date`. `evaluated_at` remains only the M4 rights evaluation input and
is never used as a freshness fallback. Same-run retries pass the same Airflow
reference, producing the same quality decision and intent. A historical
backfill creates its own snapshot and lineage when valid, but cannot replace a
current snapshot whose immutable freshness reference is later. Pointer
promotion compares UTC timestamps stored in Iceberg snapshot metadata; the
public `current.json` field schema is unchanged.

Example caller binding for an Airflow task:

```python
run_iceberg_aggregation(
    ..., evaluated_at=(context["dag_run"].data_interval_end or context["logical_date"]),
    data_interval_end=context["dag_run"].data_interval_end,
    logical_date=context["logical_date"], run_id=context["dag_run"].run_id,
)
```
