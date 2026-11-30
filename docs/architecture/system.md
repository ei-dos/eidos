# System architecture

## Scope and evidence labels

This page separates the intended architecture from what the local repository currently demonstrates. The evidence snapshot is local `main` at `0429fb573f8d45ece4b12d5ae89e2e7264e6cd49`. “Implemented” below means code and focused tests exist for the stated synthetic/local scope; it does not mean a milestone, service, or release is accepted.

- **Implemented, bounded:** a cited code path and test exercise the described behavior within the stated scope.
- **Target:** architecture direction; no current implementation claim.
- **NOT VERIFIED:** the repository does not establish the claimed behavior or operational result.
- **PLANNED:** requires a later implementation or approval gate.

## Product and data boundaries

EIDOS is designed around a person’s own source records, observations, evidence, annotations, and evolving views. PostgreSQL tenant ownership and row-level security are implemented storage boundaries; they are not proof of an authenticated hosted service or permission to process personal exports. The [full-content export adapter](../../src/eidos/ingestion/chatgpt_export.py) is synthetic-fixture-only, as enforced by [its guard test](../../tests/quality/test_chatgpt_export_eval.py) `test_full_content_parser_requires_explicit_synthetic_fixture_mode`. The owner-approved data policy limits user-provided OpenAI exports to metadata-only structure and timestamp checks, and that production metadata audit is not yet implemented. See [Decision 0003](../decisions/0003-current-data-scope-and-acceptance-gates.md) and the [repository scope statement](../../README.md).

“Tenant” in the current schema means an isolated data owner. Organization administration, enterprise identity federation, enterprise connectors, hosted service operations, and cross-tenant administration are **PLANNED/NOT VERIFIED**. Enterprise deployment does not broaden consent, source rights, or the personal-data boundary.

## Current implementation evidence

