# M7 service operations readiness

**Status:** In progress; M7 is not complete.

## Approved gates and current readiness

The owner approved the ADR recommended defaults as final policy on 2026-11-24. These are acceptance criteria, not evidence of implementation:

- Mapping: Korean and English contextual gold sets of 200 examples each, two independent annotators, and held-out precision@1 with the 95% Wilson lower bound at or above 0.85 for high-confidence automatic display. No gold set or mapping implementation/evaluation is present in this repository.
- Retry: at most five transient retries. The lease primitive enforces up to six total attempts (initial attempt plus five retries) and full jitter; production failure classification and orchestration remain absent.
- Spend: warn at 70% and stop nonessential paid processing at 100% of an approved monthly hard cap. The control is approved, but the cap, vendor quote, metering, warning, and stop mechanism are not present.
- Pilot: at most 10 participants in two cohorts of five; require at least 8/10 to complete the core journey and explain evidence/uncertainty, deletion proof for every participant, and zero severe privacy/security incidents. No pilot is authorized before M7 approval and immediate physical purge/restore evidence.
- Data boundary: synthetic data only until an eligible backup configuration proves immediate physical deletion and a restore rehearsal proves deleted data cannot reappear. No provider or rehearsal evidence exists.

Approved source defaults are WordNet 3.0 for the English layer, ConceptNet 5.7.0 allowlisted by edge rights, OMW only after resource-level license and Korean coverage checks, SUMO held out of MVP, and no approved statistical baseline corpus. Repository code contains no approved source/license manifest or M4 mapping/RDF/Differential implementation. These remain upstream evidence and implementation gates; this page does not declare them complete.

## Evidence checked

The current M7 Notion page defines service authentication and tenant isolation/RLS, secret/key handling, sensitive-data logging controls, worker fencing/retry, retention/deletion, backup/restore, incident/support procedures, SLO/SLI, deployment/rollback rehearsal, and operational ownership as the scope. The system design, PostgreSQL model, API contract, privacy/deletion design, and ingestion state machine pages were read on 2026-11-24. Their proposed schemas and runbooks are not treated as implemented evidence.

Before this work, repository inspection found PostgreSQL migrations 001–003, canonical repositories, and a synthetic pipeline. There is no API server, authentication/session implementation, deployment environment, secret manager, configured monitoring, or production backup provider. `DATABASE_URL` is not configured in this workspace. Migration 003 has lease tokens and owner/token/expiry checks, but no worker orchestration or configured retry policy. There is no retention worker or purge evidence ledger.

## Implemented in this work

- Migration 004 removes import-level unique hashing, stores `accepted_at`, derives `retention_due_at` as one calendar year later, and provides tenant-scoped import-request idempotency. Existing rows cause the migration to fail closed because acceptance time cannot be inferred safely.
- Migration 004 enables and forces tenant RLS on current user-owned tables. Normal tenant reads and child-table access are blocked after retention due time or `deletion_pending`/`deleted`. Repository transactions set a transaction-local tenant context. The application must still supply that value from verified authentication; no authenticated service currently does so. The policies reserve a dedicated `eidos_maintenance` database role for purge/retention operations, but no runtime roles or grants are configured.
- `request_source_import_deletion` atomically records an idempotent pending request, cancels extraction runs, clears worker leases, and transitions the import to `deletion_pending`. The deletion transaction temporarily enables its RLS transition path, then commit removes that context; a trigger limits tenant updates to this one-way status transition. A trigger rejects `deleted` because no purge evidence ledger exists.
- Fresh PostgreSQL integration tests cover the migration and repository paths. A separate local `NOSUPERUSER NOBYPASSRLS` role check confirmed new import insertion, deletion transition, and invisibility after commit. This does not validate production role grants, trusted authentication context, or non-PostgreSQL paths.
- Retry policy now caps the initial attempt plus five retries and schedules transient retries with full jitter under the caller-supplied exponential delay ceiling. This storage primitive still relies on its worker caller to classify failures as transient; no production worker/orchestrator is deployed.
- Backup/restore remains a manual draft in `../runbooks/postgresql-backup-restore.md`; no database command has been run against a configured project database.
- Candidate SLI definitions and response steps are in `../runbooks/m7-sli-operations.md`; there are no numeric objectives or deployed metrics/alerts.

## Remaining M7 blockers

- Production authentication/session, API authorization, deploy role that is not superuser/owner/`BYPASSRLS`, provisioning and least-privilege grants for `eidos_maintenance`, TLS, rate limiting, application/object encryption, and managed key/secret rotation.
- A service-level read/new-job/provider fence across every API, index, cache, queue, replica, and external provider; a retention worker; a purge evidence ledger; and purge handlers for content, derivatives, caches/indexes, providers, replicas, and backups. The implemented RLS fence covers only current PostgreSQL tables.
- A backup provider whose configuration supports immediate physical deletion, plus isolated restore/deletion rehearsal. No provider is selected.
- Worker orchestration and atomic output/state/outbox persistence; lease expiry, bounded retry, stale-worker fencing, and deletion cancellation passed focused local PostgreSQL integration tests, but still need deployed-worker fault tests.
- Content-safe application logs, metrics/traces, dashboards, alerts, capacity and failure-injection evidence in a deployed environment.
- Candidate SLI definitions are in the runbook, but cannot be instrumented without service events. Numeric SLOs and the monthly hard spend cap require measured load and vendor quotes; the approved 70% warning/100% nonessential-spend stop rule still needs metering and enforcement. Owners and response windows also need an operating team.
- Incident, escalation, support, migration/rollback and release runbooks tied to actual deployment controls and named owners.

M7 stays open until these controls are deployed and the evidence in the current Notion M7 exit gate is recorded and approved. No M8/pilot authorization follows from this work.

## Next implementation order

1. Keep production/pilot ingestion disabled; select and verify a backup provider/configuration that physically purges immediately, then run an isolated restore/deletion rehearsal before handling any personal data.
2. Implement a durable deletion manifest and retention/purge coordinator with idempotent per-target progress and evidence; keep completion impossible until every configured target, including backup/restore paths, has verified receipts.
3. Add authenticated service/API tenant derivation, least-privilege runtime roles, and end-to-end read/new-job/provider-dispatch fencing; verify role grants and tenant isolation in a deployment-like environment.
4. Add worker orchestration, explicit transient/permanent classification, privacy-safe telemetry, retry-exhaustion alerting, and atomic output/state/outbox handling; exercise cancellation and partial failure.
5. After representative load and provider quotes, implement SLI metering, the approved 70% warning/100% nonessential-spend stop, then approve numeric SLOs and a monthly cap before M8 recruitment.
6. In parallel only when source permissions are available, build the two 200-example mapping gold sets and independent annotation/evaluation workflow; record source release rights and Wilson-gate results. Do not elevate unlicensed sources or unsupported baselines.

M8 remains gated on M7 approval and the approved two-cohort pilot criteria; no M8 data processing starts before deletion proof is available.
