# M7 service operations readiness

**Status:** v0.1 isolated synthetic-demo operations are complete. Production service-operations readiness remains incomplete.

## v0.1 scope boundary

The versioned roadmap defines M7 in v0.1 as isolated local operations for the synthetic demo: reproduce the fixture flow in a fresh local environment, inspect safe status/error output, reset the dedicated demo database, and rerun without residual application rows. This is tracked in [the v0.1 synthetic demo runbook](../runbooks/v0.1-synthetic-demo-operations.md).

The production authentication, provider purge, backup/restore, SLO, cost, and pilot items below are not part of the v0.1 demo gate and are not satisfied by local synthetic-demo operations. Keep their evidence gates open for a later release scope.

### v0.1 implementation evidence

- The local CLI supports synthetic fixture injection, content-free status inspection, and guarded reset. All commands reject remote targets, non-demo database names, libpq service indirection, and non-loopback host addresses.
- On 2026-11-26, the focused local PostgreSQL run on disposable database eidos_demo_m7_sandbox_check returned completed after injection; reset returned migration versions 001–016; status immediately after reset returned not_found; re-injection and status returned completed again.
- Focused checks: demo reset test passed with 6 unsafe-target refusal subtests; demo CLI tests passed (6); git diff --check passed. No source text, evidence quotes, or exception strings appeared in CLI output.
- This evidence proves only the local synthetic demo path. It does not close any production-readiness item below.

## Approved gates and current readiness

The owner approved the ADR recommended defaults as final policy on 2026-11-24. These are acceptance criteria, not evidence of implementation:

- Mapping: Korean and English contextual gold sets of 200 examples each, two independent annotators, and held-out precision@1 with the 95% Wilson lower bound at or above 0.85 for high-confidence automatic display. Mapping candidate/evaluator code exists, but there is no qualifying two-annotator human-gold set or empirical mapping-quality result.
- Retry: at most five transient retries. The lease primitive enforces up to six total attempts (initial attempt plus five retries) and full jitter; production failure classification and orchestration remain absent.
- Spend: warn at 70% and stop nonessential paid processing at 100% of an approved monthly hard cap. The control is approved, but the cap, vendor quote, metering, warning, and stop mechanism are not present.
- Pilot: at most eight participants in two cohorts of four; require at least 7/8 to complete the core journey and explain evidence/uncertainty, deletion proof for all eight, and zero critical privacy/security incidents. This is usability evidence only, not population representation. No pilot is authorized before M7 approval and purge/restore evidence.
- SLO/cost targets are approved but unmeasured: monthly availability 99.0%; valid-authenticated-request 5xx at most 1%; read/search P95 2 seconds; grounded-answer P95 60 seconds; import P95 30 minutes for up to 10k messages and 2 hours for up to 100k; 99% of valid imports up to 100k reach terminal or visible partial success within 6 hours; deletion read/new-job/provider-dispatch blocking P99 1 second. Monthly operations hard cap is $1,000, warn at $700, and at cap stop new imports/nonessential analysis while auth, deletion, and security continue. There are no measurements or controls yet.
- Data boundary: synthetic data only until the user-confirmed provider configuration and service/resource purge path are recorded and a restore rehearsal proves deleted data cannot reappear. Provider selection is closed; configuration and rehearsal evidence remain acceptance items.

Approved source defaults are WordNet 3.0, ConceptNet 5.7.0 allowlisted by edge rights, and SUMO snapshot `28851d64f51ed74339aa9d1397bab7dc0117bfa5` in separate provenance graphs; OMW remains optional after resource-level license and Korean coverage checks. API output must not expose raw dumps or substantial extracts, and distribution must meet attribution/CC BY-SA/GPL duties. The selected Statistical Baseline is `allenai/WildChat-4.8M` (ODC-BY 1.0); the 86-shard revision/checksum manifest is in `../reference-data/wildchat-4.8m-source-manifest.json`. Korean counts, cohort stability, mapping and RDF/Differential implementation are not complete. No count is inferred from the viewer's partial lower bound.

## Evidence checked

The current M7 Notion page defines service authentication and tenant isolation/RLS, secret/key handling, sensitive-data logging controls, worker fencing/retry, retention/deletion, backup/restore, incident/support procedures, SLO/SLI, deployment/rollback rehearsal, and operational ownership as the scope. The system design, PostgreSQL model, API contract, privacy/deletion design, and ingestion state machine pages were read on 2026-11-24. Their proposed schemas and runbooks are not treated as implemented evidence.

Before this work, repository inspection found PostgreSQL migrations 001–003, canonical repositories, and a synthetic pipeline. There is no API server, authentication/session implementation, deployment environment, secret manager, or configured monitoring. The owner confirmed the backup provider/configuration meets immediate physical purge requirements and closed provider selection; actual provider/service/resource identity and configuration are not recorded here. `DATABASE_URL` is not configured in this workspace. Migration 003 has lease tokens and owner/token/expiry checks, but no worker orchestration or configured retry policy. There is no retention worker or purge evidence ledger.

## v0.5 synthetic-only M7 evidence

