# Decision 0001: First vertical-slice contract

**Status:** Approved for the synthetic vertical slice; see canonical v1 schema  
**Scope:** Synthetic conversation import through a reviewable observation candidate  
**Canonical schema version:** `1`

The user approved this proposal for the synthetic vertical slice. Canonical entity definitions now live in [`../../contracts/schemas/eidos-contracts-v1.schema.json`](../../contracts/schemas/eidos-contracts-v1.schema.json), with migration notes in [`../../contracts/migrations/1.md`](../../contracts/migrations/1.md). This approval does not authorize production data ingestion, an external model provider, or changes to product scope or security policy. The companion fixture is synthetic and illustrative.

## Canonical v1 lineage

```text
SourceImport 1 --- * Message
SourceImport 1 --- * ExtractionRun
ExtractionRun 1 --- * ObservationCandidate
ObservationCandidate 1 --- * EvidenceSpan
EvidenceSpan * --- 1 Message
ObservationCandidate 1 --- * UserAnnotation
```

All entities carry a stable entity ID, `user_id`, `schema_version`, and creation/recording timestamp where applicable. Foreign references must be checked against the same `user_id`; knowledge of an ID alone grants no access. `source_import_id` is retained through every derived record so import-level lineage and deletion can be followed.

## Canonical v1 entity fields

### SourceImport

- `source_import_id`: stable opaque ID.
- `user_id`: owner ID.
- `source_type`: source adapter identifier, not a free-form description of the user's identity.
- `source_content_hash`: digest used for duplicate detection; algorithm/version must be specified.
- `consent_version`: consent record/version applying to this import; the consent model and required scopes remain open.
- `status`: lifecycle `created | validating | processing | completed | completed_with_errors | failed | cancelled | deletion_pending | deleted`.
- `observed_at`, `recorded_at`: system observation and persistence times.
- `source_locator`: opaque private-storage reference or source record locator; never a public URL or raw content.
- `parser_name`, `parser_version`, `schema_version`.
- `failure_code`: stable non-sensitive code when the import fails; user-facing text is separate.

### Message

- `message_id`: stable internal ID.
- `user_id`, `source_import_id`, `conversation_id`.
- `source_message_id`: source-provided ID. This slice rejects records without one until a fallback ID policy is agreed.
- `role`: enum `user | assistant | tool | system | developer | unknown`; preserve `original_role` as source text where needed.
- `sequence`: stable order within the conversation.
- `content_parts`: ordered typed parts; preserve text, attachment references, and tool-call/result boundaries without flattening.
- `event_time`: optional time described by the source record.
- `event_time_precision`: explicit precision/uncertainty; do not infer an exact time from a coarse value.
- `observed_at`, `recorded_at`, `parser_version`, `schema_version`.
- `provenance`: source file/record locator and source offsets or equivalent location, without duplicating the raw import unnecessarily.
- `content_digest`: digest of the preserved message representation for integrity/idempotency.

### ExtractionRun

- `extraction_run_id`: stable ID for one processing attempt/version.
- `user_id`, `source_import_id`, `input_message_ids`.
- `idempotency_key`: stable key scoped to the processing operation and input version.
- `extractor_name`, `extractor_version`, `prompt_version` (nullable for deterministic non-model fixtures), `schema_version`.
- `provider` and `model`: nullable metadata; this contract does not itself enable an external provider.
- `started_at`, `finished_at`.
- `status`: `queued | running | succeeded | retryable_failed | terminal_failed | cancelled`.
- `attempt`, `failure_code`, `metrics`: non-sensitive cost/latency counters only when available.

### ObservationCandidate

- `observation_candidate_id`: stable candidate ID.
- `user_id`, `source_import_id`, `extraction_run_id`.
- `dimension_id`: reference to a versioned dimension registry; registry and initial IDs remain open.
- `claim`: candidate text, kept separate from user interpretation.
- `epistemic_type`: `fact | observation | inference | prediction`.
- `confidence`: optional numeric model estimate with documented calibration; absence is allowed and no universal threshold is implied.
- `event_time_start`, `event_time_end`, `event_time_precision`: optional, uncertain time described by evidence.
- `candidate_status`: machine-processing lifecycle `candidate | evidence_validated | quarantined | invalidated | superseded`. User review decisions live in `UserAnnotation`, not this field.
- `created_at`, `schema_version`.

### EvidenceSpan

- `evidence_span_id`: stable ID.
- `user_id`, `source_import_id`, `observation_candidate_id`, `message_id`.
- `content_part_id`: identifies the text part in a multipart message, if applicable.
- `start_offset`, `end_offset`: half-open range into the referenced exact original user-authored text part, measured in Unicode code points; source text is not normalized before offset validation.
- `quote_digest`: optional digest for validation without copying a second quote into the record.
- `validation_status`: `pending | valid | invalid`.
- `schema_version`.

Only user-authored message text may be direct evidence for claims about the user. Assistant, tool, system, and developer content may be preserved as context but must not be attributed as direct user evidence. A candidate without a verifiable user-authored evidence span must be quarantined or withheld from review.

### UserAnnotation

