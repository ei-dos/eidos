# Decision 0001: Canonical contract v1 decisions

**Status:** Approved by project owner  
**Canonical contract:** v1  
**Approval:** The project owner approved all recommendations in this record.

The approved schema and migration are in `contracts/schemas/eidos-contracts-v1.schema.json` and `contracts/migrations/1.md`. The approved contract defines the synthetic demonstration. It does not authorize production data processing or external model transfer.

## 1. Dimension registry and candidate granularity

The [Notion Human Data Model](https://app.notion.com/p/41d3269b1acd814b94a8f06bde05c8bc) defines twelve product dimensions, but does not assign stable machine IDs.

| Stable ID | Dimension label |
| --- | --- |
| `interest_topics` | Interest topics |
| `inquiry_depth` | Inquiry depth |
| `preferences` | Preferences |
| `aesthetics_expression` | Aesthetics and expression |
| `core_values` | Core values |
| `decision_criteria` | Decision criteria |
| `goals_aspirations` | Goals and aspirations |
| `motivation_drivers` | Motivation and desire |
| `thinking_style` | Thinking style |
| `emotional_responses` | Emotional responses |
| `behavior_patterns` | Behavior patterns |
| `relationship_style` | Relationship style |

**Decision:** These are stable IDs in dimension registry v1. Keep `dimension_id` nullable while a candidate is unclassified. Assign at most one dimension to each candidate; split a statement that asserts separate kinds of things. Identity, role, life events, and circumstances remain context data, outside this twelve-dimension registry. The registry definition is in `contracts/schemas/dimension-registry-v1.json`.

**Compatibility note:** The synthetic golden fixture demonstrates separate candidates for `emotional_responses` and `goals_aspirations`.

## 2. Entity IDs, source IDs, and replay keys

Source formats may not provide a message ID, so the contract uses an import-scoped source-record locator as fallback.

**Decision:**

- Generate immutable internal entity IDs at ingestion and persist them once. Use UUIDv7 as the approved encoding.
- Preserve source-provided IDs separately and scope their uniqueness to their source import.
- For a source without message IDs, use a source locator composed from source import, conversation, and source record position. Mark the locator as parser-versioned; do not fabricate a source ID.
- Make reprocessing idempotent on the import, ordered input message IDs, operation, and parser/extractor/schema versions. A changed version creates a new run; it does not overwrite old output.
- Keep import deduplication separate from run idempotency.

**Subsequent project-owner decision:** For identical source bytes within the same tenant, return the existing import. The same bytes under a different tenant create a separate import. This does not update the existing import's consent metadata or authorize processing; production consent validation remains a separate gate.

UUIDv7 is specified in [RFC 9562, Section 5.7](https://www.rfc-editor.org/rfc/rfc9562#section-5.7) and includes a timestamp-derived ordered field. Keep IDs behind authorized backend boundaries; do not expose them in public URLs or logs where their creation-time ordering is unnecessary.

**Schema impact:** The contract requires UUIDv7 for internal IDs, allows `source_message_id` to be null, and includes an import-scoped `source_record_locator`. The synthetic fixture uses fixed UUIDv7 examples; production generation must use a trusted UUIDv7 implementation.

## 3. Digest semantics

The contract specifies both digest inputs and algorithms.

**Decision:** Prefix digests with their algorithm and version. Compute `source_content_hash` as SHA-256 over exact imported source bytes (`sha256:raw-v1:<hex>`). Compute `content_digest` as SHA-256 over the [JSON Canonicalization Scheme (RFC 8785)](https://www.rfc-editor.org/rfc/rfc8785) representation of original role, sequence, and typed source content parts, excluding generated EIDOS IDs (`sha256:jcs-rfc8785-message-v1:<hex>`). Preserve Unicode as supplied; do not normalize, translate, or flatten source text. Treat digests as sensitive integrity metadata, not as anonymization.

**Schema impact:** The contract specifies both formats. The golden fixture uses computed digests; placeholder digests are no longer accepted as canonical records.

## 4. Consent and import eligibility

A consent version alone does not establish that a particular import is authorized; imports also need a consent record, purpose scope, and verifiable status.

**Decision:** Require a server-verifiable `consent_record_id`, `consent_status`, and named `consent_scope_ids` before a production import can enter `processing`. Gate external model transfer on a separate explicit scope. A revoked or missing consent record blocks new processing and starts the agreed deletion workflow for derived data.

**Owner decision required:** Define allowed purposes, source types, external-provider scope, retention period, revocation behavior, and deletion completion criteria with the project owner and appropriate privacy/legal reviewers. No production implementation should infer these values from the synthetic fixture.

**Schema impact:** The contract includes a consent record reference, scopes, and status. Do not treat `consent_version` by itself as authorization.

## 5. Multiple evidence spans and user edits

Each candidate may have multiple evidence spans. An annotation edit must have explicit evidence links if evidence is claimed for the edited wording.

**Decision:** Require every declared evidence span for a candidate to validate before setting `candidate_status` to `evidence_validated`; otherwise quarantine the candidate for correction. Keep a user-edited claim as user-authored content. Existing model evidence must not be presented as evidence for the edited wording unless the user explicitly attaches or confirms evidence for that wording.

**Schema impact:** The contract defines `evidence_span_ids` on `UserAnnotation`. The field contains only evidence explicitly attached or confirmed for the annotation; candidate evidence is not inherited automatically. An `edit` action requires a non-empty `edited_claim`.

## 6. Uncertain event time

Event times preserve their source precision and expression, with typed bounds and explicit semantics for uncertain dates.

**Decision:** The contract uses a typed `event_time` value. It supports `instant`, `interval`, `date`, `period`, and `unknown` kinds, keeps source precision/expression, uses start-inclusive/end-exclusive interval bounds, and never invents precise timestamps.

**Still open:** The contract represents event time. The persisted model's valid-time semantics and any additional product precision levels require a separate decision. The synthetic fixture's timestamp and relative-time examples do not define those policies.

## 7. Failure codes and localized messages

**Decision:** Persist stable, non-sensitive uppercase English `failure_code` values. Keep user-facing messages outside canonical records and resolve them through localization at the API/UI boundary. Never include raw personal text, credentials, or provider payloads in a failure code or diagnostic log.

The complete error-code registry should be versioned with the API contract.

## 8. M1 input and duplicate-upload scope

**Historical project-scope decision:** The synthetic M1 demonstration targeted user-provided conversation exports. For actual OpenAI exports, this is superseded by [Decision 0003](0003-current-data-scope-and-acceptance-gates.md): metadata-only structure/timestamp validation is allowed; conversation text processing is not.

**Implementation note (superseded for user exports):** The legacy parser is synthetic-fixture-only. Per [Decision 0003](0003-current-data-scope-and-acceptance-gates.md), user-provided OpenAI exports may receive metadata-only structure and timestamp-field validation. Do not inspect, analyze, upload, or persist conversation text. The metadata-only audit path and actual field evidence remain incomplete.

Identical-upload handling is documented in Section 2. These decisions define product scope for the synthetic implementation; they do not establish production consent purposes, source eligibility beyond this MVP boundary, or retention policy.

## Current policy source

The current owner-approved defaults and acceptance gates are recorded in [Decision 0003](0003-current-data-scope-and-acceptance-gates.md) and the current Notion ADRs. They supersede conflicting earlier defaults in this historical record. Implementation and operational evidence remain required before personal-data processing. The fixture uses only `synthetic_fixture_processing` and makes no production policy claim.
