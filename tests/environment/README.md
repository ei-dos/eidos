# M1 local environment

The Python runtime has been checked on CPython 3.14.7. `pyproject.toml` constrains the supported minor line to Python 3.14; `uv.lock` pins the resolved packages and artifacts. The lock was generated with uv 0.13.13. The test stack uses FastAPI, Pydantic, SQLAlchemy/Alembic, Psycopg 3, pgvector 0.8.7 and pytest. The default product profile remains PostgreSQL-only (no Airflow); its pinned local image is `pgvector/pgvector:0.8.7-pg18-bookworm@sha256:38681dc6eaf55308e2a4c6de392d131652dcfac70e1263e35cd9b5ea3fe39782`. The guarded bootstrap creates the `vector` extension in the disposable test database. The database was run using Docker 29.8.2 and Compose 5.6.0. Build the React frontend with the pinned `frontend/package-lock.json`.

## Clean install and checks

From the repository root, using Python 3.14.7 and uv 0.13.13:

```sh
uv sync --locked --python 3.14.7 --no-install-project
uv run --locked --no-sync pytest tests/environment
```

`--no-install-project` installs the exact locked runtime and development dependencies into the project-local `.venv`.

## Isolated PostgreSQL lifecycle

Copy `.env.example` to `.env`, then use only the guarded helper:

```sh
cp .env.example .env
uv run --locked --no-sync python tests/environment/db.py up
uv run --locked --no-sync python tests/environment/db.py migrate
uv run --locked --no-sync python tests/environment/db.py verify
uv run --locked --no-sync python tests/environment/db.py stop
uv run --locked --no-sync python tests/environment/db.py reset
```

The guard accepts only Compose project `eidos_m1`, database `eidos_m1_test`, non-superuser app role `eidos_m1_app`, port `55439`, and a loopback `EIDOS_DATABASE_URL` matching those values. It rejects any other host, database, role, port, or Compose project before invoking Compose. Docker operations require a local Docker context, clear external Compose/Docker target overrides, and inspect the exact volume before use. A pre-existing volume is reusable/removable only when both the EIDOS owner/project/volume labels and matching Compose project/volume labels are present; unlabeled or foreign volumes are refused before `up` or `reset`. The bootstrap administrator is available only inside the container; the app role owns the disposable database but is not a superuser. The pgvector PostgreSQL image is pinned to `pgvector/pgvector:0.8.7-pg18-bookworm` and its multi-architecture manifest digest `sha256:38681dc6eaf55308e2a4c6de392d131652dcfac70e1263e35cd9b5ea3fe39782`; the init script creates the extension as the bootstrap administrator. `stop` retains the disposable named volume; `reset` removes only the project-scoped EIDOS M1 volume and containers.

`migrate` runs Alembic with the validated loopback URL in both `EIDOS_DATABASE_URL` and `DATABASE_URL`. It applies the existing immutable migration chain.

The values in `.env.example` are local placeholders, not credentials. Keep `.env` untracked and never use personal data or a personal database in this environment.

## v0.8 local Native pilot

The optional `local-pilot` profile adds one isolated PostgreSQL/pgvector database
on loopback port `55443`, with its own non-superuser application role and labeled
`eidos_v08_synthetic_pgdata` volume. The default `eidos_m1` product profile remains
the default and does not start this service. This synthetic profile must never
reuse the historical owner-local port 55441, account role, container, or volume.
The image uses the same pinned
pgvector PostgreSQL image as the Native runtime.

Before each action, `v08_pilot.py` validates the checked-in metadata-only rights
configuration. It names only the EIDOS-authored synthetic E92 control export and
pins both its source and rights-manifest digests; it contains no source content.
The configuration explicitly denies every actual source path and ID, leaves
actual retention/rights terms unset pending separate M5 owner approval, and
records the synthetic task-volume retention, exact deletion and withdrawal
behavior. A changed or missing rights file blocks startup and processing, while
exact owned-resource reset remains available for cleanup.
Unknown source rights fail before Docker inspection, payload construction, or a
Compose action. `up` refuses any existing v0.8 project container, named volume,
or listener on the dedicated port before starting the database. `reset` verifies
the exact project and volume ownership labels and removes only the verified
container ID, exact volume, and exact network; it never runs broad Compose
volume cleanup. Startup uses `--pull never`; if the pinned image is not
already cached locally, it refuses before Compose runs.

From the repository root, with the locked Python 3.14 environment:

```sh
uv run --locked --no-sync python tests/environment/v08_pilot.py up
uv run --locked --no-sync python tests/environment/v08_pilot.py migrate
uv run --locked --no-sync python tests/environment/v08_pilot.py verify
uv run --locked --no-sync python tests/environment/v08_pilot.py native-smoke
uv run --locked --no-sync python tests/environment/v08_pilot.py reset
```

`native-smoke` constructs the frozen synthetic export in memory only after the
metadata gate, verifies both exact digests, and imports it through the existing
Native `import_native_exports` lifecycle. No personal source path is configured
or read. Reset the task-owned volume when the exercise is complete.
