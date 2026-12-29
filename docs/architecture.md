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

An authorized native import through API or CLI uses the same application service. Synthetic fixtures and owner-local sources require distinct rights grants; parsing alone does not authorize projection. Eligible authored text is resolved into versioned observations and compared with the byte-pinned 10,800-meaning catalog using the pinned local multilingual embedding. Each observation can illuminate up to ten eligible meanings with positive cosine similarity of at least 80% of the strongest match; raw cosine, model/embedding and rule versions, frequency and original evidence remain separate. Unsupported or ambiguous content is represented explicitly. Semantic resemblance is an observation, not a personality classification.

| Location | Responsibility |
| --- | --- |
| `src/eidos/api/app.py` | Compose FastAPI, configuration, authentication state, connection lifetime, middleware and static assets. |
| `src/eidos/api/routes/` | Import and deletion, Moonphase/evidence, search, authenticated pilot session, operator jobs. |
| `src/eidos/application/` | Shared import/deletion and projection use cases, source policy, shared local runtime configuration. No historical processing entry point. |
| `src/eidos/ingestion/` | Native export adapter, strict input schema, source identity and exact evidence models. |
| `src/eidos/hlm/` | Interpretation result and context contracts, bounded resolver rules, local versioned embedding. |
| `src/eidos/pdm/` | Observation, membership, approved meaning catalog and mapping policy. |
| `src/eidos/moonphase/` | Period selection, immutable snapshot state, aggregation and frozen geometry. |
| `src/eidos/search.py` | Pure lexical/vector fusion policy, distinct from SQL retrieval and source authorization. |
| `src/eidos/storage/` | One repository facade and connection pool; ingestion writes, request readback, generic index/search, fixture-only compatibility search, PDM persistence, Moonphase snapshot persistence, exact lineage, selection and deletion modules. |
| `src/eidos/cli.py` | Command parsing and dispatch through the same shared application use cases; `operator_cli.py` consumes existing authenticated, loopback-only operator endpoints. |
| `src/eidos/cli_output.py` | CLI serialization only. |
| `src/eidos/paths.py` | Repository-local approved artifact locations shared across modules. |

Current account conversation choices and aggregate snapshot authorization use the same tenant-bound selection metadata query; it retrieves only alias identities and optional UTC days, never conversation text. Request summaries resolve import and quarantine states with a single joined read.

The domain neither calls API routes nor opens database connections. Application orchestration selects the validated source and its exact evidence; PDM assigns only eligible authored-observation resemblance, and Moonphase only displays their aggregation. The repository owns transactions, tenant predicates, source rights, deletion and versioned persistence; the internal repository method groups must not instantiate separate connection pools.

The frozen geometry artifact remains the canonical position table. Search and period summaries use the common integer 0–99 presentation function; raw similarity and period accumulation remain independent and unchanged. The product reads and validates its exact approved bytes and table identity; the numerical generator is a development/authoring tool, not a runtime dependency. Brightness and source understanding are not determined by geometry.

## Frontend

`frontend/src/main.jsx` is the single React bundle entry point.

- `api/`: authorized HTTP decoding and date/scope helpers.
- `components/`: public guide, shared authentication/Account modal, saved records, import progress and file/all-data deletion controls.
- `moonphase/`: shared GPU lunar surface and particle scene, immutable catalog coordinates, animal anchor presentation, saved snapshot and selection state, and representative context.
- Navigation is Moonphase, Reflection and Account; no separate Admin or Analytics web mount. The operator uses the authenticated CLI. Original evidence remains in Account Records, not the decorative layer or reflection cell clicks.

The build serves only HTML, bundled JavaScript and the stylesheet. State owners preserve authorization, cancellation and stale-selection checks. Existing user-facing API/CLI and exact lineage readback paths remain supported; no parallel personal-data runtime or second storage pool is added. The old fixed music search is registered only for explicitly configured synthetic regression sessions and is never called by ordinary-user keyword/vector fusion. The fixture harness is for synthetic regression and does not imply real-data authorization.

## Durable contracts

- Retired standalone analytics and Airflow experiments are available in Git history (`060e40c`), not shipped with the product. The current product DB and application import queue require neither.
- `migrations/`: immutable migration files and checksums. Schema changes require a new migration; never rewrite historical versions.
- `docs/ontology/`: approved data contract and meaning catalog. `tests/` mirrors functional responsibility, separate from the application runtime.

## Maintenance

Keep exact source/evidence identifiers, authorized selection and tenant checks, transaction boundaries, model/map/geometry versions, deletion and replay invariants stable when refactoring. Add a new domain file when its responsibility is distinct; do not duplicate a working path for a new input environment. Synthetic and customer environments are isolated by configuration and authorization, not forked business logic. Preserve any established public adapter while migrating its callers to the single service.

The current scope is v0.8 local pilot, not public release. Keep user data, private grants, model caches, generated archives and local runtime ledgers outside Git. See the [local runbook](local-runtime.md) for isolated synthetic setup and owner-local operational boundaries.
