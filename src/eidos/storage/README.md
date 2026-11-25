# PostgreSQL storage

The storage package applies versioned SQL migrations and provides repositories for canonical contract v1 records. All public repository methods require an authenticated `user_id`; the repositories do not authenticate users themselves. The v1 consent fields are stored as supplied, but this package does not make production authorization decisions.

Apply migrations to a disposable PostgreSQL database:

```sh
python -m eidos.storage.migrations --database-url "$DATABASE_URL"
```

The runner also reads `DATABASE_URL` when `--database-url` is omitted. It serializes concurrent migration attempts with a PostgreSQL advisory lock and records checksums; changing an already applied migration is an error. Add a new numbered SQL file for subsequent schema changes.

Run unit and PostgreSQL integration tests:

```sh
python -m pytest tests/storage
```

Integration tests apply migrations and require a disposable database named by `DATABASE_URL`. They skip when that variable is unset and remove their own synthetic tenant rows after each test. No test creates or manages a persistent PostgreSQL service.

Import intents are idempotent by authenticated tenant, route, and SHA-256 digest of the idempotency key. Reusing a key with a different canonical payload conflicts. Separate keys create separate imports even when source content hashes match. The source hash remains integrity metadata, not anonymization.

Migration 003 records database acceptance time and a generated UTC one-year retention deadline, persists deletion requests, and fences imports in `deletion_pending` from repository reads and derived writes. The retention deadline itself also fences reads and child writes immediately, even before a retention worker marks the import pending. Retention and consent revocation methods only begin deletion; physical purge and purge evidence remain outside this storage module. Consent IDs are references supplied by the consent owner; this migration does not define a consent-record schema. Tenant ownership remains enforced by explicit `user_id` predicates and composite foreign keys. RLS and an external job table are not enabled.
