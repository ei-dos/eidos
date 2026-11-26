# v0.3 Local Synthetic Batch Work Brief

## Goal and boundary

Build one reproducible, local Airflow batch over a checked-in synthetic release. A run validates the immutable input manifest, computes content-free aggregate output, validates the artifact, and publishes it atomically. Operators can inspect the latest attempt separately from the last successful publication.

This is a portfolio/demo batch, not the user-import pipeline. It must not read, mutate, or depend on `SourceImport`, tenant selections, consent, deletion, or retention state. Do not download external corpora, use personal exports, call hosted AI, add cloud services, or change product lifecycle policy. External release rights remain a separate gate; v0.3 uses only the project-owned synthetic M4 fixture.

## Pinned release and execution contract

- Input release manifest: `evals/fixtures/v03-batch-release-v1.json`.
- Source: `evals/fixtures/m4-synthetic-journey-v1.json`, SHA-256 `df9223791648063c6e946d471474dc3f36148b29d0653adab65ff0615c7a0f94`.
- Manifest fields: `manifest_version`, `release_id`, `release_kind` (`synthetic` only), repo-relative `source_path`, `source_sha256`, `record_schema`, and `transform_version`.
- Runtime pins: Apache Airflow `3.4.0`, Python `3.11`, code revision, artifact schema version, and a hash of the checked-in transform configuration. Keep Airflow isolated from the product runtime/dependencies.
- `run_key = sha256(canonical_json(release_id, source_sha256, code_revision, transform_version, artifact_schema_version, config_sha256))`. An Airflow attempt/run ID is separate from this deterministic artifact key.
- Tasks: validate release → aggregate → validate artifact → publish. The aggregation output contains counts and version/provenance metadata only; it must not contain source message text, identifiers, or excerpts.
- Stage under `artifacts/v03/staging/<run_key>/<attempt_id>/`. Publish versioned output under `artifacts/v03/published/<release_id>/<run_key>/`; atomically update the per-release latest-success pointer only after all validations pass. Same key and same output is idempotent; a conflict fails closed. A failed/cancelled attempt never replaces the latest successful artifact.
- All run/status/error records are content-free. Retry/backfill repeats the same pinned input and key; no automatic source discovery or unbounded concurrency.

## Python module interfaces

- `eidos.batch.release.load_synthetic_release(manifest_path: Path, repository_root: Path) -> ValidatedRelease` returns a frozen release descriptor with `release_id`, `source_sha256`, `transform_version`, and `records`. Each record has `message_id`, `role`, optional `locale`, optional `event_time`, and source-only `text`; text and IDs are input-only and never copied into artifacts/status/logs.
- `eidos.batch.aggregate.aggregate_release(release: ValidatedRelease) -> dict[str, object]` returns a content-free summary with `artifact_schema_version`, `release_id`, `source_sha256`, `record_count`, `messages_by_role`, `messages_by_locale` (missing locale grouped as `unknown`), and `messages_by_time_status` (`known`/`unknown`). It does not emit message IDs or text.
- `eidos.batch.artifacts.publish_artifact(root: Path, *, run_key: str, attempt_id: str, release_id: str, artifact: Mapping[str, object], provenance: Mapping[str, str]) -> PublishedArtifact` validates and stages the summary, then atomically publishes its manifest/summary and latest-success pointer. `PublishedArtifact` exposes only published paths/versions/checksums.
- The local status API reads the current attempt and latest-success pointer from the artifact root. Airflow tasks pass only identifiers, version strings, checksums, and aggregate counts through XCom.

## Operator status API and UI contract

Local-only, read-only endpoint: `GET /api/v03/batch/status`. It returns this shape, with ISO-8601 UTC timestamps and no credentials or source text:

```json
{
  "schema_version": 1,
  "latest_attempt": {
    "attempt_id": "...",
    "run_key": "...",
    "release_id": "...",
    "state": "not_run|running|succeeded|partial_success|failed|cancelled",
    "attempt_number": 1,
    "started_at": null,
    "finished_at": null,
    "stage_states": {},
    "safe_error_category": null
  },
  "last_successful_artifact": null
}
```

`last_successful_artifact` is either null or includes only release ID, run key, artifact schema/version, artifact checksum, and publication time. The UI must show latest attempt and last successful artifact as separate states; reset removes failed/incomplete staging only and preserves published output. Bind the status server to loopback. No SourceImport API or UI is used.

## Ownership and parallel boundaries

| Owner | Exclusive paths | Deliverable | Reviewer / dependency |
| --- | --- | --- | --- |
| CTO integrator | `airflow/`, `docker-compose.v03.yaml`, `scripts/v03/`, `docs/runbooks/v03-airflow-batch.md`, integration tests | DAG/task composition, loopback status API, local Docker setup, run/reset guide, end-to-end acceptance | Reviews all slices; this contract |
| slave03 — ingestion/input | `src/eidos/batch/release.py`, `evals/fixtures/v03-batch-release-v1.json`, `tests/unit/test_batch_release.py` | Pinned synthetic-release manifest loader, `ValidatedRelease` contract and checksum/schema validation | slave07 reviews; module interface above |
| slave07 — domain/data | `src/eidos/batch/aggregate.py`, `tests/unit/test_batch_aggregate.py` | Deterministic content-free aggregation over `ValidatedRelease` | slave03 reviews; module interface above |
| slave04 — storage | `src/eidos/batch/artifacts.py`, `tests/unit/test_batch_artifacts.py` | Staging, artifact checksum/manifest validation, idempotent atomic publish, latest-success preservation, `PublishedArtifact` contract | CTO reviews; module interface above |
| slave06 — UI | `prototypes/v03/` | Operator view for latest attempt, safe failure category/next action, stage states, and last-success artifact | CTO reviews; status JSON contract above |
| slave08 — AI/evidence | No implementation files initially | Read-only privacy/evidence review of the source/aggregate boundary and M6 quality assertions after the first integrated slice | CTO assigns only if a concrete gap remains |

Contributors branch from the contract commit `work/v03-airflow-batch`; do not edit another owner's files. Shared interfaces, Airflow DAG, Docker composition, status API, integration tests, and runbook remain CTO-owned. A contract change requires CTO coordination before dependent edits.

## Acceptance evidence

- Run the same pinned release twice; key and published artifact checksum are stable and no duplicate artifact is created.
- Reject a checksum/schema mismatch without publishing or changing the latest-success pointer.
- Exercise retry, backfill, and cancellation with bounded attempts and content-free statuses. Failed/cancelled output remains staging-only.
- Verify one successful publish, then a forced failed attempt; the UI distinguishes the latest failure from the unchanged last success.
- Verify status output and artifact summaries contain no source text, message IDs, identifiers, secrets, or raw payload.
- Reproduce local setup with pinned Airflow/runtime, run the DAG, inspect status, and reset only incomplete staging while preserving last success.
- Confirm the DAG and run path have no SourceImport/user lifecycle dependency.

No external corpus, cloud resource, production-readiness, population-quality, or license claim is part of this v0.3 synthetic acceptance.
