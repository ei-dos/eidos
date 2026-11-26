# v0.4 Local Synthetic Analytics Work Contract

## Goal and boundaries

Build a reproducible local Parquet and DuckDB analytics path over the project-owned M4 synthetic fixture. The output demonstrates the pipeline and its lineage; its counts are not evidence about user behavior or a representative Korean GPT cohort.

Do not download, inspect, or process WildChat, Keural, OASST, AI Hub, other external corpora, or personal exports. Do not provision GCS/BigQuery, use hosted AI, copy product PostgreSQL data, or make population, product-quality, or external-license claims. v0.4 M7 cloud work remains deferred until its source-rights, purpose, region, IAM/resource, budget, and cleanup gates are approved.

## Source release

- Input: `evals/fixtures/m4-synthetic-journey-v1.json`, through a versioned v0.4 release manifest.
- Source kind: project-owned synthetic; permitted purpose is local pipeline demonstration and quality checks.
- Record and verify the source file SHA-256 and manifest SHA-256. The manifest must state aggregate-only output.
- Do not persist message IDs, content-part IDs, evidence spans, text, or individual conversation rows in Parquet, DuckDB files, logs, metrics, errors, or status responses.
- Missing source dimensions remain `unknown` only where the aggregate contract includes that dimension. Do not synthesize locale, time, model, genre, or topic values.

## Aggregate Parquet contract

Schema version: `v04-aggregate-v1`. One row is one release-level aggregate bucket, never one message or user.

| Field | Type | Meaning |
| --- | --- | --- |
| `source_release_id` | string | Pinned release identity |
| `source_sha256` | string | Source file checksum |
| `run_key` | string | Deterministic batch identity |
| `transform_version` | string | Transformation contract version |
| `schema_version` | string | `v04-aggregate-v1` |
| `dimension` | string | Only a dimension present in the approved fixture/schema |
| `bucket` | string | Aggregate category or explicit `unknown` |
| `record_count` | unsigned integer | Count in this aggregate bucket |
| `denominator` | unsigned integer | Count eligible for the dimension |

Rows are sorted by `(source_release_id, dimension, bucket)` before Parquet output. Do not partition this tiny fixture; record that choice as scale-specific. No row-level identifiers, hashes, quotes, or content-derived values are allowed.

## Reproducibility and publication

`run_key` is SHA-256 over canonical ordered identity fields: release ID, source SHA-256, source-manifest SHA-256, code revision, transform version, schema version, DuckDB version, and transform-config SHA-256. A retry of the same identity is idempotent. A changed source, transform, schema, engine, or config creates a distinct version and never overwrites prior published artifacts.

Write to an isolated attempt staging directory, validate schema/count/lineage and output checksum, then atomically publish Parquet plus a content-free manifest and latest-success pointer. Failed/cancelled runs do not advance the pointer. Reset targets only incomplete v0.4 staging; preserve published outputs and prior success.

## Quality and UI contract

- Quality checks: required fields/types, no nulls in required provenance/aggregate columns, unique aggregate keys, bucket counts sum to each dimension denominator, source-to-output count reconciliation, exact manifest/checksum/run-key lineage, and identical logical output on replay.
- Errors and status contain rule/code/release/version metadata only, never source record fields.
- The local read-only screen displays only aggregate rows, denominator, source/release version, checksum, and limitations. Filters are limited to dimensions actually present. Missing dimensions are shown as unavailable. No raw text, individual rows, or inferred cohort claims.
- Local API is loopback-bound and read-only: `GET /api/v04/analytics` returns `schema_version`, `latest_attempt` (attempt ID, run key, state, timestamps, safe error code), `available_artifacts` (release ID, run key, schema/transform/engine versions, Parquet checksum, row count, dimensions, publication time), and an optional selected artifact containing only aggregate rows and denominator. An optional `run_key` query selects one validated version. Latest attempt and latest successful artifact remain separate; a failed attempt never hides or replaces prior success.
- v0.4 local acceptance can complete with M7 cloud scope recorded as deferred/not run. Do not claim cloud spend or cleanup evidence.

## Ownership and integration

| Owner | Exclusive paths | Deliverable | Reviewer/dependency |
| --- | --- | --- | --- |
| CTO | `docs/work-items/v04-local-analytics.md`, `src/eidos/analytics/aggregate.py`, local runner/orchestration and integration acceptance | Shared schema, run identity, end-to-end wiring | Reviews all slices |
| slave03 | `src/eidos/analytics/release.py`, `evals/fixtures/v04-analytics-release-v1.json`, `tests/unit/test_analytics_release.py` | Synthetic-only manifest loader and allowlist validation | slave07 reviews; contract above |
| slave04 | `src/eidos/analytics/artifacts.py`, `tests/unit/test_analytics_artifacts.py` | Staging, validation, immutable publication, latest-success pointer | CTO reviews; contract above |
| slave07 | `src/eidos/analytics/quality.py`, `tests/unit/test_analytics_quality.py` | Focused schema, count, uniqueness and lineage checks | slave03 reviews; contract above |
| slave06 | `prototypes/v04/` | Read-only aggregate exploration UI against the API shape above | CTO reviews |
| slave08 | No initial implementation slice | Specific privacy/output review only if a concrete risk remains | CTO assigns narrowly |

All slices start in isolated worktrees from the contract commit. The aggregate schema, orchestration, API, tests, and runbook remain CTO-owned. Integrate compatible slices into one v0.4 PR.

## v0.4 acceptance map

- M1/M3/M4: pinned synthetic manifest → deterministic aggregate Parquet → validated, versioned, atomic local artifact; replay is idempotent and source/code/schema/config changes create a new artifact version.
- M2/M5: documented aggregate question/grain; screen exposes only available aggregate dimensions with denominators and caveats.
- M6: quality checks run and report safe, reproducible results.
- M7: local path reproduced; cloud scope remains explicitly deferred/not run absent approvals.
- M8: one local end-to-end run, repeat, failure/reset behavior, CI checks, exact code/input/config versions, claim-to-evidence map, and limitations.