| Area | What main implements | Evidence and limit |
|---|---|---|
| Canonical records and clocks | Contract v1 defines source/import, message, observation, and evidence entities. `event_time`, `observed_at`, and `recorded_at` remain distinct; source-message time is handled separately. | [Contract schema](../../contracts/schemas/eidos-contracts-v1.schema.json); [contract test](../../tests/contract/test_contract_v1.py) `test_schema_and_all_golden_entities_validate`. Provider timestamp mapping and actual export compatibility are **NOT VERIFIED**. |
| Import and workers | A framework-neutral import application and synthetic ZIP adapter/worker perform bounded synthetic import work; PostgreSQL jobs and outbox support leases, retries, and fenced commits. | [Import application](../../src/eidos/api/imports.py) `ImportApplication.post_import`; [synthetic worker](../../src/eidos/ingestion/synthetic_import_coordinator.py) `SyntheticImportWorker`; [storage tests](../../tests/storage/test_postgres_storage.py) `test_jobs_outbox_retry_fencing_and_atomic_idempotency`; [integration test](../../tests/integration/test_v02_m1_m7_to_moonphase.py) `test_real_ingestion_to_cumulative_moonphase`. The application method is not a mounted authenticated HTTP route; provider-backed or production worker dispatch is **NOT VERIFIED**. |
| PostgreSQL storage | Migrations and `CanonicalStorage` implement canonical records, tenant-scoped repositories, forced RLS, import lifecycle fences, jobs/outbox, and synthetic index bindings. | [Migration runner](../../src/eidos/storage/migrations.py) `apply_migrations`; [repository](../../src/eidos/storage/repositories.py) `CanonicalStorage`; migrations `001`–`019`; [RLS test](../../tests/storage/test_postgres_storage.py) `test_rls_is_enabled_and_forced_for_all_tenant_tables`. This is repository evidence, not production provisioning or identity-provider evidence. |
| Observation and evidence | Deterministic synthetic extraction creates candidate observations. Evidence validation checks user-message attribution, exact source offsets, and quote/context boundaries. | [Synthetic observation builder](../../src/eidos/observations/synthetic_m4.py) `build_synthetic_pdm_observation`; [attribution](../../src/eidos/observations/attribution.py); [evidence validator](../../src/eidos/observations/evidence.py); [M4 test](../../tests/unit/test_m4_synthetic_path.py) `test_synthetic_journey_preserves_evidence_time_and_separate_confidences`; [attribution test](../../tests/unit/test_observation_attribution.py) `test_user_authorship_and_quote_adoption_are_structured_and_fail_closed`. A general model extractor and semantic truth classifier are **NOT VERIFIED**. |
| Memory view | Source time and conflict metadata are preserved in bounded projections. The multi-import Moonphase projection can include selected, committed synthetic observations and report conflicts without choosing a winner. | [Projection](../../src/eidos/memory/multi_import.py) `project_multi_import_moonphase`; [test](../../tests/unit/test_multi_import_moonphase.py) `test_aggregates_only_selected_committed_exact_evidence_with_lineage`. This is not a persistent memory lifecycle engine or a date/axis cell API. |
| Retrieval | PostgreSQL exact/lexical paths return source-bound candidate evidence or abstentions. The local v0.6 preview is exact-term candidate presentation; semantic support remains unevaluated. | [Lexical candidate adapter](../../src/eidos/retrieval/v06_postgres_lexical_candidates.py) `retrieve_postgres_lexical_candidates`; [exact-term adapter](../../src/eidos/retrieval/v06_exact_term_response.py) `adapt_exact_term_lookup`; [storage tests](../../tests/storage/test_v06_synthetic_index_storage.py) `test_lookup_uses_exact_bytes_returns_all_hits_and_abstains_on_miss`; [preview test](../../tests/unit/test_v06_grounded_answer_preview_server.py). Semantic retrieval/ranking and generated answers are **NOT VERIFIED**. Event-time and dimension filters are unsupported because the current corpus record does not carry those fields; see the [local M6 smoke boundary](../work-items/v06-m6-postgres-lexical-smoke.md). |
| API and UI | Framework-neutral import, Moonphase, lifecycle, and grounded-answer application classes exist. A loopback-only synthetic preview serves the v0.6 candidate interaction. | [Application modules](../../src/eidos/api/imports.py), [Moonphase application](../../src/eidos/api/moonphase.py), [lifecycle application](../../src/eidos/api/data_lifecycle.py), [grounded answer application](../../src/eidos/api/grounded_answers.py), and [preview server](../../scripts/v06/serve_grounded_answer_preview.py). Hosted routing, authentication/authorization middleware, browser-rendered QA, and enterprise service operation are **NOT VERIFIED**. |
| Deletion and recovery | Import/tenant deletion state fences reads and writes; a PostgreSQL tenant-store purge function is available after proof inputs. | [Lifecycle repository methods](../../src/eidos/storage/repositories.py) `request_source_import_deletion`, `begin_tenant_deletion`, and `complete_tenant_deletion_store`; [deletion tests](../../tests/storage/test_postgres_storage.py) `test_deletion_pending_hides_import_and_fences_child_and_derived_writes` and `test_tenant_purge_removes_full_persisted_graph_and_leases`. Provider/object-store deletion, backup purge, restore exclusion, and end-to-end purge/restore rehearsal are **NOT VERIFIED**. A status transition or local PostgreSQL purge test alone does not establish physical deletion across those systems. |
| Evaluation and telemetry | Synthetic conformance/metadata validators and content-free local telemetry preparation exist. Summaries count outcomes and deliberately do not calculate performance statistics. | [Telemetry contract](../../src/eidos/retrieval/v06_candidate_telemetry.py); [summary](../../src/eidos/retrieval/v06_candidate_telemetry_summary.py); [summary tests](../../tests/unit/test_v06_candidate_telemetry_summary.py) `test_summary_counts_outcomes_and_never_reports_performance`. v0.5 M6 human evidence remains unmet ([M6 scope](../work-items/v05-ai-dataset.md)); M7 pinned measurements, representative latency, resource cost, and performance percentiles are **NOT VERIFIED/NOT MEASURED**. |
| HLM and mapping | A small synthetic ULM alias registry exists; it is not a production HLM runtime. | [Synthetic registry](../../src/eidos/ulm/synthetic_registry.py) `map_synthetic_concept`; [mapping test](../../tests/unit/test_m4_synthetic_path.py) `test_mapping_is_deterministic_and_unknown_concepts_stay_unmapped`. HLM catalog/runtime, reviewed broader mappings, semantic retrieval, and display-quality evidence are **NOT VERIFIED/PLANNED**. |

