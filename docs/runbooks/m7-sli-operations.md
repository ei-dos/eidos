# M7 SLI and operations runbook baseline

**Status:** Approved pilot targets below are acceptance thresholds, not measured results. No service, metrics backend, alert routes, cost controls, or on-call owners are configured.

## Candidate service indicators

Use bounded labels such as operation, stage, safe error code, and parser version. Never label metrics with user/tenant IDs, source hash, filename, content, prompt, or evidence text.

| Indicator | Event definition | Required dimensions |
| --- | --- | --- |
| API availability | Successful authenticated requests divided by valid authenticated requests, excluding caller validation errors | route, response class |
| Import completion | Imports reaching `completed` or `completed_with_errors` divided by accepted imports in a closed observation window; report partial success separately | parser version, terminal state |
| Import latency | Time from immutable `accepted_at` to terminal import state | parser version, terminal state |
| Queue age | Current time minus `available_at` for the oldest eligible queued work item | stage |
| Retry exhaustion | Runs reaching `terminal_failed` with retry exhaustion divided by claimed runs | stage, safe failure code |
| Deletion blocking | Time from accepted deletion request to the read/new-work/provider-dispatch fence taking effect | storage/provider class, result |
| Purge evidence | Required deletion targets with verified receipts divided by required targets; completion is unavailable while any target lacks evidence | target class, state |
| Restore validation | Successful isolated restore exercises divided by attempted exercises, with measured restore duration and recovery point | environment, schema/migration version |
| Tenant denial | Cross-tenant authorization denials and RLS denials, counted without entity identifiers | route/repository operation |

These are definitions, not configured SLIs: the repository currently has no API events, persistent deletion targets, service telemetry, recorded provider/resource configuration, or deployed worker from which to emit them.

The PostgreSQL lease primitive caps retries at five after the initial attempt and applies full jitter to transient retry delays. The caller still decides whether a failure is transient; production classification, orchestration, dead-letter handling, and alerting are not deployed.

## Approved pilot SLO targets (unmeasured)

| Objective | Approved target | Status |
| --- | --- | --- |
| Calendar-month API availability | ≥99.0% | Not measured |
| Valid authenticated API requests returning 5xx | ≤1.0% | Not measured |
| Read/search API latency | P95 ≤2 seconds | Not measured |
| Evidence-grounded answer latency | P95 ≤60 seconds | Not measured |
| Import latency, up to 10k user messages | P95 ≤30 minutes | Not measured |
| Import latency, up to 100k user messages | P95 ≤2 hours | Not measured |
| Valid imports, up to 100k messages, reaching terminal or user-visible partial success | ≥99% within 6 hours | Not measured |
| Deletion request read/new-job/provider-dispatch block | P99 ≤1 second | Not measured |

Targets must be tested with representative load/failure profiles and the same measurement definitions. Do not present target values as performance evidence.

## Approved monthly operations cap

The monthly hard cap is **USD 1,000**. Warn at **USD 700**. At the cap, stop new imports and nonessential analysis. Authentication, read/deletion blocking, retention/deletion, and security operations continue. Development labor is excluded; infrastructure, storage, processing, and observability are included. No metering, warning route, or stop control is currently implemented, and no provider quote/load basis is attached to a measured cost model.

## Alert ownership and measured results

After the service and pilot environment exist:

1. Capture a representative load and failure baseline with privacy-safe telemetry.
2. Select user-visible objectives and observation windows with the service owner and privacy/security reviewer.
3. Set alert thresholds from the approved objectives and measured capacity; name an alert owner and response expectation.
4. Review false positives and missed incidents during a controlled exercise before enabling paging.

Alert owners and response windows remain unassigned. Record actual measured values, workload profile, test environment, sample window, commit, and migration version alongside each target evaluation.

## Incident handling

1. Disable new imports and provider dispatch using the deployed control; verify read restrictions.
2. Preserve only access-controlled operational evidence. Do not copy content or secrets to logs, tickets, or chat.
3. Record a safe correlation ID, deployed commit, migration/parser versions, stage, and stable error code.
4. For deletion or retention incidents, keep the import unavailable and retry only idempotent purge targets. Do not report completion without evidence from storage, index/cache, provider, replica, and backup targets in scope.
5. For restore incidents, restore only into an isolated environment, verify deletion state and migration integrity, and do not reopen reads until the owner records a go/no-go.
6. Resume only after the responsible security/privacy and engineering owners approve tested mitigation and release evidence.

This procedure is not operational until environment-specific stop controls, escalation contacts, on-call ownership, and user support channels are assigned and exercised.
