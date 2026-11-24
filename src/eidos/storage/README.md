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

Import-request replay and retention semantics are described in [Decision 0002](../../../docs/decisions/0002-import-intent-retention.md). The same tenant, idempotency key, and canonical request return one import; reusing the key with changed request data conflicts. A new upload intent creates a distinct import even when its source hash matches another import. Migration 004 stores immutable `accepted_at` and generated `retention_due_at = accepted_at + INTERVAL '1 year'`. The hash is integrity metadata, not anonymization or identity. The repository still has no production consent validation, destructive delete API, retention worker, purge coordinator, or production job orchestration.

Migration 004 enables and forces RLS for tenant tables. Repository transactions set `eidos.tenant_id` locally; child rows and source imports become unreadable/unwritable to normal tenant roles after `deletion_pending`, `deleted`, or retention expiry. Deletion uses a transaction-local `eidos.operation=deletion_fence` transition path, constrained by a database trigger to a one-way status change; the context disappears at transaction end. RLS is not production authorization unless the authenticated API sets the tenant context and its database role is neither superuser, table owner with bypass, nor `BYPASSRLS`. A dedicated `eidos_maintenance` role is reserved in policy for purge/retention access but is not provisioned. No purge or retention worker exists.

## Extraction-run leases

Migration `003_extraction_run_leases.sql` adds internal lease metadata for the existing canonical `ExtractionRun` state machine; it does not introduce a shared Job entity. Claims are scoped to a required `user_id`, use PostgreSQL row locking, and return an opaque fencing token. Renew, complete, and fail operations require the current worker ID and token. Cancellation clears an active lease and prevents stale workers from completing the run.

Callers must supply a `RetryPolicy` (`max_attempts`, `base_delay`, and `max_delay`) and a positive lease duration explicitly. `max_attempts` includes the initial attempt and is capped at six, allowing at most five retries. Transient retries use full jitter under the capped exponential delay.

`persist_extraction_result` stores one run's candidates, evidence spans, and user annotations and marks the run successful in the same transaction. It also transitions that run's source import from `processing` to `completed` in that transaction. Migration 005 adds a transaction-local `eidos.operation=import_completion` exception to the source-import update trigger only for the unchanged-row `processing` → `completed` transition. Migration 004's deletion transition remains restricted to `deletion_pending`; other source-import updates remain rejected. This keeps a failed or stale-lease completion from leaving partial outputs or a falsely completed import.
