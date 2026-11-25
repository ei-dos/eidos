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

Migration 003 records database acceptance time and a generated UTC one-year retention deadline, persists deletion requests, and fences imports in `deletion_pending` from repository reads and derived writes. The retention deadline itself also fences reads and child writes immediately, even before a retention worker marks the import pending. Consent IDs are references supplied by the consent owner; this migration does not define a consent-record schema.

Migration 005 adds PostgreSQL-backed conversation jobs and a content-free transactional outbox. Jobs are idempotent per tenant/import/key, use fenced leases, and retry transient failures up to five times after the initial attempt (six attempts total), with bounded exponential backoff and deterministic jitter. Outbox delivery is at-least-once; consumers must use the stable event idempotency key. Job and deletion events contain identifiers and event types only, never source content. Job claims serialize on the source-import row so deletion fences queued and running work; workers must recheck the lease and import status immediately before any external dispatch.

Migration 006 accepts an import, idempotency intent, its single `ingest_import` job, outcome summary row, and content-free outbox event in one transaction. The caller supplies a canonical request digest over the request and ordered job spec. A tenant/route/key replay with the same digest returns the same import/job IDs; a different digest conflicts; a new key creates a new import even when the source hash matches. Accepted imports start in `processing` and require an upstream-verified consent receipt reference. `get_import_status` returns only the import state, per-job accepted/rejected/unsupported/quarantined totals, job-state counts, and allowlisted safe error categories. It never returns source text or locators. Job conversation IDs are bounded opaque text to match canonical conversation identifiers.

Deletion requests seed a five-step manifest (`postgres_rows`, `live_index_cache`, `object_versions`, `provider_copies`, `backups`) and cancel queued work. A database guard rejects `deleted` until all five steps have a verified state, result code, and evidence reference. This module provides metadata interfaces only: provider and backup steps remain pending until a caller supplies evidence; no external purge is executed or inferred. All new tables use forced tenant RLS in addition to repository tenant predicates and composite foreign keys.
