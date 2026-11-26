# Parallel work and ownership

This is a development collaboration layout. It does not describe a runtime multi-agent system. Start with one integrator and a small number of well-bounded tasks; increase parallelism only after contracts and module boundaries are stable.

## Lead responsibilities

The Lead coordinates design and priority, owns shared interfaces and integration, and reviews cross-cutting changes. Every task has one driver and one reviewer. Data contracts, evidence policy, MVP scope, privacy boundaries, and major design changes are agreed jointly before implementation.

## Workstream ownership

| Workstream | Primary responsibility | Code and artifact boundary |
| --- | --- | --- |
| Data Engineer (A: Data Platform & Reliability) | Import formats, parsing, canonical normalization, provenance, idempotency, replay, quality checks | `src/eidos/ingestion/`, parser contract fixtures under `tests/contract/` |
| Database Engineer (A) | PostgreSQL schema, migrations, repository adapters, row ownership and deletion propagation | `src/eidos/storage/`, migration files (when selected) |
| Memory Engineer (B: Human Model & Product) | Event/valid time, versions, deduplication, conflicts, temporal queries | `src/eidos/memory/` |
| AI Engineer (B) | Observation candidates, evidence linking, extraction adapters, retrieval and user-facing interpretation boundaries | `src/eidos/observations/`, `src/eidos/retrieval/` |
| Synthetic ULM fixture | Version-pinned synthetic concepts and deterministic alias mapping; no user-owned records | `src/eidos/ulm/`, synthetic registry fixtures under `evals/fixtures/` |
| Reliability Engineer (A) | Evaluation harness, quality metrics, operational signals, regression criteria and failure-state review | `src/eidos/quality/`, `evals/`, shared tests by agreement |
| Lead / API integrator | API and worker composition, interface integration, security review, decisions and release readiness | `src/eidos/api/`, `src/eidos/worker/`, `src/eidos/security/`, `docs/` |

The broader Team Model groups contributors into A (Data Platform & Reliability) and B (Human Model & Product). The specialist rows above are task-sized ownership areas within those two groups, not a requirement to run six agents at once. For a two-person effort, combine specialists under A/B and assign a reviewer across the boundary.

## Safe parallel task brief

Every task brief under `docs/work-items/` should record:

1. Goal and explicit non-goals.
2. Driver and reviewer.
3. Owned files/modules and files that must not be changed.
4. Input and output contract versions, including failure states.
5. Acceptance evidence: contract checks, tests, or evaluation threshold.
6. Privacy/security implications and data classification.
7. Dependencies and integration order.

Independent work uses separate Git branches or worktrees. Do not let two workers edit shared contract files or the same module concurrently. The contract owner proposes a versioned change; affected workstreams review it before dependent implementation starts. Keep commits small and report touched paths, assumptions, checks run, and unresolved risks when handing off.

## Integration gate

Before merging, the Lead checks canonical contract compatibility, provenance lineage, evidence role policy, idempotency/replay, tenant authorization, deletion propagation, regression evaluation, and secret/raw-data exposure. Major architecture or product-scope changes require project-owner agreement.

## Suggested dependency order

1. Agree on synthetic fixtures, evidence policy, and canonical contract.
2. Build import/parser vertical slice and golden expected observations in parallel against that contract.
3. Add storage and job-state behavior; implement candidate extraction behind a validated adapter.
4. Connect review states (accept, edit, hold, reject), then retrieval and derived snapshots.
5. Evaluate together; expand dimensions or infrastructure only when evidence supports it.
