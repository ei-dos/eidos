# Initial system architecture

## MVP shape

Use one repository and a modular monolith: one API application plus a separately runnable asynchronous worker. PostgreSQL is the authoritative store for accounts/consent, import metadata, messages, extraction runs, observation candidates, evidence references, user annotations, jobs, and evaluation results. Start with PostgreSQL filtering and full-text search. A private object store is optional for large raw imports; local development uses synthetic data by default.

Do not introduce Kafka, Spark, Neo4j, a dedicated queue, or a vector database until measured throughput, query, or operational needs justify the cost. Keep adapters so these can be considered later.

## Module boundaries

- `ingestion`: source adapters, parsing, normalization, import validation, stable IDs.
- `storage`: migrations and PostgreSQL repositories; enforce user ownership at every access boundary.
- `memory`: temporal semantics, versioning, deduplication, and conflict handling.
- `observations`: typed candidate extraction and source/evidence linkage. Model output remains a candidate until validated and reviewed.
- `retrieval`: permission-, time-, and dimension-aware keyword search and later optional retrieval adapters.
- `api`: authentication/authorization and import, review, query, export, and deletion endpoints.
- `worker`: leased jobs, retries, cancellation, pipeline orchestration, and idempotent step execution.
- `quality`: data quality rules, evaluation harness, metrics, and operational checks.
- `security`: consent gates, redaction, retention/deletion coordination, and provider boundary policies.

Shared schemas live in `contracts/`. Modules may depend on contracts; avoid circular imports and direct cross-module table access. Storage access goes through repository interfaces.

## Provenance flow

```text
source_import -> conversation/message -> extraction_run
              -> observation_candidate -> evidence_span
              -> user_annotation -> feature_snapshot
```

Keep raw records immutable. Derived outputs are versioned and retain source references. Separate `event_time` (time described), `observed_at` (time ingested/observed), and `recorded_at` (time stored). Add precision/uncertainty rather than inventing exact dates.

## Processing and failure behavior

The pipeline validates consent and source metadata, stores a source hash, parses without flattening roles or content parts, checks ownership/time/size/duplicates, and assigns stable step IDs. Extraction sends only the minimum consented context. Validate structured output and evidence offsets against the original user-authored message before storing a candidate. Invalid evidence or schema output is quarantined or retried, never silently accepted.

Jobs use `queued -> running -> succeeded | retryable_failed | terminal_failed | cancelled`, with leases, bounded exponential retry, and cancellation checks. Reprocessing creates a new run/version rather than overwriting source or previous output. Deletion follows lineage through raw data, messages, candidates, evidence, embeddings, indexes, and caches, with completion tracked.

## Security and evaluation

Every row is tenant-owned and every read/write passes server-side authorization. Logs contain internal IDs and non-sensitive error codes, never personal raw text, credentials, or provider payloads. External model calls are a separate data boundary gated by purpose-specific consent and minimization.

Version parser, prompt, model, schema, and metric definitions. Keep golden cases synthetic and reviewable under `evals/`. Measure import success, latency/failure/retry/duplicate rates, evidence-span validity, tenant-isolation violations, deletion propagation, and model costs. Track extraction dimensions, evidence match, fact/inference distinction, time extraction, and abstention against a baseline.
