# EIDOS

EIDOS is a personal data engineering project that turns conversation exports into a timeline of observed interests and goals. Moonphase represents the saved observation timeline; Reflection explains twelve perspectives, and Account Records provides access to authorized original context. Ambiguous language can remain unassigned rather than forcing a classification.

**Current local pilot: v0.8.** The 10,800 approved meaning positions are displayed on a shared 3D lunar surface. Local, explicitly authorized conversation processing uses multilingual embeddings and versioned evidence memberships. The interface shows a saved current Moonphase, twelve selectable perspectives and account-scoped records; it does not diagnose personality or measure a person’s worth. No public deployment or unrestricted personal-data processing is enabled.

## Local setup and regression

Tested toolchain: Python 3.14.7, uv 0.13.13, Docker 29.8.2 / Compose 5.6.0, and Node 24.21.0. Python and frontend dependencies are pinned in the lockfiles.

```sh
git clone https://github.com/ei-dos/eidos.git
cd eidos
uv sync --locked --group embedding --python 3.14.7
(cd frontend && npm ci && npm run build && npm test)
uv run --locked pytest tests/hlm tests/ingestion tests/pdm tests/moonphase tests/application
```

The product UI accepts an authorized account only. Synthetic regression fixtures remain in `tests/`, with separate disposable PostgreSQL targets. See the [local runbook](docs/local-runtime.md) for the private pilot configuration, operator commands and guarded database tests.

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

## Review the engineering work

See the [code architecture and module responsibilities](docs/architecture.md) for the current implementation structure.

| Area | Where to start |
| --- | --- |
| Product workflow | [Application service](src/eidos/application) — native import, selected projection and local runtime configuration shared by API/CLI; [Tests](tests/) — Native-format synthetic regression, separate from the runtime |
| Evidence and search | [Stored evidence checks](src/eidos/storage/evidence.py), [pure search policy](src/eidos/search.py), [single PostgreSQL repository facade](src/eidos/storage/repository.py) ([import, deletion, selection, indexing and projection modules](src/eidos/storage/repositories)) |
| Domain and UI | [HLM](src/eidos/hlm), [PDM](src/eidos/pdm), [Moonphase](src/eidos/moonphase), [API](src/eidos/api), [React source](frontend/src), [shared Moonphase view state](frontend/src/moonphase/view.js) and [API response handling](frontend/src/api/client.js) |

Historical synthetic aggregate and Airflow experiments remain available in Git history at `060e40c`. They are not part of the current product or its regression suite.
