# M7 SLI and operations runbook baseline

**Status:** Definition draft; no service, metrics backend, alert routes, numeric SLOs, or on-call owners are configured.

## Candidate service indicators

These definitions avoid target values until load and pilot evidence exist. Use bounded labels such as operation, stage, safe error code, and parser version. Never label metrics with user/tenant IDs, source hash, filename, content, prompt, or evidence text.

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

These are definitions, not configured SLIs: the repository currently has no API events, persistent deletion targets, service telemetry, backup provider, or deployed worker from which to emit them.

The PostgreSQL lease primitive caps retries at five after the initial attempt and applies full jitter to transient retry delays. The caller still decides whether a failure is transient; production classification, orchestration, dead-letter handling, and alerting are not deployed.

## Numeric SLO and alert setting

Do not choose availability, latency, queue, deletion, restore, or error-rate objectives from synthetic fixtures. After a service and pilot environment exist:

1. Capture a representative load and failure baseline with privacy-safe telemetry.
2. Select user-visible objectives and observation windows with the service owner and privacy/security reviewer.
3. Set alert thresholds from the approved objectives and measured capacity; name an alert owner and response expectation.
4. Review false positives and missed incidents during a controlled exercise before enabling paging.

No numeric service SLO or response windows are set by this runbook. The approved cost guardrail is a warning at 70% and a stop on nonessential paid processing at 100% of a monthly hard spend cap. That cap must be set from workload measurements and vendor quotes; no metering, alert, or stop control is implemented yet.

## Incident handling

1. Disable new imports and provider dispatch using the deployed control; verify read restrictions.
2. Preserve only access-controlled operational evidence. Do not copy content or secrets to logs, tickets, or chat.
3. Record a safe correlation ID, deployed commit, migration/parser versions, stage, and stable error code.
4. For deletion or retention incidents, keep the import unavailable and retry only idempotent purge targets. Do not report completion without evidence from storage, index/cache, provider, replica, and backup targets in scope.
5. For restore incidents, restore only into an isolated environment, verify deletion state and migration integrity, and do not reopen reads until the owner records a go/no-go.
6. Resume only after the responsible security/privacy and engineering owners approve tested mitigation and release evidence.

This procedure is not operational until environment-specific stop controls, escalation contacts, on-call ownership, and user support channels are assigned and exercised.
