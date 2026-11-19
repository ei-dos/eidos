# PostgreSQL storage MVP implementation brief

## Goal / non-goals

Implement the first PostgreSQL persistence slice for canonical contract v1. Provide tenant-scoped repositories and durable source-to-annotation lineage while preserving exact source content needed to validate evidence offsets. This brief defines the engineering work and its acceptance evidence; it is not approval for production personal-data processing.

Non-goals: production consent policy or authorization, identical-upload deduplication, physical deletion/retention policy, enabling RLS, API or worker orchestration, external object storage, production model-provider data, and non-PostgreSQL queue/vector/graph services. Do not add a `jobs`, `consent_records`, or `feature_snapshots` table as part of this slice unless its owning workstream and the integrator approve the dependency.

## Driver / reviewer

- Driver: Storage
- Reviewer: Integrator

## Owned paths / excluded paths

- Storage implementation: `src/eidos/storage/`.
- Migration files: proposed at `src/eidos/storage/migrations/`, subject to integrator confirmation of migration location and runner before implementation.
- Storage-specific tests: proposed at `tests/storage/`; coordinate shared integration-test fixtures with the integrator.
- Excluded: `contracts/`, `src/eidos/ingestion/`, `src/eidos/memory/`, `src/eidos/observations/`, `src/eidos/api/`, `src/eidos/security/`, `src/eidos/worker/`, `evals/`, and other teams' files.

## Inputs and outputs (contract versions)

- Input: approved canonical entities in `contracts/schemas/eidos-contracts-v1.schema.json`, the v1 migration note, Decision 0001, and synthetic fixtures only.
- Inputs to repository operations include the authenticated server-side `user_id`; do not accept row-supplied ownership as authorization.
- Output: migrations and repository interfaces/adapters for `SourceImport`, `Message`, `ExtractionRun`, `ObservationCandidate`, `EvidenceSpan`, and `UserAnnotation`, round-trippable to canonical v1 records. This workstream persists contract meaning; ingestion owns parsing/normalization and stable ID generation, observations owns candidate/evidence validation, and memory owns temporal, deduplication, and conflict semantics.
- Candidate relational mapping: one table per canonical entity, plus ordered `message_content_parts`, `extraction_run_inputs`, and `user_annotation_evidence_spans` child tables. Store typed content-part fields and any extensible source fields without changing exact text or part order. Preserve the ordered extraction input IDs. Store nested contract values such as event time and numeric metrics in a form that round-trips without semantic loss; document the chosen representation in implementation review.
- Use UUIDv7 for internal IDs as specified by v1. Use composite tenant-scoped keys/foreign keys for rows linked across entities. Keep `conversation_id` as a message grouping identifier unless query needs justify a separately reviewed table. Treat `consent_record_id` as a reference only until the consent owner provides an agreed persistence target; do not invent a consent schema.

## Engineering recommendations

These are implementation defaults for integrator review, not product/privacy policy:

1. Prefer reviewable, versioned PostgreSQL SQL migrations. The proposed migration directory is `src/eidos/storage/migrations/`; the integrator must confirm migration runner, version tracking, locking, and deployment convention before the first migration is authored.
2. Use relational columns for IDs, tenant IDs, statuses, versions, timestamps, ordinals, and queryable relationships. Keep ordered input IDs and annotation-evidence links relational. Preserve extensible nested payloads in JSONB only where they can round-trip exactly and do not weaken evidence-offset validation.
3. Add tenant-scoped unique keys and foreign keys so a child row cannot point to a parent owned by another user. Include the authenticated tenant in every repository query and write predicate. Return a non-disclosing not-found result for inaccessible IDs.
4. Keep source imports/messages immutable after acceptance except for contract-defined lifecycle status updates. Reprocessing creates a new extraction run and new outputs. Do not replace earlier run results or user annotations. Assign annotation revisions atomically per candidate and append them.
5. Implement the contract's extraction replay tuple without inventing a digest format: persist import ID, operation, ordered input IDs, parser version, extractor name/version, and schema version. Make replay lookup/creation concurrency-safe only after the integrator confirms the uniqueness scope and duplicate-attempt behavior.
6. Scope initial support and acceptance fixtures to synthetic data. The storage layer persists v1 consent references/status; it does not independently grant consent or authorize production imports.

## Decisions that block or gate implementation

The integrator must resolve the following before the dependent feature is implemented. Until then, the brief does not choose a policy:

