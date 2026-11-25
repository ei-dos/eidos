# Canonical v1 synthetic vertical slice

## Goal / non-goals

The original slice runs the approved canonical v1 flow from exact synthetic source bytes through parsing, typed event-time preservation, deterministic candidate extraction, evidence validation, append-only review annotations, and idempotent replay in memory. The current M1 restart adds a separate PostgreSQL-backed driver; neither path is production ingestion, an authenticated API, or an operational queue.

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

## Restart checkpoint — M1

The synthetic in-memory path is implemented. `scripts/run_synthetic_postgres_slice.py` is the M1 PostgreSQL driver: it persists the synthetic import and messages, claims the extraction run, atomically persists candidates/evidence/annotations with run completion, then reads the stored records into the Moonphase draft projection. It requires a disposable PostgreSQL database through `DATABASE_URL` plus explicit worker, lease, and retry-delay configuration. Do not point it at personal or production data.

The storage operation for derived outputs and run completion is one tenant-scoped transaction, so a stale lease or insert failure rolls back the output bundle. The configured retry maximum is six total attempts (initial attempt plus at most five retries).

The driver was run twice against a temporary local PostgreSQL database after applying migrations 001–004; both runs matched the synthetic golden fixture. The focused storage integration case for rollback on a stale lease and successful atomic completion also passed. The temporary database was discarded, and the workspace has no persistent `DATABASE_URL`. M1 remains in progress pending Engineering Lead review and Product Owner approval. Canonical v1 has no source-message timestamp; the current timeline is explicitly based on candidate event time. The current OpenAI export scope remains metadata-only and requires a separately approved field manifest before any format claim; no actual export content is to be opened.
