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
signal only. `eidos.application.diagnostics.context.project_contextual_evidence` validates a
message/span, passes its source context to HLM, and uses the same local embedder
to compare only the two approved predecessor PDM prototypes. A candidate needs
cosine similarity at least 0.60 and a 0.05 margin over the runner-up. PDM needs
both supported HLM evidence and a matching typed candidate; its domain
calculation does not execute the model. This historical M2 diagnostic does not vectorize the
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
  --action run --tenant-id synthetic-demo \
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

Set `EIDOS_QWEN_SNAPSHOT` to the installed pinned local model described above, migrate the guarded DB, then start the current approved native demo:

```sh
uv run --locked --group embedding python tests/environment/native_demo.py
```

Open `http://127.0.0.1:8000/ui/`. Choose the synthetic conversation and project January 6, 2026. The visible selection uses the same-origin local session, shared native projection service and verified readback. Select a cell to explicitly request evidence. No bearer token, request ID, source hash, or stored snapshot ID is needed in the product UI. The sample covers one approved meaning and does not enable real-user data.

The CLI can project the same authorized selection via `--action project-native --conversation-choice N --selection-generation G --start-date YYYY-MM-DD --end-date YYYY-MM-DD --timezone UTC` using the same configured local embedding and rights manifest. The bearer-authenticated batch panel is separate read-only diagnostics, not the user journey.

## Historical API and DB regression diagnostics

The existing smoke harness exercises the earlier fixture contracts, request replay, cumulative selection, exact source lineage, stale handles, deletion and guarded teardown through CLI and authenticated API. It is no longer a browser demo and does not pause for retired manual UI forms.

```sh
uv run --locked python tests/environment/local_runtime_smoke.py
uv run --locked python tests/environment/local_runtime_smoke.py --scenario v0.2
uv run --locked python tests/environment/local_runtime_smoke.py --scenario m8
```

The M8 scenario continues to verify deduplicated overlapping source observations, excluded/reincluded aliases, stale snapshot/evidence/lineage handles and final deletion. The harness refuses existing test containers/volumes and only resets the owned disposable target. These diagnostic results do not imply current native browser acceptance.

## Tests and cleanup

Run the full deterministic suite against the guarded disposable database:

```sh
uv run --locked pytest -q
```

Reset removes only the labeled EIDOS M1 test container and volume:

```sh
uv run --locked --no-sync python tests/environment/db.py reset
```

The runtime includes the current local selected-native browser UI described above; the assets are built from `frontend/src` using the pinned frontend lockfile and served by the same-origin API. Use only the approved synthetic fixture. Keep `.env`, bearer tokens, personal exports, and generated data out of Git. The runtime does not use external models or cloud services. API-only checks do not replace the required headless browser acceptance against the real loopback service.
