# v0.3 Local Airflow Batch Runbook

## Scope and runtime

This runbook starts the local synthetic portfolio batch only. It uses the checked-in M4 synthetic fixture; it does not read user imports, external corpora, credentials, or hosted AI. Airflow metadata uses an isolated local SQLite file under `.airflow-v03/` and Airflow's local process executor; it does not connect to the product PostgreSQL service or use a distributed worker/queue. Artifacts live under ignored `artifacts/v03/`. The exact runtime is `apache/airflow:slim-3.4.0-python3.11`.

The Docker Compose project is named `eidos-v03-local` and binds Airflow to `127.0.0.1:8080` and the read-only operator page to `127.0.0.1:8767`. Airflow's local-only SimpleAuthManager authentication bypass is enabled for this loopback-bound demo. Do not expose either port on a network interface or reuse this configuration for a shared or production service.

## Start and run

Run from a clean, committed checkout. The wrapper pins the DAG's code revision to `git rev-parse HEAD`, creates only v0.3-local state directories, and supplies the host UID for mounted files.

```sh
./scripts/v03/compose.sh up -d
./scripts/v03/compose.sh ps
```

Open `http://127.0.0.1:8080` for Airflow and `http://127.0.0.1:8767` for the operator status view. The operator view reads only `GET /api/v03/batch/status` and displays the latest attempt separately from the last successful artifact.

Trigger the pinned release in Airflow, or use the CLI:

```sh
./scripts/v03/compose.sh exec airflow airflow dags trigger eidos_v03_synthetic_release_batch
```

Trigger it a second time. The deterministic run key and published artifact content should remain the same; the second attempt is recorded separately.

The DAG is paused on creation and uses a daily timetable only so a bounded historical backfill can be demonstrated. It does not auto-run until explicitly unpaused. For a one-interval backfill, choose Trigger → Backfill in the Airflow UI, select a one-day range, set max active runs to 1, and choose **Drain** when asked how to handle the paused DAG. Drain runs the selected backfill and returns the DAG to paused without starting a recurring schedule.

## Failure, retry, and cancel demonstration

The DAG permits one fixed, boolean-only test parameter to fail artifact validation after the release and aggregate stages. It cannot accept arbitrary text or change the input release. Use it to verify that a failed attempt does not replace the last successful pointer:

```sh
./scripts/v03/compose.sh exec airflow airflow dags trigger \
  eidos_v03_synthetic_release_batch \
  --conf '{"demo_fail_validation":true}'
```

Airflow retries this deterministic failure once. The operator view should show the failed latest attempt while preserving the earlier successful artifact. Retry and backfill use the same pinned release and do not discover other inputs.

For a deterministic cancellation-state demonstration without a timing race, trigger with the fixed boolean configuration `{"demo_cancel_after_aggregate":true}`. It stops before publication and the operator view reports `cancelled`. This is a local demo signal; Airflow records the run as failed internally. Unknown configuration keys and non-boolean values fail closed.

## Reset and stop

Reset removes only failed or incomplete attempt directories under `artifacts/v03/staging/` and returns the operator's latest-attempt view to `not_run`. It preserves successful staging records, published artifacts, the latest-success pointer, and Airflow metadata history.

```sh
./scripts/v03/compose.sh exec operator-status \
  python /opt/airflow/project/scripts/v03/reset_incomplete.py
```

Stop only this named Compose project. Do not pass `-v`; there are no project database volumes to remove.

```sh
./scripts/v03/compose.sh down
```

The runbook intentionally does not use `docker compose down -v`, Docker prune, or commands against other EIDOS services.

## Acceptance notes

- The source manifest and source SHA-256 are pinned by `eidos.batch.release`.
- The artifact contains role, locale, and time-status aggregates only; source text and message IDs remain input-only.
- A failed validation preserves the latest successful publication.
- Reset targets only incomplete v0.3 staging and the v0.3 latest-attempt status view.
- This local synthetic run is not evidence of external corpus rights, production readiness, real-user data handling, or product quality.
