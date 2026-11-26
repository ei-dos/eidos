# v0.2 Multi-Import Moonphase Integration Contract

## Goal and boundary

Implement the v0.2 synthetic-only path for multiple distinct imports contributing to one user's current Moonphase, with per-import inclusion selection, recomputation, and visible evidence lineage. No personal exports, production deployment, hosted AI, or change to retention/deletion policy is in scope. This document records the integration contract; it does not claim that implementation or acceptance is complete.

## Canonical behavior

- Every distinct upload intent creates its own `source_import_id`, even when its bytes match another import. Only an identical `Idempotency-Key` and request payload replay resolves to the existing import. A replay adds no observations or selection contribution.
- An import becomes eligible for default inclusion only after terminal `completed` or `completed_with_errors` with validated, committed evidence. Failed, cancelled, or zero-eligible-evidence imports do not enter the selection.
- Completion adds an eligible import to the latest selection exactly once. It must preserve concurrent user exclusions and must not reset previously selected imports.
- Selection is a view scope, not deletion, consent revocation, or retention-clock mutation. Excluded imports remain retained under their own `accepted_at + 1 year` clock and can be re-included only while active, unexpired, and undeleted.
- A current snapshot is derived only from its recorded tenant, selected import IDs, selection/snapshot versions, and included evidence IDs. Exclusion fences reads immediately; an old snapshot must not be returned as current while recomputation is pending or failed.
- Expiry or tenant-wide deletion fences affected evidence before recomputation. Purged evidence cannot reappear in a later snapshot. Import-specific permanent deletion UI/API is out of scope.
- All fixtures and browser/API demonstrations are synthetic. Never put raw content in logs, metrics, or dead letters.

## API contract to integrate

- `GET /v1/imports`: authenticated tenant scope; opaque cursor; safe fields only (`source_import_id`, `accepted_at`, `retention_due_at`, terminal/current status, counts, safe error categories, included state, selection version). No filename, content, or hash.
- `PUT /v1/moon/import-selection`: authenticated tenant derived from principal; complete selected ID set (empty set allowed), `expected_selection_version`, and `Idempotency-Key`; atomic replacement; active/unexpired/undeleted same-tenant IDs only. Exclusion immediately fences reads. Same key/body replays the original result; same key/different body and stale version return 409. Unchanged set is a no-op.
- Selection updates return `202 updating` when a new snapshot is needed. `GET /v1/moon` returns the current selection/snapshot versions and `updating`, `completed`, or `failed`; only a completed snapshot matching the latest selection may be presented as current.
- `POST /v1/moon/answer` searches only the current completed selected snapshot and returns exact evidence or a stable abstention. Updating/stale snapshots and expired, deleted, or unselected evidence never produce a claim.
- Import terminal completion and automatic inclusion must update the selection version once and enqueue an idempotent aggregation run atomically with the committed evidence.

## Work ownership and integration boundaries

| Owner | Exclusive paths | Deliverable | Dependency |
| --- | --- | --- | --- |
| slave03 — ingestion | `src/eidos/ingestion/v02_fixtures.py`, `evals/fixtures/v02-multi-import/` | Two distinct synthetic import intents plus replay/terminal-state fixture inputs; no storage/API edits | This contract |
| slave04 — storage | `src/eidos/storage/migrations/017_*.sql`, `src/eidos/storage/repositories.py`, one new focused `tests/storage/` module | Tenant-scoped selection/snapshot persistence, expected-version/idempotency behavior, terminal auto-inclusion transaction/outbox | This contract; fixture IDs can be supplied by CTO |
| slave07 — domain/data | `src/eidos/memory/multi_import.py`, one new focused `tests/unit/` module | Deterministic aggregation over selected eligible imports with per-import evidence and time lineage | This contract |
| slave08 — AI/evidence | `src/eidos/retrieval/multi_import.py`, one new focused `tests/unit/` module | Retrieval constrained to selected import IDs; exact evidence lineage preserved; empty/unknown-time abstention supported | Domain and fixture interfaces in this contract |
| slave06 — UI | `prototypes/m5/index.html`, `prototypes/m5/app.js`, `prototypes/m5/styles.css` | Import list, include/exclude selection, updating/empty/failed states, evidence refreshed after recompute | API routes in this contract; mock only through injectable API boundary |
| CTO integrator | `src/eidos/api/`, `src/eidos/demo/local_backend.py`, `src/eidos/worker/`, `docs/runbooks/`, integration tests | Compose the agreed API, synthetic browser journey, expiry/deletion fence and replay acceptance; review/integrate all slices | All owner deliverables |

Do not edit another owner's exclusive paths. Shared contract, migrations, repositories, API, worker, and integration tests are CTO/storage-owned as listed. Any incompatible interface assumption must be raised before coding beyond an isolated adapter.

## Minimum acceptance evidence

1. Import A then distinct import B: one cumulative snapshot includes both evidence lineages; same-hash new intent remains distinct.
2. Exclude A: current reads immediately stop exposing A; completed recomputation contains B only. Re-include A increments selection version and yields exactly one `{A,B}` snapshot.
3. Exact acceptance replay adds no import, selection version, observation, or aggregation run; idempotency-key payload mismatch and stale selection version conflict.
4. A's independent expiry fences and removes A evidence before rebuilding B-only current state. Tenant-wide deletion fences all source reads/jobs and purges all selected contributions.
5. UI shows safe import metadata only, current/updating/empty/error state, and exact evidence/source/time uncertainty for the current snapshot.
6. Focused checks cover the changed repository, aggregation, retrieval, API, and browser path. No full-suite run by default.

## Status

Implementation not started at contract creation. This synthetic contract is not evidence of production authorization, actual export compatibility, external rights, or purge/restore acceptance.
