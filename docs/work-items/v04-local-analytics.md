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

The optional local analytics runtime is pinned by the `analytics` extra in `pyproject.toml`; CI and the local runbook must install that extra and report the exact DuckDB version. DuckDB reads and writes Parquet directly; do not add a second Parquet engine for this fixture.

The release loader returns only allowlisted aggregate inputs through `AnalyticsRecord(role: str, locale: str | None, time_status: str)` and `AnalyticsRelease(release_id, source_sha256, manifest_sha256, record_count, records: tuple[AnalyticsRecord, ...])`. Its public boundary is `load_analytics_release(manifest_path: Path, repository_root: Path) -> AnalyticsRelease`. It must reject paths outside the repository-owned fixture/manifest roots and must not expose source message text or identifiers.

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

The aggregate boundary is `aggregate_release(release: AnalyticsRelease, *, run_key: str) -> list[dict[str, object]]`. The artifact layer consumes the generated Parquet and a manifest, not source records. Its public boundary is `publish_artifact(root: Path, *, run_key: str, attempt_id: str, release_id: str, parquet_path: Path, manifest: Mapping[str, object]) -> PublishedArtifact`; it verifies that the explicit release ID matches the manifest and that the manifest's expected Parquet checksum, row count, schema, and derived run identity match staged bytes before publication. The manifest records source release/source and source-manifest checksums, code revision, transform/schema versions, DuckDB version, config checksum, Parquet checksum, row count, dimensions, and publication time. It contains no record-level identifiers or content.

Write to an isolated attempt staging directory, validate schema/count/lineage and output checksum, then atomically publish Parquet plus a content-free manifest and latest-success pointer. Failed/cancelled runs do not advance the pointer. Reset targets only incomplete v0.4 staging; preserve published outputs and prior success.

## Quality and UI contract

The v0.4 consumer is an operator or portfolio reviewer checking the pipeline, not a user interpreting personal behavior. The screen answers only these verification questions:

| Operator question | Evidence shown | Claim boundary |
| --- | --- | --- |
| Which aggregate buckets and denominators did the pinned synthetic release produce? | Aggregate rows and per-dimension denominator | Fixture pipeline check only; no prevalence estimate |
| Which expected dimensions are missing or unknown? | Present dimensions and explicit `unknown` buckets | No inferred locale/time or user attributes |
| Which source and transformation produced this artifact? | Release ID, source/config checksums, run key, schema/transform/engine versions | Exact synthetic artifact lineage only |
| Did an identical replay keep the same result? | Same run key, Parquet checksum and publication timestamp | Deterministic pipeline evidence only; no product-value validation |

- Quality checks: required fields/types, no nulls in required provenance/aggregate columns, unique aggregate keys, bucket counts sum to each dimension denominator, source-to-output count reconciliation, exact manifest/checksum/run-key lineage, and identical logical output on replay.
- Errors and status contain rule/code/release/version metadata only, never source record fields.
- The local read-only screen displays only aggregate rows with record-count units and denominators, source/release and artifact-manifest versions, checksum, and limitations. It explicitly marks the analysis period unavailable when the artifact has no period dimension. Filters are limited to dimensions actually present. Missing dimensions are shown as unavailable. No raw text, individual rows, or inferred cohort claims.
- Local API is loopback-bound and read-only: `GET /api/v04/analytics` returns protocol `schema_version: 1` (distinct from the artifact's `v04-aggregate-v1`), `latest_attempt` (attempt ID, run key, state, timestamps, safe error code), `available_artifacts` (release ID, run key, artifact schema/transform/engine versions, Parquet checksum, row count, dimensions, publication time), and an optional selected artifact containing only aggregate rows and denominator. An optional `run_key` query selects one validated version. Latest attempt and latest successful artifact remain separate; a failed attempt never hides or replaces prior success.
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
- M5 UI behavior: `node --test tests/ui/v04_analytics_dom_test.js` exercises the screen's available-dimension options, filtered aggregate rows and denominators, lineage/caveat fields, plus empty, stale, and request-error states using a dependency-free DOM harness. This is not rendered-browser visual QA.
- M6: quality checks run and report safe, reproducible results.
- M7: local path reproduced; cloud scope remains explicitly deferred/not run absent approvals.
- M8: one local end-to-end run, repeat, failure/reset behavior, CI checks, exact code/input/config versions, claim-to-evidence map, and limitations.

## Local reproduction

Use Python 3.11 or newer from a clean checkout. The runner records the committed code revision, so uncommitted or untracked repository changes cause it to fail closed.

```sh
python3 -m venv .venv
. .venv/bin/activate
python -m pip install -e '.[analytics]'
python scripts/v04/run_local.py
python scripts/v04/run_local.py
python scripts/v04/serve_local.py
```

Both successful runs use the same `run_key` and Parquet checksum; an idempotent replay preserves the original publication time. Open `http://127.0.0.1:8768/` to inspect the read-only aggregate view. The focused end-to-end acceptance command is `PYTHONPATH=src python -m unittest tests.integration.test_v04_local_analytics -v`; CI installs the pinned analytics extra before running it. The dependency-free UI behavior check is `node --test tests/ui/v04_analytics_dom_test.js`; it verifies DOM updates but does not replace browser rendering/visual review.

To clear failed/cancelled staging only, run `python scripts/v04/reset_local.py`. The reset refuses a running/unknown attempt and leaves successful attempts, immutable publications, and latest-success pointers intact. Re-running the pipeline after reset produces the same artifact for the same identity.
