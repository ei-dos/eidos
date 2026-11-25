# Storage MVP acceptance checklist

## Goal / non-goals

Implement and review the first persistent PostgreSQL storage slice for canonical EIDOS contract v1. Demonstrate durable ownership, replay, job-state, consent-reference, and deletion behavior using synthetic records.

The owner-approved retention period is exactly one UTC calendar year from each import's immutable `accepted_at`, as recorded in [Decision 0002](../decisions/0002-import-intent-retention.md). The approved deletion completion rule requires evidence that every in-scope storage, search, dispatch, replica, backup, and restore path has been purged before an import is marked deleted; see [Decision 0003](../decisions/0003-current-data-scope-and-acceptance-gates.md). This checklist does not select production consent purposes or source eligibility. These policy decisions do not prove deployed expiry enforcement, purge execution, or restore-rehearsal results. Any legal-hold behavior requires separate owner/privacy review. Do not add production data or external model transfer as part of this slice.

## Driver / reviewer

- Driver: Storage Engineer
- Reviewer: Integration Lead and Data Engineer

## Owned paths / excluded paths

- Owned: `src/eidos/storage/`, storage migrations, and assigned storage integration tests.
- Excluded unless separately assigned: canonical schemas under `contracts/`, parser/extractor code, production API authorization policy, consent policy values, and provider integrations.
- Propose any contract or security-boundary changes to the integration lead for review before implementation.

## Inputs and outputs (contract versions)

- Input: canonical contract v1 entities and synthetic v1 fixture records only.
- Persist `SourceImport`, `Message`, `ExtractionRun`, `ObservationCandidate`, `EvidenceSpan`, and `UserAnnotation` with their v1 IDs, `user_id`, statuses, provenance, digest, and version semantics.
- Store consent references as references to separately owned consent records; do not treat `consent_version` by itself as authorization.
- Preserve source records and annotations as append-only where required by v1. Reprocessing creates a distinct run and does not overwrite prior outputs.

## Acceptance evidence

- [ ] **Canonical persistence:** Each supported entity round-trips through storage without changing its v1 meaning; stored/read records validate against the canonical v1 schema. Schema or migration changes have an approved version and migration note.
- [ ] **Retry and job state:** Exercise the agreed lifecycle `queued -> running -> succeeded | retryable_failed | terminal_failed | cancelled`, including lease expiry/reclaim, bounded retry behavior, cancellation checks, and attempts that do not duplicate completed side effects. Assert the selected retry schedule and limits from configuration or an approved decision; do not invent a product-wide quality threshold.
- [ ] **Tenant isolation:** Create synthetic tenants A and B. For every repository read, update, delete, list, and relationship lookup, prove that A cannot observe or mutate B's records, including by supplying B's entity IDs under A's authenticated context. Cover consent, imports, messages, runs, candidates, evidence, annotations, and jobs. Verify database constraints and any selected row-level security as defense in depth.
- [ ] **Import-request idempotency:** Under [Decision 0002](../decisions/0002-import-intent-retention.md), only a retry with the same tenant, `Idempotency-Key`, and canonical request reuses an import. A new upload intent creates a distinct import even when its bytes match an earlier upload; another tenant always has an independent import. Test replay, changed-request conflict, and new-intent behavior separately from extraction-run idempotency.
- [ ] **Replay uniqueness:** Enforce uniqueness for the approved run idempotency key: import, operation, ordered input message IDs, parser version, extractor name/version, and schema version. Test concurrent duplicate submissions, exact replay returning the existing result, changed input under a reused key failing safely, and a changed processing version creating a new run while preserving prior outputs. Keep import deduplication separate.
- [ ] **Deletion propagation:** With synthetic lineage spanning raw import/object reference, messages, runs, candidates, evidence, annotations, indexes/caches, replicas, backups, and restore paths, verify the approved deletion scope propagates to every descendant. Repeat requests to prove idempotency; simulate a partial failure/retry; keep the import in `deletion_pending` until each configured target has a verified purge receipt and restore rehearsal proves deleted data cannot reappear. Enforce the approved one-year retention deadline. Any legal-hold behavior requires separate approval and must not silently bypass the deletion fence.
- [ ] **Consent reference ownership:** Reject a missing, revoked, expired, or unverified consent reference for processing according to the approved contract and policy. Prove the consent record belongs to the same `user_id` as the import, the required named scope is present, and cross-tenant consent IDs cannot authorize an import. Verify revocation blocks new processing and initiates the approved deletion workflow. A consent version string alone must not authorize processing.
- [ ] **Failure privacy:** Expected storage/job failures expose stable non-sensitive codes and safe metadata; captured logs contain no source text, credentials, or provider payload. Do not put personal values into exception messages or database diagnostics surfaced to callers.
- [ ] **Synthetic reproducibility:** Provide deterministic setup/teardown or isolated disposable database fixtures, synthetic-only data, documented commands, migration checks, and test results. Report each checklist item as pass, fail, blocked, or not covered with evidence; do not collapse results into an unapproved score.

## Failure states

- Distinguish validation/authorization failures from retryable infrastructure failures and terminal failures using the agreed job contract.
- A failed transaction must not leave a partially visible lineage state or duplicate durable side effects. If deletion spans independently committed systems, persist progress and retry safely.
- Never silently skip an invalid record, ownership mismatch, failed deletion descendant, or consent mismatch.

## Privacy and security boundary

- Use synthetic fixtures only. Fixture consent is illustrative and is not production authorization.
- Enforce authenticated `user_id` on every storage operation, and verify owner equality across foreign-key relationships, including consent references.
- Keep raw source content out of logs and test failure output. Digests and internal IDs are integrity metadata, not anonymization; restrict access accordingly.

## Dependencies / integration order

1. Confirm canonical contract v1 and any required reviewed migration changes.
2. Obtain owner-approved decisions for identical-upload handling and production deletion/retention/consent policy before claiming those production behaviors.
3. Implement tenant-scoped repositories and constraints, then job/replay behavior, then deletion propagation.
4. Run storage integration tests against a disposable PostgreSQL instance and rerun the v1 contract, golden fixture, and quality harness checks.

## Handoff notes

Report owned paths, migration identifiers, test commands/results, each checklist status, unresolved policy decisions, and any remaining tenant/privacy risks. Do not merge shared contract or security-boundary changes without the integration review.
