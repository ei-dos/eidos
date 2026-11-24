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

Within one tenant, an identical source content hash resolves to the existing import; different tenants retain separate imports. This import-level behavior is independent of extraction-run replay. The hash is integrity metadata, not anonymization. The MVP still has no production consent validation, destructive delete API, retention/deletion coordinator, RLS policy, or job table.

## Extraction-run leases

Migration `003_extraction_run_leases.sql` adds internal lease metadata for the existing canonical `ExtractionRun` state machine; it does not introduce a shared Job entity. Claims are scoped to a required `user_id`, use PostgreSQL row locking, and return an opaque fencing token. Renew, complete, and fail operations require the current worker ID and token. Cancellation clears an active lease and prevents stale workers from completing the run.

Callers must supply a `RetryPolicy` (`max_attempts`, `base_delay`, and `max_delay`) and a positive lease duration explicitly. There are no implicit retry or lease bounds. The lease API manages run state only; callers must persist outputs before marking a run successful. Atomic output persistence with run completion and full worker orchestration remain outside this storage primitive.
