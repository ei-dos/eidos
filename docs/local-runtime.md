# EIDOS local runtime runbook

Evidence-grounded exploration of language traces and their changes over time. The v0.1 runtime carries validated source bytes through PostgreSQL storage, HLM/PDM projection, Moonphase snapshots, and an authenticated read-only API. It preserves source identity, message/content-part lineage, exact evidence spans, and source-time provenance.

## Data engineering portfolio exercises

- [Kafka: synthetic publication and recovery](../portfolio/kafka_synthetic/README.md). Out-of-order delivery, duplicate handling, and consumer restart are checked against an independent PostgreSQL baseline. This single-broker exercise runs separately from the product runtime.

## Verified local runtime

- CPython 3.14.7 with the supported 3.14 minor line
- uv 0.13.13 and the committed `uv.lock`
- Docker 29.8.2 with Compose 5.6.0
- PostgreSQL 18.7 using the image and digest pinned in `compose.yaml`
- FastAPI with the pinned Uvicorn ASGI server
- Node 24.21.0 builds the browser UI with the React, ReactDOM, and esbuild versions pinned in `frontend/package-lock.json`

## Clean local run

### Bounded local HLM/PDM embedding

The optional `embedding` dependency group pins the single local
`Qwen/Qwen3-Embedding-0.6B` interface. Download model files before handling
evidence, then supply the local snapshot path. Runtime loading uses local files
only and does not send text to Hugging Face or another service.

```sh
uv sync --locked --group embedding --python 3.14.7
uv run --locked --group embedding hf download Qwen/Qwen3-Embedding-0.6B \
  --revision 97b0c614be4d77ee51c0cef4e5f07c00f9eb65b3 \
  --cache-dir .venv/hf-cache
export EIDOS_QWEN_SNAPSHOT=.venv/hf-cache/models--Qwen--Qwen3-Embedding-0.6B/snapshots/97b0c614be4d77ee51c0cef4e5f07c00f9eb65b3
```

`eidos.hlm.embedding.LocalQwenEmbedding` verifies the pinned model, tokenizer
and config bytes before loading. It accepts nonempty text up to 4,096
characters, tokenizes at most 512 tokens, uses the final non-padding token,
and returns a finite L2-normalized 1,024-dimensional vector. Indexed text and
queries use that same policy and version; cosine similarity is a candidate
signal only. `eidos.application.project_contextual_evidence` validates a
message/span, passes its source context to HLM, and uses the same local embedder
to compare only the two approved predecessor PDM prototypes. A candidate needs
cosine similarity at least 0.60 and a 0.05 margin over the runner-up. PDM needs
both supported HLM evidence and a matching typed candidate; its domain
calculation does not execute the model. This M2 path does not vectorize the
10,800-map target or connect Moonphase brightness. The existing
PostgreSQL span index checks source rights, withdrawal, lineage, tenant and
active selection. The model loads before the index transaction; text inference
for an index write runs only after those checks.

Use a local Docker context. The database helper accepts only the loopback `eidos_m1_test` database, the non-superuser `eidos_m1_app` role, and the project-owned `eidos_m1_pgdata` volume. It checks ownership labels before using or removing the volume. Do not point it at a personal database.

Install CPython 3.14.7, uv 0.13.13, Docker 29.8.2, Compose 5.6.0, and Node 24.21.0 before running these commands. The frontend has a separate pinned npm install.

From the repository root:

```sh
uv sync --locked --python 3.14.7
cp .env.example .env
uv run --locked --no-sync python tests/environment/db.py up
uv run --locked --no-sync python tests/environment/db.py verify
uv run --locked --no-sync python tests/environment/db.py migrate
```

Export the local placeholder environment values for the application command, then run the approved synthetic fixture through the installed module entrypoint:

```sh
. ./.env
export EIDOS_DATABASE_URL
uv run --locked python -m eidos \
  --tenant-id synthetic-demo \
  --input tests/fixtures/m1_synthetic.json
```

The CLI prints import/quarantine identifiers and replay status only. It does not print source message text. Repeating the same fixture is idempotent. Parser-invalid records are persisted without inventing source IDs; identical byte digests replay idempotently, while distinct invalid records remain separate.

## Authenticated read-only API

The API resolves bearer tokens to tenant IDs from the required `EIDOS_API_PRINCIPALS_JSON` process environment variable. The value is a JSON object mapping high-entropy tokens to tenant IDs. The service fails closed when it is missing or invalid. Keep tokens in a local secret store or process environment; do not commit them or pass them as command-line arguments. `.env.example` leaves this setting empty.

Run locally against the guarded PostgreSQL database after setting `EIDOS_API_PRINCIPALS_JSON` in the server process environment:

```sh
uv run --locked uvicorn eidos.api.app:app --host 127.0.0.1 --port 8000 --no-access-log
```

- `GET /v1/snapshots/{stored_snapshot_id}?request_id=…&item_order=0` returns active snapshot versions, counts, and cell summaries without source text.
- `GET /v1/snapshots/{stored_snapshot_id}/cells/{slot_id}/evidence?request_id=…&item_order=0` explicitly requests exact evidence spans. Evidence is returned only when tenant, active snapshot alias, cell membership, and stored source/PDM lineage agree.

Both endpoints are read-only and set `Cache-Control: no-store`. Missing, cross-tenant, and stale snapshot aliases return the same not-found response. A valid slot with no active observation returns `unobserved` without text. API-only checks do not provide browser acceptance.

## Browser UI (M5)

