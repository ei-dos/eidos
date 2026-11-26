# M6 grounded evidence search

## Goal / non-goals

Provide a deterministic, repository-backed answer path over exactly one synthetic source import. Do not use an AI provider, search across imports, infer unsupported claims, or process personal exports.

## Driver / reviewer

Driver: CTO. Reviewer: CTO.

## Owned paths / excluded paths

Owned: src/eidos/retrieval/, tests/unit/test_synthetic_answers.py, and this work item.
Excluded: PostgreSQL schema, import/consent/deletion policies, external model providers, and the M9 portfolio/Neo4j work.

## Inputs and outputs

Input is an authenticated tenant ID, one source import ID, a lexical question, and optional dimension, source-message, and event-time filters. The output is either one claim with an exact source span and observation ID, or an abstention with a stable reason.

## Failure states

Abstain for unsupported queries, missing/invalid direct evidence, conflicting matching claims, and a time request whose source-message timestamp is unknown. Do not substitute text-derived event time or import processing time for source-message time. Invalid filter syntax is rejected with a stable validation error.

## Acceptance evidence

- Every answer is tied to one M4 candidate, one user-authored message, and a validated exact evidence span.
- Search is constrained to one source import; dimension, source-message, and time filters are applied.
- Unsupported, conflicting, and unknown-time requests do not return a claim.
- Each call reads the repository afresh and has no answer cache, so repeated/reset journeys cannot reuse a stale result.

## Privacy and security boundary

Use only approved synthetic fixtures. The repository supplies tenant-scoped, active, non-expired records. No raw content is emitted to logs or sent to a hosted provider.

## Dependencies / integration order

Depends on the canonical candidate exploration repository and the M4 evidence validation contract. This is a local application adapter, not an authenticated HTTP endpoint or pilot authorization.

## Demonstration examples

Supported: What do I enjoy? returns the stored claim with the exact user span.

Unsupported: What do I dislike? abstains when no matching evidence exists.

Unknown time: When did I enjoy morning walks? abstains when the source-message timestamp is unknown; text-derived event time and import processing time are never substituted.

Conflicting: two matching but different claims abstain rather than choosing one.
