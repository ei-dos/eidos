# EIDOS

EIDOS is a personal data engineering project that turns conversation exports into a timeline of observed interests and goals. Moonphase represents the saved observation timeline; Reflection explains twelve perspectives, and Account Records provides access to authorized original context. Ambiguous language can remain unassigned rather than forcing a classification.

**Current local pilot: v0.8.** The 10,800 approved meaning positions are displayed on a shared 3D lunar surface. Local, explicitly authorized conversation processing uses multilingual embeddings and versioned evidence memberships. The interface shows a saved current Moonphase, twelve selectable perspectives and account-scoped records; it does not diagnose personality or measure a person’s worth. No public deployment or unrestricted personal-data processing is enabled.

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

The command starts the guarded synthetic harness at `http://127.0.0.1:8000/ui/`. This fixture is for development and regression, not a substitute for the separately authorized owner-local pilot account. Ctrl-C stops the service; use the guarded reset only for the disposable demo database. See the runbook for the current pilot entry and operator commands.

For manual setup, API endpoints, cumulative replay scenarios, and the guarded test command, see the [local runbook](docs/local-runtime.md).

## Local pilot boundary

The Native adapter accepts caller-labeled UTF-8 ChatGPT conversation arrays, preserving file hashes, conversation and message IDs, timestamps, branches, content-part identity and exact text offsets. Unsupported non-text parts and ambiguous records are explicitly excluded or quarantined. Additional export providers are not silently treated as ChatGPT input.

Parsing does not grant permission to analyze a source. The synthetic harness uses an exact-byte approved fixture grant; the owner-local pilot uses its separate, explicitly configured source-rights manifest and authenticated tenant. The same application service and PostgreSQL/pgvector repository enforce source authorization, replay, current selection and original evidence access. The pinned local multilingual model produces normalized embeddings. Eligible evidence can illuminate at most ten meaning cells whose positive cosine similarity is at least 80% of the strongest eligible match; the raw similarity and independent frequency are retained. Observed resemblance is not proof of a stable trait.

Moonphase and Reflection reuse the frozen `pdm-map:v0.7-m4:approved-v1` / `moonphase-geometry:v0.7-m5:approved-v1` catalog and saved authorized snapshot. Core brightness is displayed on the 0–99 scale; decorative lunar texture and animal anchors are not evidence. Reflection presents the representative context and optional grounded explanation. Exact originals are available through Account Records, with account-level authorization, file-level and whole-data deletion. Deletion invalidates related source access and prevents revoked sources from silently replaying; no destructive test runs against a real pilot. Keep personal exports, vectors, credentials and backup archives out of Git.

## How the data moves

```text
Authorized conversation export → validation and quarantine → PostgreSQL
    → HLM (resolve language evidence) → PDM (store eligible observations)
    → Moonphase snapshot → FastAPI → React
```

- **Evidence stays traceable.** Imports retain source identity, message/content-part lineage, source time, and exact text offsets. Account Records requests excerpts on demand; snapshot summaries do not include source text.
- **Replay and deletion have explicit checks.** The same request can be replayed without inflating the projection. The guarded regression tests check that deleting a request invalidates its old snapshot and evidence handles.
- **One native service, separate authorization.** API and CLI share native import; selected projection uses a single current service with source authorization enforced before interpretation. Production permissions are deliberately not enabled. The runtime validates the exact approved geometry artifact without numerically regenerating it.
- **Analytics is a separate path.** The aggregate analytics API and batch profile use authorized synthetic releases, not personal Moonphase data; there is no Analytics or Admin web page in the current product UI. DuckDB provides a SQL baseline, a bounded Spark run checks parity, and local Iceberg snapshots preserve publication history. Failed quality checks and older backfills must not replace the current valid result.

## Review the engineering work

See the [code architecture and module responsibilities](docs/architecture.md) for the current implementation structure.

| Area | Where to start |
| --- | --- |
| Product workflow | [Application service](src/eidos/application) — native import, selected projection and local runtime configuration shared by API/CLI; [Tests](tests/) — Native-format synthetic regression, separate from the runtime |
| Evidence and search | [Stored evidence checks](src/eidos/storage/evidence.py), [pure search policy](src/eidos/search.py), [single PostgreSQL repository facade](src/eidos/storage/repository.py) ([import, deletion, selection, indexing and projection modules](src/eidos/storage/repositories)) |
| Domain and UI | [HLM](src/eidos/hlm), [PDM](src/eidos/pdm), [Moonphase](src/eidos/moonphase), [API](src/eidos/api), [React source](frontend/src), [shared Moonphase view state](frontend/src/moonphase/view.js) and [API response handling](frontend/src/api/client.js) |
| Batch publication and lineage | [Airflow runbook](airflow/README.md), [batch regression workflow](.github/workflows/batch-regression.yml) |
| Synthetic analytics | [DuckDB, Spark and Iceberg verification](tests/analytics/README.md) |

The v0.4 M8 integration checkpoint (`4a9b28e`) recorded **418 PostgreSQL regression tests passing** and browser validation of both the synthetic aggregate explorer and the separate personal Moonphase path using synthetic input. These are local acceptance results, not production or real-user evidence.