Build the authored same-origin React assets from the committed lockfile:

```sh
cd frontend
npm ci
npm run build
cd ..
```

Start the local API as described above with `EIDOS_API_PRINCIPALS_JSON` configured in the server process environment, then open `http://127.0.0.1:8000/ui/` on that same origin. Enter the bearer token, inclusive local start and end dates, IANA timezone, request ID, and item order. The UI sends those fields to `POST /v1/snapshots/project` and displays the returned stored snapshot ID, UTC half-open bounds, counts, cell coordinates, and brightness. The server interprets the selected dates in the supplied timezone. The token stays in page memory and Reset clears the form and results. Projection summaries contain no source text; exact evidence is fetched only after selecting Request evidence on a cell.

UI acceptance uses a headless browser against the real loopback API and guarded synthetic PostgreSQL database; a static preview alone is not that acceptance check.

## M7 replay and reset smoke

Run the guarded v0.1 compatibility path from the repository root after installing the pinned tools and completing `npm ci` in `frontend` as shown above. This is the default scenario:

```sh
uv run --locked python tests/environment/local_runtime_smoke.py
```

The smoke refuses to run if the owned EIDOS test container or volume already exists, so it cannot reset another run's database. It creates the guarded database, verifies the target, migrates a fresh volume, imports the fixed synthetic fixture with a stable request ID, replays it, and checks stored IDs and counts. It builds the UI, starts the authenticated API on `127.0.0.1:8000`, and pauses for the CTO-coordinated headless browser to project the same request, search its exact source identity, request a cell's evidence, and reveal a span. A 0600 temporary bearer-token file is shown by path only and removed by the script. The CTO records browser evidence separately; continuing the script does not count as that evidence. After the browser check, the smoke deletes the request while the API is live and verifies old snapshot, evidence, search, and status handles return 404. It then stops the API, runs the guarded reset, and checks that the EIDOS container and volume are gone. The script removes a temporary `.env` only when it created that file from `.env.example`.

The explicit v0.2 scenario adds a single M1 active selection (generation 1), stores and replays its PDM/Moonphase projection, then imports one mixed M2 request with a valid item and a missing-`source_time` quarantined item. It checks that the M1 alias remains selected, the invalid item has no eligible evidence or PDM observation, and API status and lineage retain the expected identifiers and versions. At the browser checkpoint, the CTO verifies the live API/UI and exact selected evidence metadata. Deleting the selected M1 request must make its old API handles return 404 and remove its source and derived rows before guarded reset. The separate M8 scenario below covers partial overlap and cumulative active selection.

Run it explicitly with:

```sh
uv run --locked python tests/environment/local_runtime_smoke.py --scenario v0.2
```

## M8 partial-overlap cumulative smoke

Run the M8 scenario once against one fresh guarded PostgreSQL 18.7 database. It imports the unchanged I1 fixture, a distinct-intent identical full export, and the byte-pinned M2/E3-only revision-2 fixture. It checks same-request replay, the mixed accepted/quarantined M2 case, same-revision changed-body quarantine, retained per-import E3 references, and the I1+I2 aggregate (E3 once, A F2/.6667, B F1/.5, E4 unassigned as ambiguous, E5 unknown-time count 1, and assistant E6 absent/ineligible). The identical full export must create a distinct import without increasing counts.

```sh
uv run --locked python tests/environment/local_runtime_smoke.py --scenario m8
```

The script persists the active-selection snapshot through `project_active_stored_pdm_selection`; the existing single-request `POST /v1/snapshots/project` check runs separately and does not create the combined snapshot. At each live browser checkpoint, use **Load a saved current snapshot** with the printed snapshot ID and active request/item alias. Do not click **Project date range** for the combined result. The checkpoints cover combined I1+I2, I1 exclusion with I2-only A F1/.5, B inactive, unknown-time 0, unassigned 0, and E6 absent; I1 reinclusion; I1 request deletion with I2-only values; and final I2 source deletion with empty selection. Combined and re-included views must show E4 unassigned=1 (ambiguous), E5 unknown-time=1, and E6 absent/ineligible. Each selection change must stale the prior snapshot/evidence/lineage handles.

The combined cell evidence row has one persisted import owner. The script reads that owner from PostgreSQL and uses its matching active alias for combined E18/E35 evidence; it does not claim both aliases can expose the same physical cell row at once. After I1 is excluded or deleted, the I2-only snapshot must expose E3 through I2 revision 2. The fixed M6 music-preference search remains pinned to I1 revision 1; M8 verifies I2 E3 using E18 cell evidence and E35 lineage. The API summary contains no source text; text is returned only on the explicit evidence request. A second synthetic tenant checks RLS and no-store 404 behavior. Continue each prompt only after the CTO has completed that browser checkpoint; entering `CONTINUE` is teardown control, not browser evidence. The owned database and volume, temporary environment file and token are reset or removed by the script.

## Tests and cleanup

Run the full deterministic suite against the guarded disposable database:

```sh
uv run --locked pytest -q
```

Reset removes only the labeled EIDOS M1 test container and volume:

```sh
uv run --locked --no-sync python tests/environment/db.py reset
```

The runtime includes the local authenticated browser UI described above; the assets are built from `frontend/src` using the pinned frontend lockfile and served by the same-origin API. Use only the approved synthetic fixture. Keep `.env`, bearer tokens, personal exports, and generated data out of Git. The runtime does not use external models or cloud services. API-only checks do not replace the required headless browser acceptance against the real loopback service.