- The local access inventory and reproduction/revocation steps are in [the v0.5 synthetic dataset runbook](../runbooks/v05-synthetic-dataset-operations.md). It separates verified repository, Downloads-kit, and loopback paths from unverified OS ACL, Git-host, backup/sync, and cloud controls.
- [The versioned split audit](../../evals/fixtures/v05/split-audits/synthetic-kit-split-audit-v1.json) binds the supplied wholly synthetic kit's exact manifest/input checksums to the EIDOS release manifest, source, config, registry, and guideline checksums. It reapplies the configured group-hash split without emitting IDs, labels, or text and reports zero train/held-out group overlap.
- This artifact is split-mechanics evidence only. It does not crosswalk the kit taxonomy to M2/ULM and does not satisfy the human-gold, mapping-quality, population-coverage, external-corpus-rights, or product-value gates.
- The release loader checks a content-addressed, append-only tombstone bound to `release_id` and exact manifest SHA-256 after rights validation and before config, registry, guideline, or source reads. Focused tests verify revoked and malformed tombstones fail closed; the revoked test asserts none of those files is read.
- Revocation is a repository-level fence, not proof of deletion from backups, sync services, Git history, or other copies. Production authentication, access control, backup/restore, provider purge, and cloud controls remain unverified.

## Implemented in this work

- Migration 004 removes import-level unique hashing, stores `accepted_at`, derives `retention_due_at` as one calendar year later, and provides tenant-scoped import-request idempotency. Existing rows cause the migration to fail closed because acceptance time cannot be inferred safely.
- Migration 004 enables and forces tenant RLS on current user-owned tables. Normal tenant reads and child-table access are blocked after retention due time or `deletion_pending`/`deleted`. Repository transactions set a transaction-local tenant context. The application must still supply that value from verified authentication; no authenticated service currently does so. The policies reserve a dedicated `eidos_maintenance` database role for purge/retention operations, but no runtime roles or grants are configured.
- `request_source_import_deletion` atomically records an idempotent pending request, cancels extraction runs, clears worker leases, and transitions the import to `deletion_pending`. The deletion transaction temporarily enables its RLS transition path, then commit removes that context; a trigger limits tenant updates to this one-way status transition. A trigger rejects `deleted` because no purge evidence ledger exists.
- Fresh PostgreSQL integration tests cover the migration and repository paths. A separate local `NOSUPERUSER NOBYPASSRLS` role check confirmed new import insertion, deletion transition, and invisibility after commit. This does not validate production role grants, trusted authentication context, or non-PostgreSQL paths.
- Retry policy now caps the initial attempt plus five retries and schedules transient retries with full jitter under the caller-supplied exponential delay ceiling. This storage primitive still relies on its worker caller to classify failures as transient; no production worker/orchestrator is deployed.
- Backup/restore remains a manual draft in `../runbooks/postgresql-backup-restore.md`; no database command has been run against a configured project database.
- Approved pilot SLO targets, SLI definitions, and response steps are in `../runbooks/m7-sli-operations.md`; targets are unmeasured and deployed metrics/alerts do not exist.

## Remaining M7 blockers

- Production authentication/session, API authorization, deploy role that is not superuser/owner/`BYPASSRLS`, provisioning and least-privilege grants for `eidos_maintenance`, TLS, rate limiting, application/object encryption, and managed key/secret rotation.
- A service-level read/new-job/provider fence across every API, index, cache, queue, replica, and external provider; a retention worker; a purge evidence ledger; and purge handlers for content, derivatives, caches/indexes, providers, replicas, and backups. The implemented RLS fence covers only current PostgreSQL tables.
- The provider choice is confirmed by the owner. Record the actual provider/service/resource configuration and purge API/contract scope, then complete isolated end-to-end purge and restore rehearsal; neither evidence package is present.
- Worker orchestration and atomic output/state/outbox persistence; lease expiry, bounded retry, stale-worker fencing, and deletion cancellation passed focused local PostgreSQL integration tests, but still need deployed-worker fault tests.
- Content-safe application logs, metrics/traces, dashboards, alerts, capacity and failure-injection evidence in a deployed environment.
- Approved SLO targets and $1,000 monthly operations cap are in the runbook but remain unmeasured. Implement privacy-safe SLI/cost metering, $700 warning, and the $1,000 stop control; validate that authentication, deletion, retention, and security continue at the cap. Load/failure evidence, operations quote reconciliation, owners, and response windows are absent.
- Incident, escalation, support, migration/rollback and release runbooks tied to actual deployment controls and named owners.

M7 stays open until these controls are deployed and the evidence in the current Notion M7 exit gate is recorded and approved. No M8/pilot authorization follows from this work.

## Next implementation order

1. Keep production/pilot ingestion disabled; record the user-confirmed provider/service/resource configuration and purge API/contract scope, then run an isolated end-to-end purge/restore rehearsal before handling any personal data.
2. Implement a durable deletion manifest and retention/purge coordinator with idempotent per-target progress and evidence; keep completion impossible until every configured target, including backup/restore paths, has verified receipts.
3. Add authenticated service/API tenant derivation, least-privilege runtime roles, and end-to-end read/new-job/provider-dispatch fencing; verify role grants and tenant isolation in a deployment-like environment.
4. Add worker orchestration, explicit transient/permanent classification, privacy-safe telemetry, retry-exhaustion alerting, and atomic output/state/outbox handling; exercise cancellation and partial failure.
5. Implement the approved SLI and cost controls, then run representative load/failure tests against the approved targets; do not report target values as measured results.
6. Build the two 200-example mapping gold sets and independent annotation/evaluation workflow; require the 95% Wilson lower bound ≥0.85 before high-confidence automatic display.
7. Process only the pinned WildChat revision for user-role aggregates. Record exact Korean count and cohort/topic stability; preserve required attribution in released aggregate outputs. Omit raw utterances, quotes, identifiers, IP, geography, and headers. Mark unsupported dimensions exploratory.

Production and participant M8 data processing remain gated on the production M7 approval and approved cohort criteria; no personal data may be processed before deletion proof is available. This does not gate the separately scoped v0.1 local synthetic M8 screen acceptance, which uses only checked-in fixtures and no participant data.
