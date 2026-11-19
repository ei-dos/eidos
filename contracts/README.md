# Canonical contracts

Contracts are shared interfaces and require joint review before dependent parallel work begins. Each schema change gets a version and migration note. Preserve stable IDs, `user_id`, `source_id`, `schema_version`, status, and provenance as applicable.

## Initial lineage

`source_import -> conversation/message -> extraction_run -> observation_candidate -> evidence_span -> user_annotation -> feature_snapshot`

Core entities: SourceImport, Message, ExtractionRun, ObservationCandidate, EvidenceSpan, UserAnnotation, FeatureSnapshot. Keep event time, observed time, recorded time, and valid time distinct. Represent uncertainty and precision explicitly.

Evidence spans reference the original message and exact offsets; validate that the span matches. User-authored messages may be direct evidence. Assistant, tool, system, and developer content must not be attributed to the user. Keep annotations separate from model output. Re-imports and re-runs must be idempotent and versioned, never destructive overwrites.

Versioned schema files belong in `schemas/`. The first approved synthetic-slice entity shapes are in [`schemas/eidos-contracts-v1.schema.json`](schemas/eidos-contracts-v1.schema.json); its migration note is in [`migrations/1.md`](migrations/1.md). Schema version is the string `"1"` for this initial contract. Contract fixtures belong in `../evals/fixtures/` or `../tests/contract/`; use synthetic content only.

The initial v1 entity definitions are `SourceImport`, `Message`, `ExtractionRun`, `ObservationCandidate`, `EvidenceSpan`, and `UserAnnotation`. Approved decisions include Unicode code-point half-open evidence offsets into the exact preserved text part, nullable `dimension_id` pending a registry, append-only user annotations ordered by atomic per-candidate revision, and deterministic synthetic extraction only. The migration note lists details that remain deliberately open.
