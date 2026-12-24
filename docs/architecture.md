# EIDOS code architecture

The product is a modular monolith with one runtime and one tenant-scoped PostgreSQL repository. A feature's external interface, use-case orchestration, domain rule and persistence belong to different modules; this does not imply separate processes or database connections.

## Product flow

```text
React / CLI
    |
API routes / CLI adapter
    |
application/ (native import, projection, authorized source policy)
    |
ingestion -> HLM -> PDM -> Moonphase
    |
storage/ (single PostgreSQL repository facade, pgvector)
```

An authorized native import through API or CLI uses the same application service. The selected-native projection is one service; the current source authorization is intentionally restricted to the approved synthetic source, and the shared matcher retrieves candidates across the byte-pinned approved 10,800-cell catalog. It retains original cosine similarity, model/embedding and rule versions on accepted memberships. Explicit source support is conservative: the existing control-preference rule plus literal approved meaning/target-and-condition anchors and direct first-person speech-act cues. This is not validated general language understanding. Arbitrary paraphrases, unclear exclusions and unsupported statements remain unassigned; real-user authorization and demonstrated broad coverage require future approved work, not an alternative runtime.

| Location | Responsibility |
| --- | --- |
| `src/eidos/api/app.py` | Compose FastAPI, configuration, authentication state, connection lifetime, middleware and static assets. |
| `src/eidos/api/routes/` | Import and deletion, Moonphase/evidence, search, local demo session, analytics and operations routes. |
| `src/eidos/application/` | Shared import/deletion and projection use cases, source policy, shared local runtime configuration. No historical processing entry point. |
| `src/eidos/ingestion/` | Native export adapter, strict input schema, source identity and exact evidence models. |
| `src/eidos/hlm/` | Interpretation result and context contracts, bounded resolver rules, local versioned embedding. |
| `src/eidos/pdm/` | Observation, membership, approved meaning catalog and mapping policy. |
| `src/eidos/moonphase/` | Period selection, immutable snapshot state, aggregation and frozen geometry. |
| `src/eidos/search.py` | Pure lexical/vector fusion policy, distinct from SQL retrieval and source authorization. |
| `src/eidos/storage/` | One repository facade, repository responsibilities, stored evidence validation, approved meaning vectors. |
| `src/eidos/cli.py` | Command parsing and dispatch through the same shared application use cases. |
| `src/eidos/cli_output.py` | CLI serialization only. |
| `src/eidos/paths.py` | Repository-local approved artifact locations shared across modules. |

The domain neither calls API routes nor opens database connections. Application orchestration selects the validated source and its exact evidence; PDM only assigns supported observations, and Moonphase only displays their aggregation. The repository owns transactions, tenant predicates, source rights, deletion and versioned persistence; the internal repository method groups must not instantiate separate connection pools.

The frozen geometry artifact remains the canonical position table. Search and period summaries use the common integer 0–99 presentation function; raw similarity and period accumulation remain independent and unchanged. The product reads and validates its exact approved bytes and table identity; the numerical generator is a development/authoring tool, not a runtime dependency. Brightness and source understanding are not determined by geometry.

## Frontend

`frontend/src/main.jsx` remains the single React bundle entry point.

- `api/`: HTTP decoding and date/scope helpers.
- `components/`: visible evidence, analytics and isolated read-only batch diagnostics.
- `moonphase/`: React MoonphasePanel, renderer-independent slot and selection state, shared cell-evidence action. The retired manual snapshot controls and duplicate DOM evidence renderer are removed.
- Build output is restricted to the bundled application, HTML and stylesheet. State owners retain authorization headers, cancellation and stale-selection checks.

The visible evidence component owns authorization, source/date selection, projection and explicit evidence retrieval. The React panel consumes only its verified snapshot and forwards cell selections through the same evidence action. Historical versioned snapshot reads remain protected for stored state; the old request-ID projection write and fixture CLI commands are removed. CLI `--action project-native` invokes the same selected-native service and runtime configuration as the API. The test suite uses Native-format synthetic inputs and the same production item preparation, authorizations and projection; older fixture-format data and dedicated tests have been removed. Supply `--input-label` for an approved source filename when needed; otherwise CLI native imports keep private numbered labels.

## Separate engineering profiles

- `analytics/`: source/rights binding, calculation, quality decisions, aggregate publication, Iceberg and read-only queries. It is a distinct authorized synthetic aggregate path, not personal Moonphase processing.
- `batch/`, `dags/`, `airflow/`: frozen-release orchestration, quality, status, publication and lineage. The product DB runs without Airflow.
- `evaluation/` and `portfolio/`: bounded synthetic evaluation and optional technology exercises. They do not constitute production data processing.
- `migrations/`: immutable migration files and checksums. Schema changes require a new migration; never rewrite historical versions.
- `docs/ontology/`: approved data contract and meaning catalog. `tests/` mirrors functional responsibility, separate from the application runtime.

## Maintenance

Keep exact source/evidence identifiers, authorized selection and tenant checks, transaction boundaries, model/map/geometry versions, deletion and replay invariants stable when refactoring. Add a new domain file when its responsibility is distinct; do not duplicate a working path for a new input environment. Synthetic and customer environments are isolated by configuration and authorization, not forked business logic. Preserve any established public adapter while migrating its callers to the single service.

The current acceptance baseline is v0.7 M5 with approved synthetic data. Real-user authorization, general HLM/PDM coverage, later milestones and deployment require their own confirmed scope. See the [local runbook](local-runtime.md) for executable synthetic setup and tests.
