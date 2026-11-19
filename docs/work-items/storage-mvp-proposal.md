# PostgreSQL storage MVP proposal

## Goal / non-goals

Map canonical contract v1 entities to a PostgreSQL-centered persistence design and identify authorization, deletion, migration, and replay decisions that need integrator review.

This is a proposal only. It does not select a migration tool, finalize identical-upload deduplication or deletion policy, enable row-level security (RLS), or define production consent policy. It adds no code, SQL, or external database/queue.

## Driver / reviewer

- Driver: Storage
- Reviewer: Integrator

## Owned paths / excluded paths

- Owned: `docs/work-items/storage-mvp-proposal.md`
- Excluded: contracts, source code, migrations, tests, fixtures, and all other work-item files.

## Inputs and outputs (contract versions)

- Input: approved canonical contract v1 in `contracts/schemas/eidos-contracts-v1.schema.json`, its migration note, and Decision 0001.
- Output: the relational mapping and open decision points below. The proposal treats the six schema entities as canonical; it does not add a canonical Conversation, Account, Consent, Job, or FeatureSnapshot entity.

## Proposed relational mapping

| Canonical entity | Candidate table / relational notes |
| --- | --- |
| `SourceImport` | `source_imports`, keyed by UUIDv7 `source_import_id`; store `user_id`, exact-byte `source_content_hash`, consent reference/scope/status, parser metadata, opaque `source_locator`, lifecycle status, timestamps, failure code, and `schema_version`. Do not make the content hash unique until the open identical-upload policy is decided. |
| `Message` | `messages`, keyed by UUIDv7 `message_id`; include `user_id`, `source_import_id`, `conversation_id`, nullable source ID, source-record locator, role/original role, sequence, event time, timestamps, parser version, content digest, provenance, and version. Scope source-ID uniqueness to an import. For fallback identity, consider uniqueness on `(user_id, source_import_id, conversation_id, record_index, parser_version)`. `conversation_id` is a contract identifier, not a separate canonical entity; a grouping table is optional only if query needs justify it. |
| `Message.content_parts` | The contract requires ordered typed content parts with stable `content_part_id`, optional text/reference, and extensible fields. Candidate mapping: `message_content_parts` child rows with `(user_id, message_id, content_part_id, ordinal)` and a JSONB payload for the typed part, or another representation that preserves the exact text and ordering required by evidence offsets. The proposal does not settle JSONB versus typed columns. |
| `ExtractionRun` | `extraction_runs`, keyed by UUIDv7 `extraction_run_id`; include import, user, operation/version fields, status/times/attempt/failure/metrics, schema version, and idempotency-key components. Store ordered `input_message_ids` as child rows with an ordinal so the contract's significant order is explicit and tenant-scoped. The uniqueness constraint for the composite replay tuple and its persistence scope need a decision (see below). |
| `ObservationCandidate` | `observation_candidates`, keyed by UUIDv7 `observation_candidate_id`; reference import and extraction run and store dimension/registry version, claim, epistemic type, confidence, event time, candidate status, creation time, and schema version. Rows are append-only with respect to reprocessing; a new run gets new output rows. |
| `EvidenceSpan` | `evidence_spans`, keyed by UUIDv7 `evidence_span_id`; reference the candidate, message, and content part, and store half-open code-point offsets, `offset_unit`, quote digest, validation status, and version. Persist only references and offsets, not a copied quote, so the exact source remains in the message content part. |
| `UserAnnotation` | `user_annotations`, keyed by UUIDv7 `user_annotation_id`; store user, candidate, revision, action, optional edited claim/interpretation, server-recorded time, superseded annotation reference, and schema version. Use a separate join table such as `user_annotation_evidence_spans` for its explicit `evidence_span_ids`; do not copy or inherit candidate evidence implicitly. Append revisions rather than updating prior user-authored content. |

The JSON Schema's `consent_record_id` is a reference, but no canonical Consent entity is defined in v1. Decide whether the MVP has a consent table owned by the account/security boundary, validates that reference in the service layer, or uses an FK to a separately agreed table. Likewise, jobs are in the architecture but are not a canonical v1 entity; include a jobs table only through a separately agreed worker/storage scope.

## Ownership and repository boundary

- Derive the effective `user_id` from the authenticated server context. Repository entry points should require it explicitly and must not authorize from a row's caller-supplied `user_id` alone.
- Candidate tenant-safe relational pattern: primary or unique keys include `(user_id, id)` and child foreign keys carry `(user_id, parent_id)` to the corresponding parent key. Apply this consistently to import→message/run/candidate, message→content part/evidence, run→candidate, candidate→evidence/annotation, and annotation→evidence links. This makes cross-tenant references fail at the database boundary.
- Every select, update, append, and delete is constrained by the authenticated user. Updates should additionally constrain the target ID and expected lifecycle/revision where applicable. Append-only entities should expose insert/read operations rather than general replacement methods.
- RLS is an optional defense-in-depth layer, not a substitute for repository authorization. Compare application-only user-scoped queries, RLS using a transaction-local tenant setting, and both together. If RLS is selected, decide how pooled connections reset tenant state and how migrations/admin jobs operate before relying on it.

## Idempotency and replay

