# EIDOS

Evidence-grounded exploration of personal language traces and their changes over time.

## Repository layout

The current workspace contains the following initial directories. They are empty scaffolding until their corresponding implementation is introduced; Git does not track empty directories.

```text
src/eidos/
  ingestion/   Source ingestion and normalization
  hlm/         Shared semantic interpretation
  pdm/         Personal observations and meaning assignment
  moonphase/   Visualization data projection
  storage/     Canonical persistence and queries
  api/         Service request and response boundary
migrations/    Database schema changes
frontend/      User interface
tests/fixtures/ Approved synthetic test input
```

## Execution

No executable service or test suite is implemented yet. Add the single application pipeline, configuration, package setup and tests when the first milestone requires them. The intended flow is ingestion → HLM → PDM → Moonphase → API/UI, with canonical persistence and source evidence preserved throughout.

The [Notion System Design](https://app.notion.com/p/4303269b1acd816ca7e1c5e46e2ba0dd) is the target architecture. This README records the actual repository layout and runnable instructions as implementation progresses. Update it at milestone integration, not with speculative or duplicate code structures.

Keep personal export data, secrets and generated artifacts outside tracked source. Do not commit them.
