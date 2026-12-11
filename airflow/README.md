# EIDOS synthetic batch DAG

This orchestration environment is separate from the core EIDOS runtime. Install
Airflow 3.1.5 using its official constraints file for the selected Python version,
then install this repository in editable mode. Keep Airflow dependencies out of
the runtime `pyproject.toml`.

Before triggering `eidos_synthetic_batch_v1`, create a frozen manifest with
`eidos.batch.freeze_release`. Set `EIDOS_BATCH_PAYLOAD`, `EIDOS_BATCH_MANIFEST`,
`EIDOS_BATCH_OUTPUT`, `EIDOS_BATCH_RUN_ID`, `EIDOS_BATCH_CODE_VERSION`,
`EIDOS_BATCH_SCHEMA_VERSION`, and `EIDOS_BATCH_CONFIG_SHA256`. Set
`EIDOS_BATCH_ATTEMPT` to the current retry/backfill attempt. Only local synthetic
fixtures with a `local_synthetic` rights basis are accepted. The DAG fails closed
when the frozen bytes or manifest change. Publication writes a digest-addressed
immutable artifact and lineage record before atomically replacing `current.json`.
