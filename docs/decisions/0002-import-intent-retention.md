# Decision 0002: Import intent idempotency and retention

**Status:** Current owner instruction, recorded 2026-11-24  
**Scope:** Clarifies how identical source bytes behave across retries and new uploads.

## Decision

- A retry reuses an existing import only when the same tenant, the same `Idempotency-Key`, and the same canonical import request are supplied.
- Reusing a key with a different canonical request is a conflict.
- A new upload intent creates a new `SourceImport`, even when its exact source byte hash matches an earlier import. MVP storage does not deduplicate objects across imports.
- `source_content_hash` remains integrity metadata and is not an import identity or authorization signal.
- Each accepted import has an immutable `accepted_at`. Its `retention_due_at` is exactly one UTC calendar year later; a later upload does not alter an earlier deadline.

The HTTP acceptance boundary fingerprints the canonical request before storage-generated IDs and timestamps are added. The low-level `create_source_import` fixture helper fingerprints its supplied canonical record and route; callers must replay that same record. `accept_import_and_enqueue_jobs` accepts the validated request digest and atomically persists the receipt, import, jobs, and outbox. Neither path uses file hash as import identity.

## Compatibility and migration

This narrows the older identical-upload wording in [Decision 0001](0001-contract-v1-decisions.md): reuse applies to an idempotent retry of one import request, not to a new upload intent.

The original M3 SQL `001`–`013` remains byte-for-byte unchanged. `003_import_lifecycle.sql` owns request idempotency and retention. The overlapping older intent/deletion implementation is removed; additive migrations `014`–`016` retain extraction leases, core tenant RLS, and a correction for unchanged terminal statuses. The runner rejects duplicate versions, unknown/non-prefix histories, and changed checksums before applying new SQL. Populated pre-003 databases require reviewed acceptance-time evidence/backfill; the runner does not infer it. Supported populated upgrade evidence covers the original M3 chain through 013, not arbitrary historical databases.

See [integration repair evidence](../work-items/m3-integration-repair.md) for focused checks and boundaries. These local synthetic checks do not establish production consent, provider purge, or backup/restore acceptance.
