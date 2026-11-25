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

Migration 006 accepts an import, idempotency intent, its single `ingest_import` job, outcome summary row, and content-free outbox event in one transaction. Storage computes SHA-256 over versioned metadata-only canonical JSON (`m3-import-request-v1`): route, source type/hash, consent receipt/version, sorted unique consent scopes, optional source locator, and the fixed ordered semantic `ingest_import` job spec. It uses sorted keys, compact separators, UTF-8, and `allow_nan=False`; tenant is namespaced by the idempotency key, while generated IDs, lifecycle fields, clocks, and internal parser/job versions are excluded. A tenant/route/key replay with the same digest returns the same import/job IDs; a different digest conflicts; a new key creates a new import even when the source hash matches. Accepted imports start in `processing` and require an upstream-verified consent receipt reference. `get_import_status` returns only the import state, per-job accepted/rejected/unsupported/quarantined totals, job-state counts, and allowlisted safe error categories. It never returns source text or locators. Expiry/deletion fencing is checked while holding the import row lock, and fenced imports return before outcome/job aggregates are queried. Job conversation IDs are bounded opaque text to match canonical conversation identifiers.

Migration 007 stores quarantine metadata only: conversation ID, source record index, parser version, original role, allowlisted reason, unsupported type, and count. It contains no source payload, quote, hash, or filename field. `fanout_import_job` atomically turns a live leased import job into idempotent per-conversation jobs and outbox events. `validate_job_dispatch` rechecks the live job lease, active import, retention deadline, and verified consent immediately before dispatch. `commit_conversation_job` atomically persists canonical messages, source-time sidecars, quarantine metadata, outcome counters, and job completion. It marks the import `completed` or `completed_with_errors` after the final conversation job. The worker and adapter remain synthetic-fixture-only; these APIs do not implement production authentication, provider dispatch, or durable uploaded-archive retrieval.

Migration 010 adds `attribution_status`, `attribution_reason`, and `label_verification` to evidence spans; existing rows default to uncertain and unverified. During `commit_conversation_job`, storage reloads the canonical message and source import, revalidates each span's message/content-part linkage and offsets, and persists only the recomputed validation and attribution fields. Standalone evidence writes use the same fail-closed validation. Direct evidence is disabled by a database constraint until a trusted attribution verifier exists, so current synthetic candidates remain held and are not displayable; read projections also suppress candidates whose persisted spans are not all valid, direct, and verified.

Deletion requests seed a five-step manifest (`postgres_rows`, `live_index_cache`, `object_versions`, `provider_copies`, `backups`) and cancel queued work. A database guard rejects `deleted` until all five steps have a verified state, result code, and evidence reference. This module provides metadata interfaces only: provider and backup steps remain pending until a caller supplies evidence; no external purge is executed or inferred. All new tables use forced tenant RLS in addition to repository tenant predicates and composite foreign keys.
