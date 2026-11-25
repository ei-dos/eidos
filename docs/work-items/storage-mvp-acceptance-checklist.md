# Storage MVP acceptance checklist

## Goal / non-goals

Implement and review the first persistent PostgreSQL storage slice for canonical EIDOS contract v1. Demonstrate durable ownership, replay, job-state, consent-reference, and deletion behavior using synthetic records.

This checklist does not select production consent purposes, source eligibility, retention duration, or deletion completion policy. The project owner and appropriate privacy/legal reviewers must approve those values before production use. Do not add production data or external model transfer as part of this slice.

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
- [x] **Import request idempotency and new upload intent:** [Decision 0002](../decisions/0002-import-intent-retention.md) clarifies that only a matching tenant, Idempotency-Key, and canonical request reuse an import. A new upload intent creates a separate import despite an identical hash; PostgreSQL integration cases cover both behaviors.
- [ ] **Replay uniqueness:** Enforce uniqueness for the approved run idempotency key: import, operation, ordered input message IDs, parser version, extractor name/version, and schema version. Test concurrent duplicate submissions, exact replay returning the existing result, changed input under a reused key failing safely, and a changed processing version creating a new run while preserving prior outputs. Keep import deduplication separate.
- [x] **Deletion propagation — PostgreSQL contract only:** Synthetic PostgreSQL regression `TenantDataDeletionTests.test_tenant_deletion_fence_is_idempotent_fail_closed_and_purges_only_after_proofs` verifies the tenant fence, content lineage (imports, messages, runs, candidates, evidence, annotations), job/outbox behavior, idempotent pending request, refusal to complete before external-store proofs, and purge only after required proofs. Related tests cover failed-proof retry, mixed terminal/pending imports, and migration backfill. Evidence: PR #30 exact HEAD `a9b5bd894bd98f98bb08ba08e6f6397b06b2e543`; disposable PostgreSQL 17 database `eidos_m3_pr30_verify32`, `PYTHONPATH=src python3 -m unittest tests.storage.test_postgres_storage -q` — 45 passed; `py_compile` and `git diff --check` passed in the recorded PR verification. PR remains open/unmerged. This marks only the synthetic PostgreSQL contract as covered. **External provider/relay/cache/object-version/backup purge, restore rehearsal, and production operation are not covered** by these fixtures and remain pending. Do not claim the full deletion-propagation acceptance item or production policy complete until those external paths have independently reviewed evidence. Keep retention and legal-hold behavior pending separate policy approval.
- [ ] **Consent reference ownership:** Reject a missing, revoked, expired, or unverified consent reference for processing according to the approved contract and policy. Prove the consent record belongs to the same `user_id` as the import, the required named scope is present, and cross-tenant consent IDs cannot authorize an import. Verify revocation blocks new processing and initiates the approved deletion workflow. A consent version string alone must not authorize processing.
- [ ] **Failure privacy:** Expected storage/job failures expose stable non-sensitive codes and safe metadata; captured logs contain no source text, credentials, or provider payload. Do not put personal values into exception messages or database diagnostics surfaced to callers.
- [ ] **Synthetic reproducibility:** Provide deterministic setup/teardown or isolated disposable database fixtures, synthetic-only data, documented commands, migration checks, and test results. Report each checklist item as pass, fail, blocked, or not covered with evidence; do not collapse results into an unapproved score.

## Implementation checkpoint (2026-11-24)

Commit `3acb969` adds a storage-only `ExtractionRun` lease/retry table and repository methods. Lease duration and retry bounds are caller-supplied; canonical contracts are unchanged. Python syntax compilation and diff checks passed, but the PostgreSQL integration suite has not been run. The retry/job-state acceptance item remains unchecked until lease expiry, reclaim, fencing, configured retry limits, cancellation, and tenant isolation are exercised against a disposable PostgreSQL database. Output persistence is not atomic with marking a run successful, so callers must persist outputs first.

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
2. Obtain owner-approved decisions for production deletion/retention/consent policy before claiming those production behaviors.
3. Implement tenant-scoped repositories and constraints, then job/replay behavior, then deletion propagation.
4. Run storage integration tests against a disposable PostgreSQL instance and rerun the v1 contract, golden fixture, and quality harness checks.

## Handoff notes

Report owned paths, migration identifiers, test commands/results, each checklist status, unresolved policy decisions, and any remaining tenant/privacy risks. Do not merge shared contract or security-boundary changes without the integration review.
