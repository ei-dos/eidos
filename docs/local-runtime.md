# EIDOS local runtime runbook

Evidence-grounded exploration of language traces and their changes over time. The runtime carries validated source bytes through PostgreSQL storage, HLM/PDM projection, Moonphase snapshots, and an authenticated read-only API. It preserves source identity, message/content-part lineage, exact evidence spans, and source-time provenance.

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
signal only. The current selected-native application service authorizes the source and its exact evidence before HLM interpretation, uses the approved PDM meaning catalog and persists the resulting Moonphase snapshot through a single repository. Unsupported or ambiguous evidence does not create a membership. The synthetic harness authorizes only its pinned fixture; the separate owner-local pilot requires explicit private source rights and a dedicated tenant.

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

Use the current native demo described below or the native import CLI. All conversation fixtures use the native export format. The normalized evidence schema is internal to the native parser.

## Authenticated read-only API

The API resolves bearer tokens to tenant IDs from the required `EIDOS_API_PRINCIPALS_JSON` process environment variable. The value is a JSON object mapping high-entropy tokens to tenant IDs. The service fails closed when it is missing or invalid. Keep tokens in a local secret store or process environment; do not commit them or pass them as command-line arguments. `.env.example` leaves this setting empty.

Run locally against the guarded PostgreSQL database after setting `EIDOS_API_PRINCIPALS_JSON` in the server process environment:

```sh
uv run --locked uvicorn eidos.api.app:app --host 127.0.0.1 --port 8000 --no-access-log
```

- `GET /v1/snapshots/{stored_snapshot_id}?request_id=…&item_order=0` returns active snapshot versions, counts, and cell summaries without source text.
- `GET /v1/snapshots/{stored_snapshot_id}/cells/{slot_id}/evidence?request_id=…&item_order=0` explicitly requests exact evidence spans. Evidence is returned only when tenant, active snapshot alias, cell membership, and stored source/PDM lineage agree.

Both endpoints are read-only and set `Cache-Control: no-store`. Missing, cross-tenant, and stale snapshot aliases return the same not-found response. A valid slot with no active observation returns `unobserved` without text. API-only checks do not provide browser acceptance.

## Synthetic browser harness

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

The harness serves its isolated synthetic UI at `http://127.0.0.1:8000/ui/`. It is a development fixture, not the ordinary-user pilot login. The CLI can project its authorized selection through `--action project-native` using the same configured local embedding and rights manifest. Explicit source and version checks remain mandatory.

## Owner-local pilot (v0.8)

The approved pilot uses a separate loopback-bound PostgreSQL database and volume, authenticated pilot account, and private source-rights grant. Never reuse or reset it through `tests/environment/db.py`; keep the synthetic and personal database targets distinct. Keep the database URL and API principals in private configuration, not Git, process arguments or logs. `EIDOS_OWNER_LOCAL_RIGHTS_PATH`, `EIDOS_OWNER_LOCAL_RIGHTS_SHA256` and `EIDOS_OWNER_PILOT_TENANT_ID` must be configured together. Set the pinned local embedding snapshot only when analysis is needed; loading an existing authorized current Moonphase must not re-run analysis.

Before serving a candidate, verify the intended database and volume, current Alembic revision and immutable migration checksums, backup integrity, and the pinned frontend build. Apply new forward migrations only to the explicit authorized database after a verified recovery point; never use a synthetic reset or downgrade on personal data. M7 deletion fences require revision `0018_m7_deletion_ledger` with forced row-level security and three write-fence triggers. The API must connect as the dedicated non-superuser, non-BYPASSRLS application role, not the migration administrator. When migrations run under a separate administrator, grant the app role only SELECT and INSERT on the deletion ledger for its existing operations; verify forced RLS and tenant visibility with aggregate counts. Check existing saved result counts before and after schema-only maintenance; do not delete or re-embed real records to test it.

Configure `EIDOS_DELETION_LEDGER_PATH` to a durable, owner-only file outside
all restorable database volumes. Provision it once at initial setup only after
verifying there have been no prior deletions. Missing or corrupt state must be
recovered, never silently reset to an empty ledger. A deletion preview or
confirmation fails closed if that storage is unavailable. A backup checksum
alone does not authorize restoration: verify the signed manifest, exact source
membership, and the current external deletion fence against an isolated scratch
database before exposing any restored data.

Run the single same-origin API/React service with the existing private configuration and a loopback host:

```sh
uv run --locked uvicorn eidos.api.app:app --host 127.0.0.1 --port 8000 --no-access-log
```

Use the operator CLI only with an explicitly authorized local operator account. The password is prompted; proxies are disabled for the loopback CLI.

```sh
uv run --locked python -m eidos.operator_cli --base-url http://127.0.0.1:8000 whoami
uv run --locked python -m eidos.operator_cli --base-url http://127.0.0.1:8000 list-jobs --target-user USER_ID
```

The ordinary-user interface signs in and loads the saved current Moonphase, Reflection, and the Account Records/Settings modal. An authorized operator may issue accounts and inspect/recover jobs through the supported CLI commands; the Admin web interface is removed. Public deployment, direct public ports, and external handling of personal data are outside this local scope.


## Regression fixtures

Current Native exports and approved synthetic source files cover storage, request lifecycle, replay, lineage, stale-handle and deletion assertions. Earlier custom payload fixtures and their dedicated tests were removed. Current end-to-end acceptance uses `tests/api/test_project_api.py` (native import, selected projection, readback, replay, context abstention and deletion). No separate historical smoke program, fixture import action or request-ID projection remains in the product runtime.

## Tests and cleanup

Run dependency-appropriate test groups against disposable synthetic targets only. The
v0.8 synthetic profile uses port 55443 and the `eidos_v08_synthetic_pgdata` volume,
with a distinct project, database, and roles. The historical owner-local pilot
may use port 55441 and `eidos_v08_local_pgdata`; do not run synthetic tools or
reset commands from historical checkouts against that profile.

The deterministic core suite and synthetic integration suites have separate
database profiles. See [environment setup](../tests/environment/README.md)
for their guards. Analytics requires its [separate pinned environment](../tests/analytics/README.md)
and must not be installed into the owner application runtime merely to run tests.
Do not invoke an unqualified full pytest suite on a live owner database.

```sh
uv run --locked pytest -q tests/hlm tests/ingestion tests/pdm tests/moonphase tests/application
cd frontend && npm test
```

Reset removes only the labeled EIDOS M1 test container and volume:

```sh
uv run --locked --no-sync python tests/environment/db.py reset
```

Build the assets from `frontend/src` using the pinned frontend lockfile. Run regressions only with explicitly validated disposable synthetic fixtures. Keep `.env`, bearer tokens, personal exports, and generated data out of Git. The runtime does not use external models or cloud services. API-only checks do not replace the required headless browser acceptance against the real loopback service.
