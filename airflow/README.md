# EIDOS synthetic batch DAG

This orchestration environment is separate from the core EIDOS runtime. Install
Airflow 3.2.1 using its official Python 3.14 constraints, in a separate virtual
environment. For example:

```sh
python3.14 -m venv .venv-airflow
.venv-airflow/bin/pip install -r airflow/requirements.txt --constraint https://raw.githubusercontent.com/apache/airflow/constraints-3.2.1/constraints-3.14.txt
```

Do not install EIDOS runtime dependencies into this environment; expose `src`
with `PYTHONPATH` so Airflow's constrained SQLAlchemy version remains intact.
Keep Airflow dependencies out of the runtime `pyproject.toml`.

The approved frozen synthetic input and manifest are
`tests/fixtures/batch_release.json` and
`tests/fixtures/batch_release.manifest.json`. Set `EIDOS_BATCH_PAYLOAD`,
`EIDOS_BATCH_MANIFEST`, `EIDOS_BATCH_OUTPUT`, `EIDOS_BATCH_CODE_VERSION`,
`EIDOS_BATCH_SCHEMA_VERSION`, `EIDOS_BATCH_CONFIG_SHA256`, and the guarded
`EIDOS_BATCH_LINEAGE_DATABASE_URL` for the derived SQL index. Airflow supplies
the run ID, task try number, and logical date from its execution context. For a
scheduler-managed run, start the Airflow API server, DAG processor, and scheduler.
Use a `postgresql+psycopg://` URL for the isolated SQL index: this profile pins
psycopg 3, while a plain `postgresql://` URL selects the uninstalled psycopg2 driver.
Only local synthetic fixtures with a `local_synthetic` rights basis are accepted.
The DAG fails closed when frozen bytes or manifest change. Publication writes a
digest-addressed immutable artifact and lineage before atomically updating
`current.json`; historical logical dates retain lineage without replacing a
newer current result.

The M6 quality gate checks the frozen source and transformed artifact schema,
required fields, record IDs, row counts, and checksums before publication. Its
versioned freshness policy allows at most seven days from the manifest's UTC
`frozen_at` to the DagRun's UTC `data_interval_end`; a manual run without an
interval uses its recorded logical date. A reference before `frozen_at` or
after that age limit fails deterministically. Failed quality decisions write
metadata only to `quarantine/` and leave `current.json` and published artifacts
unchanged. A SQL lineage-index failure happens after publication and remains a
separate retryable state; it does not roll back a valid published artifact.
