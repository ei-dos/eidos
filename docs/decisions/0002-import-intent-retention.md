# Decision 0002: Import intent idempotency and retention

**Status:** Current owner instruction, recorded 2026-11-24  
**Scope:** Clarifies how identical source bytes behave across retries and new uploads.

## Decision

- A retry reuses an existing import only when the same tenant, the same `Idempotency-Key`, and the same canonical import request are supplied.
- Reusing a key with a different canonical request is a conflict.
- A new upload intent creates a new `SourceImport`, even when its exact source byte hash matches an earlier import. MVP storage does not deduplicate objects across imports.
- `source_content_hash` remains integrity metadata and is not an import identity or authorization signal.
- Each accepted import has an immutable `accepted_at`. Its `retention_due_at` is exactly one UTC calendar year later; a later upload does not alter an earlier deadline.

The import request fingerprint includes source type, exact-byte source hash, consent record/version/scopes/status, parser name/version, and schema version. Generated import IDs, source locator, observed/recorded timestamps, and processing status are not request identity fields.

## Compatibility and migration

This narrows the older identical-upload wording in [Decision 0001](0001-contract-v1-decisions.md): reuse applies to an idempotent retry of one import request, not to a new upload intent. Existing migration files remain immutable. Migration `004_import_intent_and_retention.sql` removes the hash uniqueness constraint and introduces import request idempotency and retention metadata. It refuses to infer acceptance times for existing rows; a nonempty database requires an explicit reviewed backfill before migration.

No object store, retention worker, read fence, or purge workflow is implied by these metadata changes.
