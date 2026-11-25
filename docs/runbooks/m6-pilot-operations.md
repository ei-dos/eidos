# M6 pilot operations runbook

**Status:** Draft readiness artifact. This document does not approve a pilot or production import.

## Current operating boundary

The repository has canonical PostgreSQL storage, extraction-run lease/retry primitives, a synthetic-only import evaluation, and a static local M5 prototype. It does not yet have an authenticated service/API, consent-record authority, production deletion workflow, deployed monitoring, or a configured production database. Use synthetic data only until the project owner approves the M3 consent, retention, deletion, and security boundaries and the release gate records evidence for them.

## Pilot entry gate

Do not admit a participant or process a personal export until all of these are recorded as passed with a reviewable evidence reference:

- A narrowly stated pilot purpose, participant list, and explicit consent flow.
- Verified consent-record ownership and required purpose scopes at the authenticated service boundary.
- Approved retention period, revocation behavior, deletion scope, and deletion-completion definition.
- Security and privacy review, including tenant authorization, secrets handling, log redaction, and incident contacts.
- A successful backup restore drill into an isolated environment and a documented recovery point/recovery time measured during that drill.
- A successful deletion-propagation rehearsal for source import, messages, runs, candidates, evidence, annotations, and any derived copies.
- Monitoring and alert ownership for API availability, import failures, retry exhaustion, database errors, latency, and resource use.
- Support, incident response, and participant withdrawal instructions.
- A minimal end-to-end acceptance run and an explicit go/no-go decision.

The `eidos.ops.readiness` gate represents consent/privacy, explicit pilot consent, security review, restore drill, deletion propagation, incident response, operational metrics, access audit, and support/feedback as passed, failed, or pending. A missing evidence item is pending and must keep the pilot closed. This is a local decision function only; it is not wired to an authenticated service or deployment control.

## Deployment and change control

1. Build from a reviewed commit and record the commit SHA, dependency lock state, migration versions, and configuration schema.
2. Deploy first to an isolated synthetic environment. Apply migrations once through the migration runner and verify startup/readiness before importing data.
3. Roll out a new build only after its focused tests and synthetic evaluation pass. Keep the previous deployable artifact available for rollback.
4. Before enabling any pilot tenant, verify authentication identity is the source of `user_id`; never trust a user-supplied tenant ID.
5. Keep external model/provider transfer disabled unless separate consent scope and policy approval exist.

No production deployment command is defined yet because the service runtime, authentication provider, secrets manager, and hosting environment are not selected.

## Monitoring and logs

Record only low-sensitivity operational metadata: operation name, status code, stable error code, duration, retry attempt, migration version, and a random request correlation ID. Do not log source text, quotes, prompts, export filenames, consent details, credentials, database URLs, or raw exception messages from providers or drivers. Keep tenant and entity identifiers out of general logs; use access-controlled audit records only after their retention and access rules are approved.

Review at least these signals during a pilot window:

- Request availability and latency by operation.
- Import parse success/failure counts by parser version and safe failure code.
- Lease expiry, retry, exhaustion, and cancellation counts.
- Database connection, migration, and repository failures.
- Storage growth and backup completion/age.
- User withdrawal and deletion request state, without content in telemetry.

Thresholds and paging destinations must be chosen from synthetic baseline and pilot operating needs; none are configured by this repository yet.

## Incident response

1. **Stop exposure:** disable new imports and external transfer using the deployment control; do not delete evidence or logs needed for investigation.
2. **Scope safely:** use correlation IDs, commit/version, parser version, migration version, and timestamps. Avoid copying source content into tickets or chat.
3. **Protect participants:** if unauthorized access or disclosure is plausible, involve the named privacy/security owner and follow the approved notification procedure.
4. **Recover:** restore from a verified backup only into an isolated environment first; compare migration versions and synthetic integrity checks before considering service recovery.
5. **Resume:** require a documented root cause, tested mitigation, re-run release gates, and an explicit owner go/no-go.
6. **Record:** retain a non-content incident summary, affected system versions, actions, and follow-up owners under the approved retention policy.

Severity levels, escalation contacts, participant notification timelines, and service-specific kill switches remain unassigned and block pilot readiness.

## Backup and restore

Follow [M6 PostgreSQL backup and restore](postgresql-backup-restore.md) once that runbook is reviewed. No backup or restore has been run from this repository. Backups contain personal records; production use requires an approved encrypted destination, key custody, access list, retention period, and deletion behavior before the first backup is created.

## Known M6 blockers

- No authenticated HTTP service, deployment target, secret manager, or monitoring backend.
- No authoritative consent store or production consent/withdrawal policy.
- No approved retention/deletion scope or verified deletion-propagation workflow.
- No configured encrypted backup target or completed restore rehearsal.
- No participant-approved pilot, user feedback, or support/incident ownership.

Until these blockers are resolved and the release gate is evidenced, M6 remains in readiness preparation and M7 expansion must wait for pilot evidence.
