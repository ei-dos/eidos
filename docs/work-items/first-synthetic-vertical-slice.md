# Canonical v1 synthetic vertical slice

## Goal / non-goals

Run the approved canonical v1 flow from exact synthetic source bytes through parsing, typed event-time preservation, deterministic candidate extraction, evidence validation, append-only review annotations, and idempotent replay. No production ingestion, persistent storage, API, queue, or model provider is included.

## Driver / reviewer

- Driver: Integration Lead
- Reviewer: Project owner

## Owned paths

- `src/eidos/ingestion/`
- `src/eidos/observations/`
- `src/eidos/worker/`
- `scripts/`
- `tests/`
- `evals/fixtures/`

## Contract input/output

- Input: synthetic v1 fixture manifest and its exact raw JSON source file.
- Output: SourceImport, Message, ExtractionRun, ObservationCandidate, EvidenceSpan, and UserAnnotation records conforming to canonical schema v1.
- Stable IDs are injected only by the synthetic fixture ID plan. Production ID generation is outside this demo.

## Acceptance evidence

- All generated records validate against the canonical v1 JSON Schema and equal the golden records.
- Raw byte and message digests match their documented inputs.
- Missing source message IDs use a source-record locator without fabricating an ID.
- Only user-authored text can validate as direct evidence; every declared span must validate or quarantine its candidate.
- Annotations remain separate and append-only, with no implicit evidence links.
- Identical replay returns the same result; a changed input under a reused key fails.

## Privacy boundary

All content is fabricated. The fixture consent scope is illustrative and is not production authorization. No external provider or persistent store is used.
