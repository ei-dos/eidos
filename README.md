# EIDOS

EIDOS is a personal data engineering project that turns conversation exports into a timeline of observed interests and goals. In the Moonphase view, a reader can select a cell and inspect the exact excerpt behind it. Ambiguous language can remain unassigned rather than forcing a classification.

**Current local pilot: v0.7 M7 (synthetic only).** The approved map contains 10,800 frozen meaning coordinates. The Moonphase view shows every position, keeps inactive positions dim, and uses the current approved snapshot to light observed cells and order the twelve profiles. The runnable projection still demonstrates one approved control-preference meaning; it does not establish general semantic assignment. Real-user authorization and production deployment remain outside this pilot.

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

Open `http://127.0.0.1:8000/ui/`, choose the approved synthetic conversation and January 6, 2026, project the period, and select the cell to inspect its evidence. The same-origin local demo session needs no manually entered token. The demo is bounded to one approved meaning, not proof of general semantic coverage. Ctrl-C stops the service; the guarded reset in the runbook removes only the disposable test database. Replays, source deletion, access controls and Native stored-state invariants are covered by the regression suite; there is no historical write/demo entry point.

For manual setup, API endpoints, cumulative replay scenarios, and the guarded test command, see the [local runbook](docs/local-runtime.md).

## Local pilot boundary

The Native adapter accepts one or more caller-labeled UTF-8 `conversations.json` files containing conversation arrays. It preserves source file hashes, conversation and message IDs, timestamps, branches, content-part identity, and exact text offsets. Invalid or ambiguous entries abstain; image, audio, video, and file parts are not evidence. A ZIP archive, an arbitrary JSON schema, and actual personal exports are outside this local pilot input contract.

Parsing an input does not authorize its projection. The runnable pilot is limited to the EIDOS-authored synthetic control-preference file and its exact-byte local-use rights manifest. The current source policy checks the approved source hash and locator before interpretation and again on selected readback; other files need a separately approved rights and source policy. The rights scope covers local read, transform, embed, index, query, rebuild, and delete. It grants no external release or actual-user processing.

The approved PDM map is `pdm-map:v0.7-m4:approved-v1` with 10,800 frozen positions in `moonphase-geometry:v0.7-m5:approved-v1`. The application service checks source rights before the HLM/PDM projection; pure Moonphase rules aggregate the result, and PostgreSQL holds tenant-scoped imports, selections, memberships, and snapshots. The same FastAPI application serves the React UI. Repository operations use tenant-scoped transactions and stable source IDs and hashes so identical import or projection replay retains its identity. Stored message, span, membership, and snapshot lineage lets readback recheck current rights and reject stale handles. Source deletion revokes the old selection, snapshot, search, and evidence handles; a new source read needs a new rights decision. The demo database and model snapshot stay local, with the API bound to loopback. This synthetic pilot does not establish general language quality, tenant production readiness, or permission for real data.

The map geometry is an approved fixed artifact, not a new observation. Its dim positions do not imply evidence. Current snapshot cells supply the active display brightness on the shared 0–99 scale, while the raw aggregate remains available in cell detail. Profile summaries and order come from that same authorized snapshot; exact source spans appear only after an explicit evidence request.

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
| Product workflow | [Application service](src/eidos/application) — native import, selected projection and local runtime configuration shared by API/CLI; [Tests](tests/) — Native-format synthetic regression, separate from the runtime |
| Evidence and search | [Stored evidence checks](src/eidos/storage/evidence.py), [pure search policy](src/eidos/search.py), [single PostgreSQL repository facade](src/eidos/storage/repository.py) ([import, deletion, selection, indexing and projection modules](src/eidos/storage/repositories)) |
| Domain and UI | [HLM](src/eidos/hlm), [PDM](src/eidos/pdm), [Moonphase](src/eidos/moonphase), [API](src/eidos/api), [React source](frontend/src), [shared Moonphase view state](frontend/src/moonphase/view.js) and [API response handling](frontend/src/api/client.js) |
| Batch publication and lineage | [Airflow runbook](airflow/README.md), [batch regression workflow](.github/workflows/batch-regression.yml) |
| Synthetic analytics | [DuckDB, Spark and Iceberg verification](tests/analytics/README.md) |
| Event delivery and recovery | [Kafka exercise](portfolio/kafka_synthetic/README.md): out-of-order messages, a duplicate, and consumer restart checked against an independent PostgreSQL baseline. The broker is not a product dependency. |

The v0.4 M8 integration checkpoint (`4a9b28e`) recorded **418 PostgreSQL regression tests passing** and browser validation of both the synthetic aggregate explorer and the separate personal Moonphase path using synthetic input. These are local acceptance results, not production or real-user evidence.
