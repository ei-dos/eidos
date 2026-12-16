# EIDOS

EIDOS is a personal data engineering project that turns conversation exports into a timeline of observed interests and goals. In the Moonphase view, a reader can select a cell and inspect the exact excerpt behind it. Ambiguous language can remain unassigned rather than forcing a classification.

**Current checkpoint: v0.4 M8.** The local demo uses checked-in synthetic data. Real-user validation, production deployment, and later roadmap work are outside this checkpoint.

## Try the local demo

Use a fresh clone and a local Docker context. The demo uses a disposable PostgreSQL database and binds the API to loopback. It refuses to reuse an existing EIDOS demo container or volume; do not point it at a personal database.

Tested toolchain: Python 3.14.7, uv 0.13.13, Docker 29.8.2 / Compose 5.6.0, and Node 24.21.0. Python and frontend dependencies are pinned in the lockfiles.

```sh
git clone https://github.com/ei-dos/eidos.git
cd eidos
uv sync --locked --python 3.14.7
(cd frontend && npm ci)
uv run --locked python tests/environment/local_runtime_smoke.py
```

At the browser checkpoint, open `http://127.0.0.1:8000/ui/`. Use the request ID, date range, timezone, and temporary local token-file path printed by the script. Project the range, select a cell, and request its evidence. The terminal pauses so you can check the UI. Type `CONTINUE` to run deletion and cleanup checks; that input does not by itself verify what the browser displayed.

For manual setup, API endpoints, cumulative replay scenarios, and the guarded test command, see the [local runbook](docs/local-runtime.md).

## How the data moves

```text
Synthetic conversation export → validation and quarantine → PostgreSQL
    → HLM (resolve language evidence) → PDM (store eligible observations)
    → Moonphase snapshot → FastAPI → React
```

- **Evidence stays traceable.** Imports retain source identity, message/content-part lineage, source time, and exact text offsets. The browser requests excerpts on demand; snapshot summaries do not include source text.
- **Replay and deletion have explicit checks.** The same request can be replayed without inflating the projection. The guarded smoke scenarios check that deleting a request invalidates its old snapshot and evidence handles.
- **Analytics is a separate path.** The aggregate explorer uses authorized synthetic releases, not personal Moonphase data. DuckDB provides a SQL baseline, a bounded Spark run checks parity, and local Iceberg snapshots preserve publication history. Failed quality checks and older backfills must not replace the current valid result.

## Review the engineering work

| Area | Where to start |
| --- | --- |
| Product data and UI | [Pipeline](src/eidos/pipeline.py), [PostgreSQL storage](src/eidos/storage), [API](src/eidos/api), [React source](frontend/src) |
| Batch publication and lineage | [Airflow runbook](airflow/README.md), [batch regression workflow](.github/workflows/batch-regression.yml) |
| Synthetic analytics | [DuckDB, Spark and Iceberg verification](tests/analytics/README.md) |
| Event delivery and recovery | [Kafka exercise](portfolio/kafka_synthetic/README.md): out-of-order messages, a duplicate, and consumer restart checked against an independent PostgreSQL baseline. The broker is not a product dependency. |

The v0.4 M8 integration checkpoint (`4a9b28e`) recorded **418 PostgreSQL regression tests passing** and browser validation of both the synthetic aggregate explorer and the separate personal Moonphase path using synthetic input. These are local acceptance results, not production or real-user evidence.
