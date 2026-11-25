# PostgreSQL storage

The repositories require an authenticated `user_id`; they do not authenticate users themselves. Production role provisioning and external purge/restore acceptance remain separate operational gates.

## Migrations

```sh
PYTHONPATH=src python3 -m eidos.storage.migrations --database-url "$DATABASE_URL"
```

The runner uses advisory locks and a numeric, checksum-verified ledger. Original M3 SQL 001–013 is unchanged. Additive 014 supplies extraction leases, 015 supplies core tenant RLS, and 016 corrects unchanged terminal-status checks. Duplicate numbers, unknown/non-prefix histories, or changed checksums fail closed before new SQL runs. A populated pre-003 schema requires reviewed acceptance-time backfill; arbitrary legacy histories are not automatically translated.

## Contracts

- Import acceptance, receipt, jobs, and outbox commit atomically. Matching request/key retries converge; a payload mismatch conflicts. New upload intents get independent imports and retention clocks even for identical bytes. See [Decision 0002](../../../docs/decisions/0002-import-intent-retention.md).
- Tenant lifecycle locks serialize acceptance, deletion, reactivation, and worker operations. Read methods hide fenced/expired data; writes and worker dispatch/completion recheck lifecycle state. Internal lifecycle transactions can access fenced rows for cleanup, remain tenant-scoped, and enforce read gates in the repository.
- Core RLS hides other tenants and fenced content from ordinary direct reads. The API must bind trusted tenant context and use a role without superuser/BYPASSRLS. Transaction-local settings are an application trust boundary, not credentials; users must not receive SQL access.
- Tenant purge waits for required store proofs, then deletes core descendants in foreign-key dependency order and root imports in one transaction. A fenced control epoch remains. Local proof fixtures do not prove actual provider or backup deletion.
- Standalone and leased evidence persistence validate exact spans and attribution before storage. Unverified attribution cannot become direct personal evidence merely because the caller supplied that label.

## Extraction leases

Callers supply `RetryPolicy` and lease duration. Six attempts allow at most five retries; retry delay uses bounded full jitter. Leases retain worker/token fencing, while import deletion/expiry takes priority over renewal, retry, and commit. `persist_extraction_result` atomically stores outputs, completes the run, and transitions a processing import to completed. It remains the synthetic M1 helper; M3 conversation jobs use their existing state machine.

## Focused verification

Integration checks require disposable synthetic PostgreSQL databases and must never target a real-data database. See [repair evidence](../../../docs/work-items/m3-integration-repair.md) for exact commands, supported upgrade scope, and remaining gates.
