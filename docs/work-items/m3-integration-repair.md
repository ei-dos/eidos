# M3 integration repair — 2026-11-25

Owner/integrator: CTO (cto02). Base: `ff6f28f354671fdaf0df1f878bb050d24f1e92a9` (PR34). Recovery reference: `2f340251396a2689ad6f9e10233bfaf7a5d44129` (PR33). Review: CTO code/contract review; PM receives evidence and owns milestone status. No new product decisions.

## Cause and scope

PR34 combined older local storage code with the newer M3 schema. It introduced duplicate numeric migration IDs/overlapping lifecycle DDL and removed M3 acceptance, tenant lifecycle, and status methods. Some retained methods called a missing tenant lock or an incompatible transaction signature. The previous verification omitted PostgreSQL integration and failed to catch this.

Restore the M3 contracts and missing regression coverage, preserving the older synthetic extraction/review features only where compatible. Leave the main worktree's uncommitted AGENTS/README/parallel-work changes untouched. No actual export or conversation content is used.

## Implemented

- Keep original SQL 001–013 byte-identical; move compatible lease support to 014, core RLS to 015, and add unchanged-terminal-status correction in 016. Remove duplicate intent/deletion SQL and obsolete completion function.
- Reject duplicate versions before connecting, and unknown/non-prefix/checksum-mismatched histories before applying new SQL. Reject populated pre-003 history without acceptance-time evidence. No speculative translation of old ledgers.
- Restore atomic import acceptance/status, tenant deletion/reactivation, lock ordering, and M3 read fences. Integrate synthetic lease/review APIs with those fences.
- Restore exact evidence/attribution validation in both standalone and atomic extraction persistence. Reject stale outbox acknowledgement after import deletion/expiry.
- Purge the full PostgreSQL graph in dependency order; the original core FKs are restrictive, so deleting root imports alone was insufficient. Preserve the tenant control epoch.
- Restore M3 storage regression cases lost in PR34. Correct contradictory replay expectations and a timing-sensitive test that incorrectly assumed full jitter could not be zero.

## Executed evidence

Environment: local PostgreSQL 17.11, Python 3.14, disposable synthetic databases only.

```sh
DATABASE_URL=postgresql:///eidos_repair_check_20261125 PYTHONPATH=src python3 -m unittest tests.storage.test_postgres_storage tests.storage.test_source_time_sidecar tests.storage.test_storage_unit tests.unit.test_import_application tests.unit.test_data_lifecycle_application
# 82 tests passed (10.599s).

MIGRATION_TEST_DATABASE_URL=postgresql:///eidos_repair_upgrade_20261125 PYTHONPATH=src python3 -m unittest tests.storage.test_migration_recovery
# 2 tests passed (0.090s), including duplicate rejection before connection,
# populated pre-003 refusal, populated M3 013 -> 016 upgrade,
# unchanged messages/acceptance/retention, replay no-op, unknown/checksum rejection.

DATABASE_URL=postgresql:///eidos_repair_check_20261125 PYTHONPATH=src python3 scripts/run_synthetic_postgres_slice.py --worker-id cto-repair --lease-seconds 60 --retry-base-delay-seconds 1 --retry-max-delay-seconds 4
# SYNTHETIC_POSTGRES_SLICE_MATCHED_GOLDEN
```

Final `git diff --cached --check` passed. All original migration files 001–013 were compared byte-for-byte against PR33 and matched.

The storage checks include a temporary NOSUPERUSER/NOBYPASSRLS role: tenant isolation, hidden fenced content, repository lifecycle access, and full graph purge. Other storage tests use a local database administration role; they are not production-role deployment evidence. Store proofs are synthetic fixtures, not provider confirmations. No broad full-project suite or load/cost benchmark was run.

## Remaining acceptance boundaries

This repairs the identified integration regressions, not all milestones. M3 completion is not declared. Actual export schema/timestamp verification remains metadata-only and pending the permitted sample. Actual production role/configuration, provider/resource purge+restore rehearsal, source/license/Korean coverage, model mapping quality, and measured SLO/cost remain their existing gates. The backup provider choice is already approved; execution evidence remains required.

Unknown or populated pre-lifecycle DB histories require an owner-reviewed recovery/backfill plan. This change does not reset, rewrite, or automatically upgrade those databases. Runtime application accounts must not have direct user-controlled SQL or migration/DDL privileges.
