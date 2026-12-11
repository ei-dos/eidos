# EIDOS synthetic batch DAG

This orchestration environment is separate from the core EIDOS runtime. Install
Airflow 3.2.1 using its official Python 3.14 constraints, in a separate virtual
environment. For example:

```sh
python3.14 -m venv .venv-airflow
.venv-airflow/bin/pip install 'apache-airflow==3.2.1' --constraint https://raw.githubusercontent.com/apache/airflow/constraints-3.2.1/constraints-3.14.txt
```

Do not install EIDOS runtime dependencies into this environment; expose `src`
with `PYTHONPATH` so Airflow's constrained SQLAlchemy version remains intact.
Keep Airflow dependencies out of the runtime `pyproject.toml`.

Before triggering `eidos_synthetic_batch_v1`, create a frozen manifest with
`eidos.batch.freeze_release`. Set `EIDOS_BATCH_PAYLOAD`, `EIDOS_BATCH_MANIFEST`,
`EIDOS_BATCH_OUTPUT`, `EIDOS_BATCH_RUN_ID`, `EIDOS_BATCH_CODE_VERSION`,
`EIDOS_BATCH_SCHEMA_VERSION`, and `EIDOS_BATCH_CONFIG_SHA256`. Set
`EIDOS_BATCH_ATTEMPT` to the current retry/backfill attempt. Only local synthetic
fixtures with a `local_synthetic` rights basis are accepted. The DAG fails closed
when the frozen bytes or manifest change. Publication writes a digest-addressed
immutable artifact and lineage record before atomically replacing `current.json`.
