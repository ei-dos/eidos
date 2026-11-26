# v0.2 M8 Acceptance Evidence

## Scope and revision

- Scope: local, non-production, checked-in synthetic fixtures only.
- Integration branch: `work/v02-multi-import-moonphase`.
- Accepted evidence revision under review: `98c3e37` (includes `026df3a`, `b65ed79`, and the terminal-race test cherry-pick).
- PostgreSQL: 17.11, dedicated loopback database ending in `_synthetic`.
- Schema: migration `017_multi_import_selection.sql`.
- Fixture inputs: `evals/fixtures/v02-multi-import/import-a.json` and `import-b.json`; reviewed evidence derives from `evals/fixtures/m4-synthetic-journey-v1.json`.

## Claim-to-evidence map

| M8 claim | Evidence | Result / boundary |
| --- | --- | --- |
| M1–M7 ingestion path connects to persisted multi-import Moonphase | `tests/integration/test_v02_m1_m7_to_moonphase.py::test_real_ingestion_to_cumulative_moonphase` runs synthetic ZIPs through parser, import coordinator, worker, PostgreSQL, API, retrieval and snapshot projection. | Passed on PostgreSQL 17.11. The test-only M4 fixture seeder binds exact user-authored source messages/spans to the imported synthetic records. It is not a production trust path. |
| Same-key replay, payload mismatch, and same-bytes new intent | Same integration test asserts replay returns the original import, changed payload returns HTTP 409, and a new key creates a separate import/retention clock. | Passed. |
| Tenant import list exposes safe metadata | Same integration test checks no body/hash fields. Existing loopback harness `GET /v1/imports?limit=5` returned HTTP 200 with IDs, accepted/retention timestamps, state, counts, safe error categories, inclusion and selection version; no filename/path/hash/body fields. | Passed for the synthetic tenant. Cross-tenant generic not-found behavior remains covered by API unit tests. |
| A then B produces one cumulative current snapshot | Same integration test checks A and B inclusion, each import's exact evidence/time lineage, supported answer, unsupported abstention and unknown-time abstention. | Passed. B's unsupported content remains partial success; only validated synthetic evidence contributes. |
| Exclusion, empty view, and re-inclusion recompute safely | Same integration test checks immediate read fencing, B-only result, empty selection, then `{A,B}` after re-inclusion with newer selection/snapshot versions. `tests/storage/test_multi_import_selection.py::test_cumulative_selection_replay_expiry_and_delete_fences` adds storage-level replay and lifecycle coverage. | Passed. Selection does not extend retention. |
| Completion racing with A exclusion preserves the latest selection | `tests/integration/test_v02_m1_m7_to_moonphase.py::test_b_terminal_auto_include_preserves_concurrent_a_exclusion` orders the selection transaction before B's terminal worker commit on the tenant lock, then checks B-only snapshot/evidence. | Passed. Replaying B's terminal status leaves selection and snapshot versions unchanged. |
| Competing stale selection updates cannot overwrite each other | The main integration test races two writers using the same expected version and checks one succeeds while the other conflicts. | Passed. |
| Expiry, cancellation, retry, and tenant deletion fences | Storage selection test covers source expiry and removal from current snapshot; focused PostgreSQL tests cover queued/running cancellation, descendant expiry reads, bounded worker retry, and tenant-wide deletion purge. | Passed in the dedicated synthetic database. Provider/backup purge is not tested or claimed. |
| Direct evidence policy is not relaxed by acceptance setup | Integration test confirms ordinary worker candidates remain quarantined. The isolated test-only M4 seeder checks exact source message, user role, content part, quote and offsets; its temporary database constraint change is restored and validated in teardown. | Passed; `evidence_direct_attribution_disabled_until_trusted_source` was confirmed `convalidated=true` after the final run. No runtime trust rule/interface was changed. |
| Metadata-only export audit does not expose sentinel content | `tests.quality.test_metadata_only_export_audit` ran in the focused unit/quality group. | Passed for synthetic sentinel content. Actual OpenAI archive fields and timestamp semantics remain unverified pending an authorized metadata-only sample. |
| UI surfaces safe states and exact evidence | Existing loopback harness served `/`, `/app.js`, and `/styles.css` with HTTP 200. DOM/JS contract check found import selector, answer/evidence, empty/error/reset elements and import/selection/answer/reset routes. HTTP answer requests returned grounded evidence for the supported query and abstentions for unsupported and unknown-time queries. | Connected HTTP and source/DOM evidence passed. Browser access was unavailable; no visual/browser-rendering QA is claimed. |

## Reproduction checks

Focused database acceptance (use only a dedicated disposable local database whose name ends in `_synthetic`):

```sh
V02_SYNTHETIC_DATABASE_URL="$V02_LOCAL_DSN" \
DATABASE_URL="$V02_LOCAL_DSN" \
PYTHONPATH=src:. python3 -m unittest \
  tests.integration.test_v02_m1_m7_to_moonphase \
  tests.storage.test_multi_import_selection \
  tests.storage.test_postgres_storage.PostgresStorageIntegrationTests.test_tenant_delete_preserves_terminal_import_and_seeds_all_pending_steps \
  tests.storage.test_postgres_storage.PostgresStorageIntegrationTests.test_job_allows_five_retries_after_initial_attempt \
  tests.storage.test_postgres_storage.PostgresStorageIntegrationTests.test_import_idempotency_and_retention_clock \
  tests.storage.test_postgres_storage.PostgresStorageIntegrationTests.test_cancel_import_fences_queued_jobs_and_replays_idempotently \
  tests.storage.test_postgres_storage.PostgresStorageIntegrationTests.test_cancel_import_fences_running_dispatch_and_commit \
  tests.storage.test_postgres_storage.PostgresStorageIntegrationTests.test_expired_import_descendant_reads_are_fenced_before_retention_worker_runs \
  tests.storage.test_postgres_storage.PostgresStorageIntegrationTests.test_worker_lease_fencing_and_bounded_retry
```

Observed result: **10 tests passed**. Focused API/retrieval/cursor/metadata group: **22 tests passed**. `node --check prototypes/m5/app.js` and `git diff --check origin/main...HEAD` passed. The dedicated database remains on PostgreSQL 17.11.

## Limits and pending evidence

- No real OpenAI export or personal conversation was opened or processed. Actual archive field names, timestamp semantics, provider purge, and backup/restore proof remain pending their separate evidence gates.
- The M4 attested-evidence bridge used here exists only as guarded disposable-database test setup; normal ingestion still does not persist verified direct evidence.
- Browser automation was unavailable. HTTP endpoints and source/DOM wiring were checked, but layout, interaction rendering, and visual accessibility were not visually reviewed.
- This acceptance result does not authorize personal-data pilot/production, cloud deployment, or completion of external license, corpus, or operational gates.