- Keep source-import deduplication distinct from extraction-run idempotency. Decision 0001 specifies exact-byte SHA-256 for `source_content_hash`, but explicitly leaves identical-upload collapse open; the hash is integrity metadata, not by itself a unique key.
- Contract v1's extraction replay tuple includes import ID, operation, ordered input message IDs, parser version, extractor name/version, and schema version. Changed versions or inputs produce a distinct run; an equal tuple maps to the same result within the agreed persistence scope. The database design must make concurrent attempts race-safe and retain enough tuple data to detect a digest collision if a compact derived key is used.
- Decide whether replay uniqueness is global per user/import, limited to an operation lifecycle, or scoped another way; define whether the run row itself is the idempotency record and how retries increment `attempt` without overwriting prior terminal output. Keep failed-attempt behavior consistent with job orchestration.
- Message source IDs are unique only within their source import per contract. Do not infer a global uniqueness constraint or deduplicate candidates by claim text in storage.

## Deletion propagation options

Canonical status includes `deletion_pending` and `deleted` for SourceImport, but the contract migration note leaves retention, revocation handling, and deletion-completion criteria open.

- **Synchronous relational cascade:** User deletion and source-import deletion cascade to tenant-owned descendants, including messages/content parts, extraction runs/inputs, candidates, evidence, annotations, and annotation-evidence links. This gives simple atomic cleanup for relational rows, but can create long transactions and cannot itself confirm removal of private object-store bytes referenced by `source_locator`.
- **Coordinated deletion workflow:** Mark source import `deletion_pending`, have the security/worker boundary remove relational and any private-store descendants, then mark `deleted` after defined checks. This supports retries and completion tracking but needs an agreed coordinator, idempotent steps, and a durable deletion status/audit representation. Keep raw text and provider payloads out of that audit.
- **Retention/tombstone policy:** Decide whether deleted imports leave a minimal tombstone (and which non-sensitive fields survive), or whether all identifying rows are physically removed. Define how consent revocation triggers the workflow and what “complete” means before selecting cascade/soft-delete behavior.

For candidate relation options, use FK cascade for pure descendants only if physical deletion is approved; use explicit workflow ownership where external/private storage or completion checks exist. Do not cascade an annotation into model output or overwrite it: preserve the separate authored lineage until the approved deletion policy removes it.

## Migration and RLS choices for review

| Concern | Options | Decision needed |
| --- | --- | --- |
| Migration files | Numbered SQL migrations with a small runner; or a PostgreSQL-aware migration framework already accepted by the team. Keep schema changes reviewable and forward-only unless a rollback is demonstrably safe. | Select tool, location, and version table/locking convention before creating migration files. |
| Tenant enforcement | Server-side repository predicates plus composite tenant foreign keys; PostgreSQL RLS with transaction-local `user_id`; or both. | Decide threat model, connection-pool behavior, admin/worker bypass policy, and integration evidence required. |
| Physical deletion | FK cascade for relational descendants; coordinated deletion state machine for cross-resource cleanup; or a defined combination. | Agree retention, revocation, tombstone, completion, retry, and audit rules with security/project owner. |
| Identical imports | Allow separate imports with same exact-byte hash; or collapse/reuse an existing import within an agreed user/source scope. | Product/policy decision; do not add uniqueness on `source_content_hash` before approval. |
| Extraction replay key | Persist and uniquely constrain the full normalized tuple; or store a derived key plus tuple for collision verification. | Define scope and canonical serialization/hash if a derived key is chosen, plus retry/attempt semantics. |
| Consent reference | FK to an agreed consent store; or service-validated opaque ID until that table's owner/schema is agreed. | Identify the contract/table owner and production authorization rules. |

## Failure states

- Reject or return not-found for cross-user reads and writes without disclosing whether another user's ID exists.
- Treat tenant composite-FK violations as authorization/integrity failures; do not retry them as transient storage faults.
- Treat duplicate idempotency tuple submission as a replay lookup/result, with concurrent insert conflicts resolved atomically; never silently replace an existing run or output.
- Keep unsupported deletion state, missing consent reference, invalid foreign key, and DB availability failures explicit. Do not log source text, claims, interpretations, consent payloads, or provider payloads.

## Acceptance evidence

- Integrator review confirms the mapping covers each canonical v1 entity and preserves source→run→candidate→evidence→annotation lineage.
- Integrator chooses or explicitly defers each item in the migration/RLS/deletion/deduplication/replay/consent table.
- No migration, code, or contract change is part of this proposal task.

## Privacy and security boundary

Only synthetic contract content is used as reference. Raw message text, claims, annotation interpretations, consent details, and external payloads are sensitive. Tenant ownership is required on every repository operation; IDs remain behind authorized backend boundaries. A content digest is integrity metadata, not anonymization. Production consent scopes, retention periods, permitted sources/purposes, and deletion completion need separate owner/privacy decisions.

## Dependencies / integration order

Canonical contract v1 and Decision 0001 are approved inputs. The integrator should resolve migration location/tool and ownership/deletion/replay choices before storage implementation or migration authoring. Jobs and any consent/account schema require their owning module's agreement.

## Handoff notes

This document proposes relational mappings and decision options only. It deliberately leaves migration tooling, RLS, identical-import deduplication, deletion semantics, replay uniqueness scope, and consent persistence unresolved for integrator review.
