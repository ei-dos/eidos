# Canonical contracts

Contracts are shared interfaces and require joint review before dependent parallel work begins. Each schema change gets a version and migration note. Preserve stable IDs, `user_id`, `source_id`, `schema_version`, status, and provenance as applicable.

## Initial lineage

`source_import -> conversation/message -> extraction_run -> observation_candidate -> evidence_span -> user_annotation -> feature_snapshot`

Core entities: SourceImport, Message, ExtractionRun, ObservationCandidate, EvidenceSpan, UserAnnotation, FeatureSnapshot. Keep event time, observed time, recorded time, and valid time distinct. Represent uncertainty and precision explicitly.

Evidence spans reference the original message and exact offsets; validate that the span matches. User-authored messages may be direct evidence. Assistant, tool, system, and developer content must not be attributed to the user. Keep annotations separate from model output. Re-imports and re-runs must be idempotent and versioned, never destructive overwrites.

The canonical schema is [`schemas/eidos-contracts-v1.schema.json`](schemas/eidos-contracts-v1.schema.json). See the [v1 migration note](migrations/1.md) and [dimension registry v1](schemas/dimension-registry-v1.json). Contract fixtures use synthetic content only.

The project owner approved the contract decisions in [Decision 0001](../docs/decisions/0001-contract-v1-decisions.md). Same-tenant identical-upload handling is decided: reuse the existing import; a different tenant receives a separate import. Production consent scopes, permitted source/purpose lists, retention periods, revocation handling, and deletion completion criteria remain open policy decisions.

Contract v1 uses UUIDv7 internal IDs, import-scoped source-record fallback locators, typed event time, dimension registry references, consent references/scopes/status, explicit annotation evidence links, and versioned digest/idempotency rules. User annotations remain append-only and evidence offsets are Unicode code-point half-open ranges over exact preserved text.