| Decision | Why it matters | Safe work before decision |
| --- | --- | --- |
| Migration runner and confirmed path | Needed to make schema creation and upgrades repeatable in the project environment. | Repository interfaces and mapping review may proceed; do not author migration files until confirmed. |
| Extraction replay uniqueness scope and retry semantics | Contract v1 requires equal replay tuples within the persistence scope to map to the same result; concurrent inserts and retry attempts must agree. | Persist/round-trip the tuple in the design. Do not choose a uniqueness constraint, derived hash, or attempt-replacement behavior until the integrator defines scope. |
| Identical-upload deduplication | Decision 0001 leaves whether same-byte uploads collapse open. A unique source hash would silently select policy. | Store the exact-byte digest as integrity metadata. Do not add a uniqueness constraint or collapse imports. |
| Deletion, retention, revocation, and completion criteria | Determines FK delete actions, tombstone behavior, status transitions, and whether private source bytes need coordinated cleanup. | Keep deletion out of repository write APIs except for explicitly agreed lifecycle updates. Do not choose cascades, soft delete, or a completion/audit model. |
| Consent persistence and production authorization | v1 references a consent record, but no canonical consent entity or production scope policy is defined. | Round-trip the reference and status in synthetic records. Do not treat fixture consent as production authorization or create a consent table. |
| RLS policy and runtime tenant context | RLS depends on pool state, trusted transaction-local tenant context, and worker/admin access rules. | Enforce tenant predicates and composite tenant foreign keys in the repository/schema design. Do not enable RLS until connection-pool and privileged-operation behavior is approved. |

If a gated decision is not resolved, implement only the independent repository/schema portions that the integrator explicitly approves; do not infer the missing behavior.

## Failure states

- Cross-tenant foreign-key violations and unauthorized IDs are authorization/integrity failures, not transient retry candidates. Do not reveal another user's row existence.
- A replay conflict must resolve to the agreed existing result or an explicit conflict; never silently overwrite a run or candidate.
- Preserve explicit database and validation failures without logging message text, claims, annotation interpretations, consent payloads, or provider payloads.
- Do not acknowledge deletion completion unless the separately approved deletion workflow and its completion criteria have actually been met.

## Acceptance evidence

### Migration and schema

- A fresh PostgreSQL database can be migrated to the agreed schema, and migration state is recorded using the approved runner/version convention.
- All six canonical v1 entity types and their required fields round-trip through repositories without dropping nullable fields, schema versions, statuses, provenance, exact content-part ordering, event-time detail, or annotation evidence links.
- UUIDv7 internal IDs and contract-scoped source identity rules are validated. Identical-upload collapse is not assumed or tested until its policy is selected.

### Storage behavior and replay

- Re-import behavior follows only the subsequently approved duplicate-upload decision; no unique source hash is introduced by default.
- Reprocessing does not mutate original source/message content, prior run records, previous derived outputs, or user-authored annotation revisions.
- Once replay scope is approved, concurrent equal replay tuples produce the approved single logical result; changed input/version tuples produce distinct runs. Conflict behavior and retryable/terminal failure attempts are explicit.
- Candidate and evidence persistence retains source import, run, message, and content-part linkage. Annotation evidence links remain explicit and do not inherit candidate evidence implicitly.

### Tenant authorization and security

- Every repository read/write path requires the authenticated `user_id` and applies it to the database predicate.
- Composite tenant foreign keys reject attempts to connect rows belonging to different users; tests cover create, read, append, and approved lifecycle-update paths. Destructive delete tests wait for an approved deletion policy.
- RLS remains disabled unless separately approved; if approval later enables it, add tests for transaction-local context, pooled connection reset, and worker/admin access before release.
- Logs and errors contain no raw source text, user claims, interpretations, consent payloads, or provider payloads.

### Deletion and consent gates

- Destructive repository operations and cascade actions remain absent until deletion policy is approved. Tests must not claim deletion propagation/completion before the owning workflow exists.
- Synthetic consent references round-trip, but no test interprets fixture values as production authorization.

## Privacy and security boundary

Use synthetic contract fixtures only. Source text, claims, interpretations, consent details, and provider payloads are sensitive. Keep authorization at the server boundary, enforce tenant scoping in repositories and relational links, and keep internal IDs behind authorized backend interfaces. Digests are integrity metadata, not anonymization. No production import or external provider transfer is in scope.

## Dependencies / integration order

1. Integrator confirms the migration runner/location and resolves (or explicitly scopes out) replay uniqueness behavior.
2. Project owner and security/privacy owner decide consent and deletion policy before production authorization or destructive deletion is implemented.
3. Integrator and security reviewer decide whether RLS is needed and approve connection-pool/worker/admin behavior before enabling it.
4. Storage implements the approved v1 mapping and tenant-scoped repositories; module owners review cross-module repository inputs without changing their files.
5. Add PostgreSQL storage tests and pass the acceptance evidence above for the approved scope.

## Handoff notes

This task brief is ready for implementation after the stated engineering setup decisions are confirmed. It recommends tenant predicates plus composite tenant foreign keys and append-only reprocessing/annotation history. Consent authorization, physical deletion/retention, identical-upload deduplication, and RLS remain owner/security decisions and are intentionally not settled here. No schema, SQL, migration, or runtime behavior is changed by this brief update.