- `user_annotation_id`: stable append-only event ID.
- `user_id`, `observation_candidate_id`.
- `action`: `accept | edit | hold | reject`.
- `edited_claim`: optional user-authored replacement; does not overwrite the candidate.
- `interpretation`: optional user-authored context; distinct from model-generated text.
- `revision`: atomically increasing per candidate; highest valid revision is the effective review state.
- `recorded_at`, `schema_version`.
- `supersedes_annotation_id`: optional link when a later annotation revises an earlier decision.

Annotations are append-only events. `revision` increases atomically per candidate, and the highest valid revision determines the effective review state; raw model output remains unchanged. Whether edits require a copied evidence span or may retain the original verified span is unresolved.

## V1 lifecycle and integrity rules

1. A source import is scoped to one owner and a consent record/version. Validation failure must produce a stable failure code and must not create processable messages.
2. Message identity is stable across retries/re-imports within the same source scope. Reprocessing creates a new `ExtractionRun`; it never overwrites source messages or prior candidates.
3. `ExtractionRun` records exact input message IDs and parser/extractor/schema versions. Retryable and terminal failures are distinct.
4. Candidate creation is separate from evidence validation and user review. Validate offsets against the preserved source text and role before making a candidate reviewable.
5. Evidence and annotation references must belong to the same owner and import lineage as the candidate.
6. User edits and decisions append `UserAnnotation` records. They never rewrite machine-generated candidate content.
7. Deletion follows `source_import_id` and entity relationships through all derived records; retention, backup, and completion semantics require a separate agreed security contract.

## Synthetic example

The companion file `../../evals/fixtures/vertical-slice-synthetic-v1.json` contains a fabricated two-message conversation. The user message says: “After my morning walk, I felt energized and want to do it again tomorrow.” A deterministic fixture extractor proposes one observation candidate with an evidence span covering the exact user message. An assistant message is included to verify it cannot be used as direct evidence. A separate synthetic `hold` annotation demonstrates that user review is not merged into model output.

Expected evaluation properties (not a requirement to assert a specific dimension ID yet):

- Preserve both messages, their order, role, and conversation boundary.
- Produce at most one candidate from the user message; do not use assistant text as direct evidence.
- Bind the candidate to the source import, extraction run, evidence span, and original user message.
- The evidence span validates against the source content exactly.
- The candidate remains distinct from the later user-authored `hold` annotation.
- Replaying the same import and extractor version creates no duplicate message or candidate; a new extractor version creates a distinct run.

## Remaining open decisions

1. **Dimension registry:** Canonical dimension IDs and versioning remain open. V1 permits `dimension_id: null` until they are agreed.
2. **Stable IDs and idempotency:** Which ID format and digest algorithm/version should be canonical? What is the duplicate scope when a source lacks stable message IDs?
3. **Consent fields:** Which consent reference/scopes must be present before an import can be processed, and what are the allowed initial import states?
4. **Candidate lifecycle:** Are the proposed processing states sufficient, and can a candidate with one invalid span still be reviewed if another span validates?
5. **Review evidence:** Can a user edit a claim while retaining existing evidence, or must the edit add/replace evidence?
6. **Time representation:** Should event time use normalized timestamp bounds plus precision, or a structured uncertain-time object? Which precision values are needed for the MVP?

## Work split and implementation status

The contract and evidence policy for the synthetic vertical slice are approved. Dependent implementation may start using the v1 schema. Do not extend this work to production imports, external providers, or unresolved consent/time/identity semantics without a separate decision.

| Task | Driver | Reviewer | Owned paths | Contract input/output | Status / completion conditions |
| --- | --- | --- | --- | --- | --- |
| Contract/schema v1 | Integration Lead | User / Project Owner | `contracts/schemas/`, `contracts/migrations/`, this decision record | Approved entity definitions and state enums | Complete: versioned schema, migration note, unresolved items listed |
| Synthetic import/parser slice | Integration Lead | User / Project Owner | `src/eidos/ingestion/` | `SourceImport` and `Message` v1 | Complete: roles/order/content parts preserved; malformed input has stable non-sensitive codes |
| Candidate/evidence validator | Integration Lead | User / Project Owner | `src/eidos/observations/` | `ExtractionRun`, candidate, and span v1 | Complete: only exact user-authored spans validate; Unicode code-point half-open offsets |
| Fixture worker composition and review event | Integration Lead | User / Project Owner | `src/eidos/worker/` | Approved synthetic fixture and v1 records | Complete for in-memory fixture path; no persistent job store or runtime API |
| Golden evaluation | Integration Lead | User / Project Owner | `evals/`, `tests/unit/` | Approved synthetic fixture and output schema | Complete: schema, lineage, role policy, offsets, review separation, and replay covered by unit tests |
| Persistent storage and production worker/API | Database Engineer + Lead | Reliability Engineer + User | `src/eidos/storage/`, `src/eidos/api/`, `src/eidos/worker/` | V1 entities plus separately approved consent/ID decisions | Not started: persistence, authorization, database-backed jobs, and separate API/worker entry points |

Implementation language, database migrations, and API shape remain governed by later task briefs and do not need to be selected to review these entity boundaries.
