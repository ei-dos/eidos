# M1 local environment

The Python runtime has been checked on CPython 3.14.7. `pyproject.toml` constrains the supported minor line to Python 3.14; `uv.lock` pins the resolved packages and artifacts. The lock was generated with uv 0.13.13. The M1 stack uses FastAPI, Pydantic, SQLAlchemy/Alembic, Psycopg 3 and pytest. The database was run using Docker 29.8.2 and Compose 5.6.0. Node was observed at 24.21.0, but the repository has no `package.json`, frontend, or Node dependency in M1; Node is therefore not part of this runtime and no Node lock/version pin is introduced.

## Clean install and checks

From the repository root, using Python 3.14.7 and uv 0.13.13:

```sh
uv sync --locked --python 3.14.7 --no-install-project
uv run --locked --no-sync pytest tests/environment
```

`--no-install-project` is needed while the source package is being created by the other M1 tasks. It installs the exact locked runtime and development dependencies into the project-local `.venv`.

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

The guard accepts only Compose project `eidos_m1`, database `eidos_m1_test`, non-superuser app role `eidos_m1_app`, port `55439`, and a loopback `EIDOS_DATABASE_URL` matching those values. It rejects any other host, database, role, port, or Compose project before invoking Compose. Docker operations require a local Docker context, clear external Compose/Docker target overrides, and inspect the exact volume before use. A pre-existing volume is reusable/removable only when both the EIDOS owner/project/volume labels and matching Compose project/volume labels are present; unlabeled or foreign volumes are refused before `up` or `reset`. The bootstrap administrator is available only inside the container; the app role owns the disposable database but is not a superuser. The PostgreSQL image is pinned to `postgres:18.7-bookworm` and its multi-architecture manifest digest `sha256:e742a2668255221388004f3a42b6150a2103f5054ab3a4a93ae9e4f01e551c35`. `stop` retains the disposable named volume; `reset` removes only the project-scoped EIDOS M1 volume and containers.

`migrate` runs Alembic with the validated loopback URL in both `EIDOS_DATABASE_URL` and `DATABASE_URL`. It becomes runnable after EIDOS-4 supplies `migrations/alembic.ini`; until then no migration result is claimed.

The values in `.env.example` are local placeholders, not credentials. Keep `.env` untracked and never use personal data or a personal database in this environment.
