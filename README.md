# EIDOS

Evidence-grounded exploration of language traces and their changes over time. The v0.1 runtime carries validated source bytes through PostgreSQL storage, HLM/PDM projection, Moonphase snapshots, and an authenticated read-only API. It preserves source identity, message/content-part lineage, exact evidence spans, and source-time provenance.

## Verified local runtime

- CPython 3.14.7 with the supported 3.14 minor line
- uv 0.13.13 and the committed `uv.lock`
- Docker 29.8.2 with Compose 5.6.0
- PostgreSQL 18.7 using the image and digest pinned in `compose.yaml`
- FastAPI with the pinned Uvicorn ASGI server
- Node 24.21.0 was observed on the development host; M1 has no Node package or frontend, so Node is not part of the runtime

## Clean local run

Use a local Docker context. The database helper accepts only the loopback `eidos_m1_test` database, the non-superuser `eidos_m1_app` role, and the project-owned `eidos_m1_pgdata` volume. It checks ownership labels before using or removing the volume. Do not point it at a personal database.

Install CPython 3.14.7, uv 0.13.13, Docker 29.8.2, and Compose 5.6.0 before running these commands. The project has no Node dependency.

From the repository root:

```sh
uv sync --locked --python 3.14.7
cp .env.example .env
uv run --locked --no-sync python tests/environment/db.py up
uv run --locked --no-sync python tests/environment/db.py migrate
uv run --locked --no-sync python tests/environment/db.py verify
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

Both endpoints are read-only and set `Cache-Control: no-store`. Missing, cross-tenant, and stale snapshot aliases return the same not-found response. A valid slot with no active observation returns `unobserved` without text. The M5 API does not provide browser/UI acceptance.

## Tests and cleanup

Run the full deterministic suite against the guarded disposable database:

```sh
uv run --locked pytest -q
```

Reset removes only the labeled EIDOS M1 test container and volume:

```sh
uv run --locked --no-sync python tests/environment/db.py reset
```

Use only the approved synthetic fixture. Keep `.env`, bearer tokens, personal exports, and generated data out of Git. The v0.1 runtime does not include a UI, external models, or cloud services. Browser and AI semantic evaluations are not claimed by the API milestone.