## Data-flow views

These are bounded source paths, not one accepted production service pipeline.

```mermaid
flowchart LR
  A[Checked-in synthetic export] --> B[ImportApplication]
  B --> C[CanonicalStorage and jobs/outbox]
  C --> D[SyntheticImportWorker]
  D --> E[Canonical messages and source-time sidecar]
  E --> F[Explicit synthetic CorpusRecord/import binding]
  F --> G[PostgreSQL exact or lexical lookup]
  G --> H[Candidate evidence or abstention]
  H --> I[Loopback preview; source disclosed on request]
```

The canonical import-to-candidate subset has a guarded synthetic integration test: [test_v06_m5_canonical_import_candidate.py](../../tests/integration/test_v06_m5_canonical_import_candidate.py) `test_one_source_object_imports_binds_queries_and_replays_deterministically`. Commit `0f15482` and this test prove only explicit mapping behavior for a matching synthetic fixture: a fixture-derived object, the returned `source_import_id`, index binding, exact lookup, replay, and abstention work together for that fixture. The checked-in v0.5 M1 `SourceRecord` fixture does not crosswalk to the v0.6 import-adapter fixture and fails closed with `SYNTHETIC_INDEX_CANONICAL_MESSAGE_BINDING_MISMATCH`; this is not evidence of generic M1 `SourceRecord` lineage. The test also does not establish semantic answer quality, browser rendering, or M6 acceptance.

The separate observation-to-view slice is:

```mermaid
flowchart LR
  A[Checked-in synthetic fixture] --> B[Deterministic PDM candidate]
  B --> C[Validated user-authored evidence span]
  C --> D[Selected-import Moonphase projection]
  D --> E[View with source/time/conflict lineage]
```

Evidence: [M4 synthetic path test](../../tests/unit/test_m4_synthetic_path.py) and [multi-import projection tests](../../tests/unit/test_multi_import_moonphase.py). HLM interpretation is not required by this path and is not represented as implemented.

## Target architecture and unresolved gates

The modular-monolith direction remains: one authenticated service boundary, separately runnable workers, PostgreSQL as canonical store, adapters at source/model boundaries, and optional external infrastructure only when justified. The current repository does not establish a deployed service, a production identity provider, hosted model calls, or production worker orchestration. Module names describe ownership boundaries; they do not imply that the corresponding production capability is complete.

| Capability | Current disposition |
|---|---|
| HLM runtime and reviewed mapping catalog | **PLANNED / NOT VERIFIED**; only the synthetic ULM alias helper is present. |
| Semantic retrieval, claim-level semantic support, and user-value evidence | **NOT VERIFIED**; local exact/lexical candidate paths are software diagnostics, not semantic answers or user research. |
| Authenticated API service and enterprise operations | **PLANNED / NOT VERIFIED**; application methods and loopback demos are not a hosted service. |
| Personal export ingestion | **NOT IMPLEMENTED** for content; actual user exports are limited to the approved metadata-only boundary, whose production audit remains pending. |
| Performance and operating cost | **NOT MEASURED**; targets in [Decision 0003](../decisions/0003-current-data-scope-and-acceptance-gates.md) are targets, not results. |
| Physical deletion, backup purge, and restore safety | **NOT VERIFIED**; the configured provider/resource and end-to-end purge/restore evidence are outstanding. |
| v0.5 M6 / v0.6 evaluation gates | **UNMET**; synthetic code tests do not substitute for the required human-reviewed evidence. |
| Cloud deployment and operational acceptance | **PLANNED / approval-gated**; local synthetic checks do not establish cloud readiness. |

Do not use this architecture page, code presence, or synthetic test results to claim service launch, personal-data readiness, user-value validation, M6 pass, M7 performance, or deletion completion.
