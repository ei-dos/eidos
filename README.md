# EIDOS

EIDOS is a personal data engineering project that turns conversation exports into a timeline of observed interests and goals. In the Moonphase view, a reader can select a cell and inspect the exact excerpt behind it. Ambiguous language can remain unassigned rather than forcing a classification.

**Current checkpoint: v0.7 M5 (synthetic only).** The approved map contains 10,800 frozen meaning coordinates; the current native projection demonstrates a single approved control-preference meaning. Real-user authorization, general semantic assignment, M6 and later milestones, and production deployment are not part of this checkpoint. The local demo below exercises the current selected-native M5 path.

## Try the local demo

Use a fresh clone and a local Docker context. The demo uses a disposable PostgreSQL database and binds the API to loopback. It refuses to reuse an existing EIDOS demo container or volume; do not point it at a personal database.

Tested toolchain: Python 3.14.7, uv 0.13.13, Docker 29.8.2 / Compose 5.6.0, and Node 24.21.0. Python and frontend dependencies are pinned in the lockfiles.

```sh
git clone https://github.com/ei-dos/eidos.git
cd eidos
uv sync --locked --group embedding --python 3.14.7
# Configure the installed pinned Qwen model as described in the local runbook.
cp .env.example .env
uv run --locked python tests/environment/db.py up
uv run --locked python tests/environment/db.py migrate
(cd frontend && npm ci && npm run build)
uv run --locked --group embedding python tests/environment/native_demo.py
```

Open `http://127.0.0.1:8000/ui/`, choose the approved synthetic conversation and January 6, 2026, project the period, and select the cell to inspect its evidence. The same-origin local demo session needs no manually entered token. The demo is bounded to one approved meaning, not proof of general semantic coverage. Ctrl-C stops the service; the guarded reset in the runbook removes only the disposable test database. Replays, source deletion, access controls and historical stored-state invariants are covered by the regression suite; there is no historical write/demo entry point.

For manual setup, API endpoints, cumulative replay scenarios, and the guarded test command, see the [local runbook](docs/local-runtime.md).

## How the data moves

```text
Synthetic conversation export → validation and quarantine → PostgreSQL
    → HLM (resolve language evidence) → PDM (store eligible observations)
    → Moonphase snapshot → FastAPI → React
```

- **Evidence stays traceable.** Imports retain source identity, message/content-part lineage, source time, and exact text offsets. The browser requests excerpts on demand; snapshot summaries do not include source text.
- **Replay and deletion have explicit checks.** The same request can be replayed without inflating the projection. The guarded regression tests check that deleting a request invalidates its old snapshot and evidence handles.
- **One native service, separate authorization.** API and CLI share native import; selected projection uses a single current service with source authorization enforced before interpretation. Production permissions are deliberately not enabled. The runtime validates the exact approved geometry artifact without numerically regenerating it.
- **Analytics is a separate path.** The aggregate explorer uses authorized synthetic releases, not personal Moonphase data. DuckDB provides a SQL baseline, a bounded Spark run checks parity, and local Iceberg snapshots preserve publication history. Failed quality checks and older backfills must not replace the current valid result.

## Review the engineering work

See the [code architecture and module responsibilities](docs/architecture.md) for the current implementation structure.

| Area | Where to start |
| --- | --- |
| Product workflow | [Application service](src/eidos/application) — native import, selected projection and local runtime configuration shared by API/CLI; [Tests](tests/) — synthetic and historical stored-state regression, separate from the runtime |
| Evidence and search | [Stored evidence checks](src/eidos/storage/evidence.py), [pure search policy](src/eidos/search.py), [single PostgreSQL repository facade](src/eidos/storage/repository.py) ([import, deletion, selection, indexing and projection modules](src/eidos/storage/repositories)) |
| Domain and UI | [HLM](src/eidos/hlm), [PDM](src/eidos/pdm), [Moonphase](src/eidos/moonphase), [API](src/eidos/api), [React source](frontend/src), [shared Moonphase view state](frontend/src/moonphase/view.js) and [API response handling](frontend/src/api/client.js) |
| Batch publication and lineage | [Airflow runbook](airflow/README.md), [batch regression workflow](.github/workflows/batch-regression.yml) |
| Synthetic analytics | [DuckDB, Spark and Iceberg verification](tests/analytics/README.md) |
| Event delivery and recovery | [Kafka exercise](portfolio/kafka_synthetic/README.md): out-of-order messages, a duplicate, and consumer restart checked against an independent PostgreSQL baseline. The broker is not a product dependency. |

The v0.4 M8 integration checkpoint (`4a9b28e`) recorded **418 PostgreSQL regression tests passing** and browser validation of both the synthetic aggregate explorer and the separate personal Moonphase path using synthetic input. These are local acceptance results, not production or real-user evidence.
