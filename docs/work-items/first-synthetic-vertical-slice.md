# First synthetic vertical slice

## Goal / non-goals

Parse the approved synthetic conversation fixture, create one deterministic observation candidate, validate its evidence, append a separate synthetic review event, and check replay behavior. This task does not implement production ingestion, persistent storage, an API, a queue, or a model provider.

## Driver / reviewer

- Driver: Integration Lead (current Codex session)
- Reviewer: Project owner

## Owned paths

- `src/eidos/ingestion/`
- `src/eidos/observations/`
- `src/eidos/worker/`
- `scripts/`
- `tests/unit/`
- `pyproject.toml`
- `evals/fixtures/vertical-slice-synthetic-v1.json`

## Contract input/output

- Input: synthetic fixture format v1 in `evals/fixtures/vertical-slice-synthetic-v1.json`.
- Output: `SourceImport`, `Message`, `ExtractionRun`, `ObservationCandidate`, `EvidenceSpan`, and `UserAnnotation` records conforming to canonical contract schema version `1`.
- IDs and digest placeholders are fixture supplied; this implementation does not standardize production ID allocation or digest canonicalization.

## Failure states

Invalid fixture structure returns stable non-sensitive format codes. Invalid evidence is marked `invalid` and its candidate is quarantined. Reusing one synthetic idempotency key with different fixture input returns `IDEMPOTENCY_KEY_REUSED_WITH_DIFFERENT_INPUT`.

## Acceptance evidence

- All generated records validate against the v1 JSON Schema.
- Both messages and their roles/order are preserved.
- Only user-authored text can validate as direct evidence, with Unicode code-point half-open offsets into exact text.
- The user annotation remains separate and append-only.
- Same fixture replay returns the same result; a new extractor version creates a separate run and candidate.
- Unit suite passes with synthetic data only.

## Privacy and security boundary

All content is fabricated. No production personal record, credential, network provider, or persistent store is used.

## Dependencies / integration order

Contract v1 is approved. Parser -> fixture extractor/evidence validator -> worker composition -> golden contract validation.
